"""Preview, lock and reprice an exact selection in a single ledger transaction."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from uuid import uuid4

from .. import core, safety, reporting, reference_costs
from ..interaction import configured_providers
from . import history, engine


def lock_amount(row, spec, settings):
    if spec['mode'] == 'total':
        return spec['amount'], '锁定总费用'
    return engine.fixed_amount(row, spec['rule'], settings), '锁定单价'


def _selection(db, rule, ids, filters, settings):
    fields = ','.join('u.' + k for k in core.FIELDS)
    has_locks = history.exists(db, 'price_locks')
    has_meta = history.exists(db, 'session_meta')
    query = f'SELECT {fields}, c.cost_cny,c.source,c.calculated_at,' + ('l.spec' if has_locks else 'NULL')
    query += ' FROM usage u LEFT JOIN reference_costs c ON c.message_id=u.message_id'
    if has_locks:
        query += ' LEFT JOIN price_locks l ON l.message_id=u.message_id'
    if has_meta:
        query += ' LEFT JOIN session_meta m ON m.session_id=u.session_id'
    clauses, params = [], []
    for key in ('provider', 'model'):
        if rule.get(key):
            clauses.append(f'u.{key}=?')
            params.append(rule[key])
    if ids is not None:
        if (not isinstance(ids, list) or not ids or any(not isinstance(i, str) or not i for i in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('请选择不同的消息。')
        db.execute('CREATE TEMP TABLE chosen(mid TEXT PRIMARY KEY)')
        db.executemany('INSERT INTO chosen VALUES(?)', ((i,) for i in ids))
        clauses.append('u.message_id IN (SELECT mid FROM chosen)')
    else:
        if not isinstance(filters, dict) or set(filters) - {'start','end','device','project','session','search','missing','exclude_locked'}:
            raise ValueError('请指定有效的筛选范围。')
        for field, value in filters.items():
            if field in ('missing', 'exclude_locked'):
                if type(value) is not bool:
                    raise ValueError('筛选条件无效')
            elif not isinstance(value, str):
                raise ValueError('筛选条件无效')
        if filters.get('start') and filters.get('end') and filters['start'] > filters['end']:
            raise ValueError('日期范围无效')
        for key, op in [('start','>='), ('end','<')]:
            if filters.get(key):
                date = datetime.strptime(filters[key], '%Y-%m-%d').replace(tzinfo=settings['tz'])
                clauses.append('u.created_ms' + op + '?')
                params.append(round(date.timestamp()*1000) + (86400000 if key == 'end' else 0))
        if filters.get('session'):
            clauses.append('u.session_id=?')
            params.append(filters['session'])
        if 'project' in filters:
            clauses.append("coalesce(m.project,'')=?" if has_meta else "''=?")
            params.append(filters['project'])
        if filters.get('device'):
            match = 'EXISTS(SELECT 1 FROM message_sources s WHERE s.message_id=u.message_id AND s.device_id=?)'
            if filters['device'] == 'unknown':
                match = f'({match} OR NOT EXISTS(SELECT 1 FROM message_sources s WHERE s.message_id=u.message_id))'
            clauses.append(match)
            params.append(filters['device'])
        if filters.get('search'):
            expr = "u.message_id||' '||u.session_id"
            if has_meta:
                expr += "||' '||coalesce(m.title,'')||' '||coalesce(m.project,'')"
            clauses.append(f'instr(lower({expr}),lower(?))>0')
            params.append(filters['search'])
        if filters.get('missing'):
            clauses.append('c.message_id IS NULL')
    if clauses:
        query += ' WHERE ' + ' AND '.join(clauses)
    return db.execute(query + ' ORDER BY u.message_id', params)


def run(home, rule, ids, *, save=False, digest=None, mode='rate', filters=None, amount=None, progress=None):
    if mode not in ('rate','total','auto') or not isinstance(rule, dict):
        raise ValueError('计价方式无效')
    if ids is None and not isinstance(filters, dict):
        raise ValueError('请指定消息或筛选条件。')
    if ids is not None and filters is not None:
        raise ValueError('消息选择和批量筛选不能同时使用。')
    if mode == 'rate' and not all(rule.get(k) for k in ('provider','model')):
        raise ValueError('锁定单价需要指定供应商和模型。')
    if mode == 'total' and (not core.finite_number(amount) or amount < 0):
        raise ValueError('请输入每条消息的非负人民币金额。')
    settings = reporting.report_settings(home)
    if mode == 'rate':
        reporting.validate(dict(settings, prices=[dict(rule,effective_from='0001-01-01')]))
    index, providers = reporting.price_rule_index(settings), configured_providers()
    snapshot = reference_costs.legacy_snapshot(home)
    ledger = home/'ledger.db'
    if not ledger.is_file() or ledger.is_symlink():
        raise ValueError('台账不可用，请先刷新。')
    conn = sqlite3.connect(ledger.resolve().as_uri()+'?mode=rw', uri=True) if save else core.readonly(ledger)
    with closing(conn) as db, db:
        db.execute('BEGIN IMMEDIATE' if save else 'BEGIN')
        if not history.exists(db, 'reference_costs'):
            raise ValueError('请先刷新台账。')
        signature = hashlib.sha256(core.content_hash(dict(mode=mode, rule=rule, amount=amount, filters=filters,
            fx=settings['usd_to_cny'], history=settings.get('fx_history'))).encode())
        plan = []
        matched = locked = skipped = missing = 0
        for values in _selection(db, rule, ids, filters, settings):
            matched += 1
            if progress and matched % 250 == 0:
                progress('匹配消息', matched)
            row = dict(zip(core.FIELDS, values))
            before = values[-4:]
            is_locked = bool(before[3]) or before[1] in ('手动覆盖','锁定总费用')
            locked += is_locked
            spec = None
            if is_locked and ids is None and filters.get('exclude_locked', True):
                skipped += 1
                continue
            if mode == 'auto':
                cost, absent, source = reference_costs.pending_estimate(row, providers, settings, index, snapshot)
                if absent or not any(row[k] for k in (*core.COUNTS, 'cost')):
                    if ids is None:
                        skipped += 1
                        continue
                    cost, source = None, None
            else:
                if mode == 'total':
                    spec = dict(mode=mode, amount=amount)
                else:
                    rate = dict(rule)
                    if rate.get('currency') == 'USD':
                        rate['fixed_fx'] = engine.exchange_rate(row, settings, rule)
                    spec = dict(mode=mode, rule=rate)
                cost, source = lock_amount(row, spec, settings)
                if cost is None or (mode == 'rate' and not any(row[k] for k in core.COUNTS)):
                    raise ValueError(f"消息 {row['message_id']} 缺少用量或对应单价，无法覆盖。")
            missing += before[0] is None
            spec = json.dumps(spec, ensure_ascii=False, sort_keys=True) if spec else None
            signature.update(core.content_hash(dict(values=values, cost=cost, source=source, spec=spec)).encode())
            plan.append((row['message_id'], core.content_hash(dict(values=values[:-4])), before, cost, source, spec))
        if ids is not None and matched != len(ids):
            raise ValueError('所选消息不存在或供应商、模型不一致，请重新选择。')
        if not plan:
            raise ValueError('没有符合条件的可重算消息，请核对筛选和锁定状态。')
        summary = dict(matched=matched, count=len(plan), locked=locked, skipped=skipped, missing=missing,
                       before=sum(p[2][0] or 0 for p in plan), after=sum(p[3] or 0 for p in plan),
                       unresolved=sum(p[3] is None for p in plan))
        if not all(core.finite_number(v) for v in summary.values()):
            raise ValueError('费用汇总超出范围')
        if save:
            if digest != signature.hexdigest():
                raise ValueError('消息、单价或汇率已变化，请重新预览。')
            if progress:
                progress('备份台账', 0)
            safety.backup(home, 'price-override')
            stamp, operation = datetime.now(timezone.utc).isoformat(), uuid4().hex
            label = {'auto':'恢复自动计价','total':'锁定总费用','rate':'锁定单价'}[mode]
            history.record(db, 'messages', label + ' · ' + (rule.get('model') or '筛选消息'), len(plan),
                           dict(summary, rule=rule, amount=amount, filters=filters), operation)
            for n, (mid, usage_hash, before, cost, source, spec) in enumerate(plan):
                if progress and n % 250 == 0:
                    progress('写入费用', n)
                after = [cost, source, stamp if cost is not None else None, spec]
                db.execute('INSERT INTO price_changes VALUES(?,?,?,?,?)',
                           (operation, mid, usage_hash, json.dumps(before), json.dumps(after)))
                history.put(db, mid, after)
            if progress:
                progress('提交费用', len(plan))
        return dict(summary, changes=[dict(id=p[0], before=p[2][0], after=p[3]) for p in plan[:100]],
                    digest=signature.hexdigest())
