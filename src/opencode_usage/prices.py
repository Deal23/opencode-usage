"""Model price overview, manual rules and explicit per-message corrections."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from . import core
from .interaction import configured_providers
from .reporting import price_rule_index, report_settings
from .pricing.overrides import run as override_messages
from .reference_costs import context_tokens, legacy_snapshot, pending_estimate, select_tariff
from .workspace import price_path, active_price_path
from .pricing.engine import exchange_rate, price_providers, rule_scope


def _validate_rules(rules):
    from .reporting import DEFAULTS, validate
    if not isinstance(rules, list):
        raise ValueError('价格同步文件必须是规则数组')
    validate(dict(DEFAULTS, prices=rules))
    keys = [tuple(rule[k] for k in ('provider', 'model', 'effective_from')) for rule in rules]
    if len(set(keys)) != len(keys):
        raise ValueError('价格文件包含重复规则，请先手动核对')
    return rules


def _local_bytes(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('本地价格文件必须是普通文件')
    return path.read_bytes() if path.exists() else None


def sync_file(home, filename, mode='append'):
    """Merge a shared JSON rules array; never silently resolve price conflicts."""
    from .paths import local_path
    from .reporting import DEFAULTS, validate
    if mode not in ('append', 'overwrite', 'replace'):
        raise ValueError('价格同步模式无效')
    shared = local_path(filename)
    local = price_path(home, 'model-prices.json')
    if not shared.is_file():
        raise ValueError(f'价格同步文件不存在：{shared}')
    if shared.is_symlink():
        raise ValueError('价格同步文件不能是符号链接')
    if shared.resolve() == local.resolve():
        raise ValueError('价格同步文件不能与本地价格文件相同')
    if mode == 'replace':
        # Replace is also the recovery path for a malformed local file. Validate
        # only the remote rules, retain the exact old bytes, then recheck both
        # files before publishing the replacement atomically.
        remote_bytes = shared.read_bytes()
        remote_rules = _validate_rules(json.loads(remote_bytes.decode('utf-8')))
        local_bytes = _local_bytes(local)
        if local_bytes != remote_bytes:
            if local_bytes is not None:
                core.atomic_bytes(Path(home)/'backups'/f'model-prices-before-sync-{uuid4().hex}.json', local_bytes)
            if shared.read_bytes() != remote_bytes or _local_bytes(local) != local_bytes:
                raise ValueError('价格文件在同步期间发生变化，请重试')
            core.atomic_bytes(local, remote_bytes)
        elif shared.read_bytes() != remote_bytes or _local_bytes(local) != local_bytes:
            raise ValueError('价格文件在同步期间发生变化，请重试')
        return len(remote_rules)
    remote_text = shared.read_text(encoding='utf-8')
    remote_rules = _validate_rules(json.loads(remote_text))
    local_text = local.read_text(encoding='utf-8') if local.exists() else None
    local_rules = _validate_rules(json.loads(local_text) if local_text is not None else [])
    validate(dict(DEFAULTS, prices=local_rules + remote_rules))
    merged = []
    seen = {}
    for rule in local_rules + remote_rules:
        key = tuple(rule[k] for k in ('provider', 'model', 'effective_from'))
        if key in seen:
            if seen[key] != rule:
                if mode != 'overwrite':
                    raise ValueError('价格规则冲突：' + ' / '.join(key) + '；请先手动核对两份文件')
                merged[merged.index(seen[key])] = rule
                seen[key] = rule
            continue
        seen[key] = rule
        merged.append(rule)
    if mode == 'overwrite' and merged != local_rules and local.exists():
        core.atomic_json(Path(home)/'backups'/f'model-prices-before-sync-{uuid4().hex}.json', local_rules)
    if shared.read_text(encoding='utf-8') != remote_text or (local.read_text(encoding='utf-8') if local.exists() else None) != local_text:
        raise ValueError('价格文件在同步期间发生变化，请重试')
    if merged != remote_rules:
        core.atomic_json(shared, merged)
    if merged != local_rules:
        core.atomic_json(local, merged)
    return len(merged)


def missing_models(home):
    """Group messages still awaiting a persisted reference cost."""
    ledger = Path(home)/'ledger.db'
    if not ledger.is_file():
        return []
    with closing(core.readonly(ledger)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'reference_costs' not in tables:
            return []  # A refresh must first establish which records can be priced.
        class TokenSum:
            def __init__(self):
                self.n = 0
            def step(self, *values):
                self.n += sum(values)
            def finalize(self):
                return str(self.n)  # A complete ledger can exceed SQLite int64.
        db.create_aggregate('token_sum', 5, TokenSum)
        counts = ','.join(core.COUNTS)
        used = ' OR '.join(core.COUNTS)
        maxima = ','.join(f'max({k})' for k in core.COUNTS)
        rows = db.execute(f'''SELECT provider,model,count(*),token_sum({counts}),min(created_ms),max(created_ms),{maxima}
                             FROM usage u LEFT JOIN reference_costs c USING(message_id)
                             WHERE c.message_id IS NULL AND ({used}) GROUP BY provider,model''').fetchall()
    settings = report_settings(home)
    def day(ms):
        return datetime.fromtimestamp(ms/1000, settings['tz']).date().isoformat()
    groups = [dict(provider=p, model=m, messages=n, tokens=int(tokens), first=day(start), last=day(end),
                   fields={k for k,v in zip(core.COUNTS, values) if v})
              for p,m,n,tokens,start,end,*values in rows]
    return sorted(groups, key=lambda g: (-g['tokens'], g['provider'], g['model']))


def price_file(home):
    """Bind a browser edit to the exact file and contents shown to the user."""
    path = active_price_path(home)
    original = _local_bytes(path)
    rules = json.loads(original.decode('utf-8')) if original is not None else []
    if not isinstance(rules, list):
        raise ValueError('价格文件必须是数组')
    version = hashlib.sha256(str(path.resolve()).encode() + b'\0' + (original or b'')).hexdigest()
    return path, original, rules, version


def _edit_bands(old, rule, bands):
    """Apply rate-only edits while retaining the original calendar and tier conditions."""
    peak = old['pricing_type'] == 'deepseek_legacy'
    existing = [old['peak']] if peak else old.get('tiers', [])
    if (not isinstance(bands, list) or len(bands) != len(existing)
            or rule.get('currency') != old.get('currency', 'CNY') or 'context_rates' in rule):
        raise ValueError('分档或币种已变化，请重新打开该规则。')
    fields = {'input', 'output', 'cache_read', 'reasoning' if peak else 'cache_write'}

    def edited(before, values):
        if not isinstance(values, dict) or set(values) - fields:
            raise ValueError('只能修改现有分档的单价。')
        return {**{k: v for k, v in before.items() if k not in fields}, **values}

    if (set(rule) & set(core.COUNTS)) - fields:
        raise ValueError('此分档不支持该单价。')
    result = {k: v for k, v in old.items() if k not in fields | {'multiplier', 'fixed_fx'}}
    result.update(rule)
    updated = [edited(before, values) for before, values in zip(existing, bands)]
    if peak:
        result['peak'] = updated[0]
    elif existing:
        result['tiers'] = updated
    return result


def _rule_change(home, rule, replace_index, version, bands=None):
    from .reporting import settings, validate
    path, original, rules, current = price_file(home)
    if (replace_index is not None or version is not None) and version != current:
        raise ValueError('价格文件已变化，请重新加载后再编辑。')
    base = settings(home)
    validate(dict(base, prices=[*rules, rule]))
    keys = ('provider', 'model', 'effective_from')

    def matches(p):
        return all(p[k] == rule[k] for k in keys)

    if replace_index is not None:
        if type(replace_index) is not int or not 0 <= replace_index < len(rules) or not matches(rules[replace_index]):
            raise ValueError('只能覆盖选定的供应商、模型和生效日期。')
        old = rules[replace_index]
        if 'pricing_type' in old:
            rule = _edit_bands(old, rule, bands)
        else:
            if bands is not None:
                raise ValueError('所选规则不包含供应商分档。')
            # Preserve notes and extra metadata, but a cleared rate becomes unknown.
            rule = {**{k: v for k, v in old.items() if k not in (*core.COUNTS, 'context_rates', 'fixed_fx', 'multiplier')}, **rule}
        rules[replace_index] = rule
    else:
        if bands is not None:
            raise ValueError('分档价格需要选择现有规则。')
        names = price_providers(rule['provider'])
        if any(p['provider'] in names and p['provider'] != rule['provider'] and
               p['model'] == rule['model'] and p['effective_from'] == rule['effective_from']
               for p in (*base['prices'], *rules)):
            raise ValueError('共用价格的渠道已有同模型、同日期规则，请编辑原规则。')
        rules.append(rule)
    candidate = validate(dict(base, prices=[*base['prices'], *rules]))
    if sum(matches(p) for p in candidate['prices']) != 1:
        raise ValueError('同供应商、模型和生效日期已有规则，请选择其他日期或手动核对')
    return path, original, rules, candidate, rule


def save_rule(home, rule, *, replace_index=None, version=None, bands=None):
    """Append by default. An explicit replacement requires a version."""
    from .pricing.rules import save_changes
    path, original, rules, _, saved = _rule_change(home, rule, replace_index, version, bands)
    before = json.loads(original)[replace_index] if replace_index is not None else None
    save_changes(Path(home), path, original, rules, [dict(before=before, after=saved)],
                 f"{saved['provider']} / {saved['model']}")
    return saved


def preview_rule(home, rule, *, replace_index=None, version=None, bands=None):
    """Count unresolved records fully covered by a prospective rule."""
    from .dashboard import select_price_rule
    _, _, _, candidate, rule = _rule_change(home, rule, replace_index, version, bands)
    index = price_rule_index(candidate)
    providers = configured_providers()
    ledger = Path(home)/'ledger.db'
    with closing(core.readonly(ledger)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_costs'").fetchone():
            raise ValueError('请先刷新台账，再维护模型价格。')
        scope, params = rule_scope(rule)
        sql = 'SELECT ' + ','.join('u.' + f for f in core.FIELDS) + ' FROM usage u LEFT JOIN reference_costs c ON c.message_id=u.message_id WHERE c.message_id IS NULL AND ' + scope
        from .pricing.history import exists
        if exists(db, 'price_locks'):
            sql += ' AND NOT EXISTS (SELECT 1 FROM price_locks l WHERE l.message_id=u.message_id)'
        rows = [dict(zip(core.FIELDS, row)) for row in db.execute(sql, params)]
    count = 0
    for row in rows:
        if (select_price_rule(row, candidate, index) is rule and any(row[k] for k in core.COUNTS)
                and not pending_estimate(row, providers, candidate, index, {})[1]):
            count += 1
    return count


def _overview_price(row, providers, settings, index, snapshot):
    """Describe the reference unit prices for one message, not its frozen amount."""
    from .dashboard import configured_tariff, local_price

    def summary(source, tier, rates=None, **extra):
        return dict(source=source, tier=tier, rates=rates, **extra)

    if not any(row[k] for k in core.COUNTS):
        if row['cost']:
            return summary('消息原始费用', '无 Token 明细 · 使用原始费用（USD）')
        return summary('无计费用量', '无 Token 用量或原始费用')
    configured = configured_tariff(row, providers, settings)
    if configured is not None:
        tariff, _ = configured
        source = '~/.config/opencode/opencode.json'
        kind, fx = 'opencode_context', exchange_rate(row, settings)
    else:
        origin, price = local_price(row, settings, index, snapshot)
        if origin == 'free':
            return summary('报表免费渠道配置', '免费渠道 · ¥0', suggested=dict.fromkeys(core.COUNTS, 0))
        if origin == 'recorded':
            if row['cost']:
                return summary('消息原始费用', '无适用单价 · 使用原始费用（USD）')
            return summary('无适用单价', '缺价 · 无适用单价或原始费用', unpriced=True)
        if origin == 'snapshot':
            source = snapshot.get('source') or 'reverix-prices.json'
            if snapshot.get('retrieved'):
                source += f"（{snapshot['retrieved']}）"
            kind, fx = 'reverix_legacy', 1
        else:
            source = price.get('source') or '本地价格配置'
            kind = price.get('pricing_type')
            fx = (exchange_rate(row, settings, price) if price.get('currency') == 'USD' else 1) * price.get('multiplier', 1)
        tariff = select_tariff(row, price, kind)
    if tariff is None:
        return summary(source, '缺价 · 无法识别单价', unpriced=True)
    tier, rates = tariff
    combined = kind in ('reverix_legacy', 'opencode_context')
    fields = [('输入', 'input'), ('输出/推理' if combined else '输出', 'output')]
    if not combined:
        fields.append(('推理', 'reasoning'))
    values, missing = [], []
    for label, key in fields + [('缓存读', 'cache_read'), ('缓存写', 'cache_write')]:
        value = rates.get(key)
        if value is None:
            values.append(f'{label} —')
            if row[key] or (combined and key == 'output' and row['reasoning']):
                missing.append(label)
        else:
            cny = value * fx
            if not core.finite_number(cny):
                values.append(f'{label} 超出范围')
                continue
            # Don't round a small but nonzero rate down to a displayed free rate.
            text = f'{cny:g}' if 0 < cny < .00005 else f'{cny:.4f}'
            values.append(f'{label} ¥{text}')
    if missing:
        tier += ' · 本条缺' + '、'.join(missing) + '单价'
    result = summary(source, tier, '  ·  '.join(values), unpriced=bool(missing))
    if configured is not None:
        # A suggested fixed price is just the latest matching band, in original USD.
        suggested = {key: rates[key] for key in core.COUNTS if key in rates}
        if 'output' in suggested:
            suggested['reasoning'] = suggested['output']
        result.update(live=True, suggested=dict(suggested, currency='USD'))
    return result


# An empty in-progress message cannot select a tariff. Prefer a token sample,
# then a recorded charge, while keeping models with only empty rows visible.
_SAMPLE_ORDER = (f"CASE WHEN {' OR '.join(core.COUNTS)} THEN 2 WHEN cost > 0 THEN 1 ELSE 0 END DESC, "
                 "created_ms DESC, message_id DESC")


def _price_sample(samples, provider, model):
    """Use one context tier across shared channels, only for the price overview."""
    own = samples[provider, model]
    names = price_providers(provider)
    if len(names) == 1:
        return own
    candidates = (samples[name, model] for name in names if (name, model) in samples)
    return max((r for r in candidates if any(r[k] for k in core.COUNTS)),
               key=lambda r: (r['created_ms'], r['message_id']), default=own)


def latest_prices(home):
    """Show the same applicable rates as the terminal, one sample per model."""
    ledger = Path(home)/'ledger.db'
    if not ledger.is_file():
        return []
    settings = report_settings(home)
    index = price_rule_index(settings)
    snapshot, providers = legacy_snapshot(home), configured_providers()
    fields = ','.join(core.FIELDS)
    sql = (f'SELECT {fields} FROM (SELECT {fields}, ROW_NUMBER() OVER '
           f'(PARTITION BY provider, model ORDER BY {_SAMPLE_ORDER}) AS n '
           'FROM usage) WHERE n=1 ORDER BY provider, model')
    result = []
    with closing(core.readonly(ledger)) as db:
        rows = (dict(zip(core.FIELDS, values)) for values in db.execute(sql))
        samples = {(r['provider'], r['model']): r for r in rows}
    for provider, model in samples:
        row = _price_sample(samples, provider, model)
        info = _overview_price(row, providers, settings, index, snapshot)
        date = datetime.fromtimestamp(row['created_ms']/1000, settings['tz']).date().isoformat()
        result.append(dict(provider=provider, model=model, date=date, sample_provider=row['provider'], **info))
    return result


def overview(home, device, width=76):
    home = Path(home)
    guide = 'https://github.com/Deal23/opencode-usage/blob/main/docs/AI-PRICE-GUIDE.md'
    header = ['模型参考价格 · 台账中的模型',
              '更新价格：可请自己的 AI 按工作文档核实并更新；本工具不会自动调用 AI。',
              f'工作目录：{home}',
              f'AI 工作文档：{guide}',
              f"价格文件：{active_price_path(home)}",
              '可告诉 AI：请按上述工作文档检查本工作目录的模型缺价并更新价格。']
    ledger = home/'ledger.db'
    if not ledger.is_file():
        return header + ['暂无台账，请先刷新或导入快照。']
    settings = report_settings(home)
    index = price_rule_index(settings)
    snapshot = legacy_snapshot(home)
    providers = configured_providers()
    with closing(core.readonly(ledger)) as db:
        sql = f"SELECT {','.join(core.FIELDS)} FROM usage ORDER BY {_SAMPLE_ORDER}"
        rows = [dict(zip(core.FIELDS, row)) for row in db.execute(sql)]
        has_frozen = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_costs'").fetchone() is not None
    missing_by_model = {(g['provider'], g['model']): g['messages'] for g in missing_models(home)} if has_frozen else None
    groups = {}
    for row in rows:
        groups.setdefault((row['provider'], row['model']), []).append(row)
    result = header + [f"单位：人民币元 / 百万 Token  ·  美元汇率 {settings['usd_to_cny']:g}",
                       '包含所有设备及无来源记录；优先匹配最近有 Token 的消息，不重算已保存费用。',
                       '上下文 = 输入 + 缓存读写；峰谷时段按北京时间。']
    if not groups:
        return result + ['暂无模型用量；请先刷新或导入。']
    sources = {}
    grouped_lines = {}
    ordered_providers = sorted({p for p, _ in groups}, key=lambda p: (-sum(sum(r[k] for k in core.COUNTS) for (prov, _), rs in groups.items() if prov == p for r in rs), p))
    supplier_numbers = {provider: index for index, provider in enumerate(ordered_providers, 1)}
    ordered = sorted(groups.items(), key=lambda item: (supplier_numbers[item[0][0]], -sum(sum(r[k] for k in core.COUNTS) for r in item[1]), item[0][1]))
    counts = {}
    samples = {key: records[0] for key, records in groups.items()}
    for (provider, model), records in ordered:
        counts[provider] = counts.get(provider, 0) + 1
        lines = grouped_lines.setdefault(provider, [])
        latest = _price_sample(samples, provider, model)
        seconds, ms = divmod(latest['created_ms'], 1000)
        local = datetime.fromtimestamp(seconds, settings['tz']).replace(microsecond=ms * 1000)
        stamp = local.isoformat(' ', timespec='milliseconds' if ms else 'seconds')
        if latest['provider'] != provider:
            stamp = f"共用 {latest['provider']} · {stamp}"
        info = _overview_price(latest, providers, settings, index, snapshot)
        sources.setdefault(provider, set()).add(info['source'])
        lines += ['', f'{supplier_numbers[provider]}.{counts[provider]}  {model}',
                  f"  {stamp} · 上下文 {context_tokens(latest):,} · {info['tier']}"]
        if info['rates']:
            lines.append('  ' + info['rates'])
        missing = (missing_by_model.get((provider, model), 0) if missing_by_model is not None else
                   sum(pending_estimate(r, providers, settings, index, snapshot)[1] for r in records))
        if missing:
            lines += [f'  缺价 {missing:,} 条']
    from .textboard import cell_width
    for provider, entries in grouped_lines.items():
        title = f'── {supplier_numbers[provider]}. {provider} '
        heading = title + '─' * max(2, min(120, max(20, width)) - cell_width(title))
        result += ['', heading, *entries,
                   '  参考来源：' + ' · '.join(sorted(sources.get(provider, [])))]
    return result
