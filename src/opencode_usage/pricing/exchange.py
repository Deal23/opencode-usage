"""Optional sharing of message locks. Never replace another local lock."""
from contextlib import closing
import json

from .. import core, reporting
from . import history


def attach(ledger, data):
    with closing(core.readonly(ledger)) as db:
        mids = {r['message_id'] for r in data['records']}
        locks = {}
        if history.exists(db, 'reference_costs'):
            for mid, amount in db.execute("SELECT message_id,cost_cny FROM reference_costs WHERE source='手动覆盖'"):
                if mid in mids:
                    locks[mid] = dict(mode='total', amount=amount)
        specs = db.execute('SELECT message_id,spec FROM price_locks') if history.exists(db,'price_locks') else ()
        for mid, text in specs:
            if mid not in mids:
                continue
            spec = json.loads(text)
            if spec['mode']=='rate':
                spec['rule'].pop('source',None)
            locks[mid] = spec
        if locks:
            data['price_locks'] = locks
            data['content_hash'] = core.content_hash(data)


def receive(db, data):
    locks = data.get('price_locks',{})
    if not isinstance(locks,dict):
        raise ValueError('计价锁定记录无效')
    rows = {row['message_id']:row for row in data['records']}
    history.schema(db)
    has_costs = history.exists(db, 'reference_costs')
    added = conflicts = 0
    for mid, spec in locks.items():
        if mid not in rows or not isinstance(spec,dict) or spec.get('mode') not in ('total','rate'):
            raise ValueError('锁定记录与消息不匹配')
        if spec['mode']=='total':
            if set(spec) != {'mode','amount'} or not core.finite_number(spec.get('amount')) or spec['amount']<0:
                raise ValueError('锁定总费用无效')
        else:
            rate = spec.get('rule')
            if (not isinstance(rate,dict) or set(spec) != {'mode','rule'}
                    or set(rate)-{'provider','model','currency','context_rates','fixed_fx','multiplier', *core.COUNTS}
                    or any(rate.get(k)!=rows[mid][k] for k in ('provider','model'))
                    or rate.get('currency') not in ('CNY','USD')
                    or (rate['currency']=='USD' and 'fixed_fx' not in rate)):
                raise ValueError('锁定单价无效')
            reporting.validate(dict(reporting.DEFAULTS, prices=[dict(rate,effective_from='0001-01-01')]))
            from .engine import fixed_amount
            if not any(rows[mid][k] for k in core.COUNTS) or fixed_amount(rows[mid], rate, {}) is None:
                raise ValueError('锁定单价无法覆盖消息用量')
        old = db.execute('SELECT spec FROM price_locks WHERE message_id=?',(mid,)).fetchone()
        if old:
            conflicts += json.loads(old[0])!=spec
            continue
        if has_costs:
            if db.execute("SELECT 1 FROM reference_costs WHERE message_id=? AND source='手动覆盖'",(mid,)).fetchone():
                conflicts += 1
                continue
            db.execute('DELETE FROM reference_costs WHERE message_id=?',(mid,))
        db.execute('INSERT INTO price_locks VALUES(?,?)',(mid,json.dumps(spec,sort_keys=True)))
        added += 1
    return added, conflicts
