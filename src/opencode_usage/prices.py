"""Model price overview and safe manual pricing of unpriced messages."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path

from . import core
from .reporting import (migration_marker_path, opencode_providers,
                        reference_estimate, report_settings)
from .workspace import price_path, active_price_path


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
                from uuid import uuid4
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
        from uuid import uuid4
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
        sql = 'SELECT ' + ','.join('u.' + f for f in core.FIELDS) + ' FROM usage u LEFT JOIN reference_costs c ON c.message_id=u.message_id WHERE c.message_id IS NULL'
        rows = [dict(zip(core.FIELDS, row)) for row in db.execute(sql)]
    settings = report_settings(home)
    groups = {}
    for row in rows:
        if not any(row[k] for k in core.COUNTS):
            continue
        key = row['provider'], row['model']
        group = groups.setdefault(key, dict(provider=key[0], model=key[1], messages=0, tokens=0, fields=set(), dates=[]))
        group['messages'] += 1
        group['tokens'] += sum(row[k] for k in core.COUNTS)
        group['fields'].update(k for k in core.COUNTS if row[k])
        group['dates'].append(datetime.fromtimestamp(row['created_ms']/1000, settings['tz']).date().isoformat())
    for group in groups.values():
        group['first'], group['last'] = min(group['dates']), max(group['dates'])
        del group['dates']
    return sorted(groups.values(), key=lambda g: (-g['tokens'], g['provider'], g['model']))


def save_rule(home, rule):
    """Append a validated rule without replacing existing user configuration."""
    from .reporting import validate, settings
    path = active_price_path(home)
    original = path.read_text(encoding='utf-8') if path.exists() else None
    rules = json.loads(original) if original is not None else []
    if not isinstance(rules, list):
        raise ValueError('价格文件必须是数组')
    candidate = dict(settings(home))
    candidate['prices'] = [*candidate['prices'], *rules, rule]
    validate(candidate)
    if any(all(p.get(k) == rule[k] for k in ('provider', 'model', 'effective_from')) for p in candidate['prices'][:-1]):
        raise ValueError('同供应商、模型和生效日期已有规则，请选择其他日期或手动核对')
    path.parent.mkdir(parents=True, exist_ok=True)
    if (path.read_text(encoding='utf-8') if path.exists() else None) != original:
        raise ValueError('价格文件在保存期间发生变化，请重试')
    core.atomic_json(path, [*rules, rule])


def preview_rule(home, rule):
    """Count unresolved records fully covered by a prospective rule."""
    settings = report_settings(home)
    ledger = Path(home)/'ledger.db'
    with closing(core.readonly(ledger)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_costs'").fetchone():
            raise ValueError('请先刷新台账，再维护模型价格。')
        sql = 'SELECT ' + ','.join('u.' + f for f in core.FIELDS) + ' FROM usage u LEFT JOIN reference_costs c ON c.message_id=u.message_id WHERE c.message_id IS NULL AND u.provider=? AND u.model=?'
        rows = [dict(zip(core.FIELDS, row)) for row in db.execute(sql, (rule['provider'], rule['model']))]
    candidate = dict(settings, prices=[*settings['prices'], rule])
    count = 0
    for row in rows:
        date = datetime.fromtimestamp(row['created_ms']/1000, settings['tz']).date().isoformat()
        applicable = [p for p in candidate['prices'] if p['provider'] == row['provider'] and p['model'] == row['model'] and p['effective_from'] <= date]
        selected = max(applicable, key=lambda p: p['effective_from']) if applicable else None
        if selected is rule and any(row[k] for k in core.COUNTS) and not reference_estimate(row, {}, candidate)[1]:
            count += 1
    return count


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
    snapshot_path = price_path(home, 'reverix-prices.json')
    migrated = migration_marker_path(home, 'reverix-price-migration.json').exists()
    snapshot = json.loads(snapshot_path.read_text(encoding='utf-8')) if snapshot_path.exists() and not migrated else {'models': {}}
    try:
        providers = opencode_providers()
    except (OSError, ValueError):
        providers = {}
    with closing(core.readonly(ledger)) as db:
        sql = 'SELECT ' + ','.join('u.' + field for field in core.FIELDS) + ' FROM usage u ORDER BY u.created_ms DESC'
        rows = [dict(zip(core.FIELDS, row)) for row in db.execute(sql)]
        has_frozen = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_costs'").fetchone() is not None
    missing_by_model = {(g['provider'], g['model']): g['messages'] for g in missing_models(home)} if has_frozen else None
    groups = {}
    for row in rows:
        groups.setdefault((row['provider'], row['model']), []).append(row)
    lines = header + [f"单位：人民币元 / 百万 Token  ·  美元汇率 {settings['usd_to_cny']:g}",
                      '包含所有设备及无来源记录；按最近消息日期显示价格。']
    if not groups:
        return lines + ['暂无模型用量；请先刷新或导入。']
    sources = {}
    grouped_lines = {}
    def source(provider, value):
        sources.setdefault(provider, set()).add(value)
    ordered_providers = sorted({p for p, _ in groups}, key=lambda p: (-sum(sum(r[k] for k in core.COUNTS) for (prov, _), rs in groups.items() if prov == p for r in rs), p))
    supplier_numbers = {provider: index for index, provider in enumerate(ordered_providers, 1)}
    ordered = sorted(groups.items(), key=lambda item: (supplier_numbers[item[0][0]], -sum(sum(r[k] for k in core.COUNTS) for r in item[1]), item[0][1]))
    counts = {}
    for (provider, model), records in ordered:
        counts[provider] = counts.get(provider, 0) + 1
        lines = grouped_lines.setdefault(provider, [])
        latest = records[0]
        date = datetime.fromtimestamp(latest['created_ms']/1000, settings['tz']).date().isoformat()
        rules = [p for p in settings['prices'] if p['provider'] == provider and p['model'] == model and p['effective_from'] <= date]
        lines += ['', f'{supplier_numbers[provider]}.{counts[provider]}  {model}']
        model_config = providers.get(provider, {}).get('models', {}).get(model, {})
        from .dashboard import configured_estimate
        if configured_estimate(latest, providers, settings) is not None:
            source(provider, '~/.config/opencode/opencode.json（当天及以后）')
            lines += ['  使用 OpenCode 配置价格']
        elif rules:
            rule = max(rules, key=lambda p: p['effective_from'])
            source(provider, rule.get('source') or '本地价格配置')
            fx = settings['usd_to_cny'] if rule.get('currency', 'CNY') == 'USD' else 1
            labels = [('输入', 'input'), ('输出', 'output'), ('推理', 'reasoning'), ('缓存读', 'cache_read'), ('缓存写', 'cache_write')]
            lines += ['  ' + '  ·  '.join(f"{label} ¥{rule[key]*fx:.4f}" if rule.get(key) is not None else f'{label} —' for label, key in labels)]
        elif provider in settings['free_providers']:
            source(provider, '报表免费渠道配置')
            lines += ['  免费渠道 · 输入、输出及缓存 ¥0']
        elif provider == 'deepseek' and model in ('deepseek-flash', 'deepseek-v4-pro') and not settings.get('deepseek_prices_migrated'):
            source(provider, '内置 DeepSeek 历史参考规则')
            peak, off = ((2, .04, 8), (1, .02, 4)) if model == 'deepseek-flash' else ((9, .30, 27), (4.5, .15, 13.5))
            lines += [f'  峰时  输入 ¥{peak[0]:.4f}  ·  缓存读 ¥{peak[1]:.4f}  ·  输出 ¥{peak[2]:.4f}',
                      f'  谷时  输入 ¥{off[0]:.4f}  ·  缓存读 ¥{off[1]:.4f}  ·  输出 ¥{off[2]:.4f}',
                      '  缓存写 —']
        elif provider == 'reverix' and model in snapshot['models']:
            price = snapshot['models'][model]
            source(provider, snapshot['source'] + '（' + snapshot['retrieved'] + '）')
            for label, rate in [('基础价', price), *[(tier['condition'], tier) for tier in price.get('tiers', [])]]:
                values = [('输入', 'input'), ('输出/推理', 'output'), ('缓存读', 'cache_read'), ('缓存写', 'cache_write')]
                lines += [f'  {label}  ·  ' + '  ·  '.join(f'{name} ¥{rate[key]:.4f}' if key in rate else f'{name} —' for name, key in values)]
        elif provider.startswith('reverix'):
            model_config = providers.get(provider, {}).get('models', {}).get(model, {})
            rates = model_config.get('cost') if isinstance(model_config, dict) else None
            rates = [rates] if isinstance(rates, dict) else rates if isinstance(rates, list) else []
            source(provider, '~/.config/opencode/opencode.json' if rates else '消息原始费用')
            for rate in rates:
                if not isinstance(rate, dict):
                    continue
                cache = rate.get('cache') if isinstance(rate.get('cache'), dict) else {}
                tier = rate.get('tier')
                label = f"上下文 > {tier['size']:,}" if isinstance(tier, dict) and tier.get('type') == 'context' and isinstance(tier.get('size'), (int, float)) else '基础价'
                values = [('输入', rate.get('input')), ('输出/推理', rate.get('output')), ('缓存读', cache.get('read')), ('缓存写', cache.get('write'))]
                lines += [f"  {label}  ·  " + '  ·  '.join(f'{key} ¥{value*settings["usd_to_cny"]:.4f}' if isinstance(value, (int, float)) else f'{key} —' for key, value in values)]
            if not rates:
                lines += ['  单价未配置 · 使用原始费用']
        else:
            source(provider, '消息原始费用')
            lines += ['  单价未配置 · 使用原始费用']
        missing = missing_by_model.get((provider, model), 0) if missing_by_model is not None else sum(reference_estimate(r, providers, settings)[1] for r in records)
        if missing:
            lines += [f'  缺价 {missing:,} 条']
    result = header + [f"单位：人民币元 / 百万 Token  ·  美元汇率 {settings['usd_to_cny']:g}",
                       '包含所有设备及无来源记录；按最近消息日期显示价格。']
    from .textboard import cell_width
    for provider, entries in grouped_lines.items():
        title = f'── {supplier_numbers[provider]}. {provider} '
        heading = title + '─' * max(2, min(120, max(20, width)) - cell_width(title))
        result += ['', heading, *entries,
                   '  参考来源：' + ' · '.join(sorted(sources.get(provider, [])))]
    return result
