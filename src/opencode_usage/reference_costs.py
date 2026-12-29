"""Freeze reference costs per message; retry only records without a price."""
from contextlib import closing
from datetime import datetime, timezone, timedelta
import json
import re

from . import core
from .workspace import price_path

BEIJING = timezone(timedelta(hours=8))


def context_tokens(row):
    return row['input'] + row['cache_read'] + row['cache_write']


def _weekday_peak(local):
    return local.weekday() < 5 and (9 <= local.hour < 12 or 14 <= local.hour < 18)


def select_tariff(row, price, kind):
    """Return (matched tier label, unit rates), without pricing or changing a message."""
    if not isinstance(price, dict):
        return None
    if kind == 'deepseek_legacy':
        local = datetime.fromtimestamp(row['created_ms'] / 1000, BEIJING)
        day = local.date().isoformat()
        in_window = price['window_start'] <= day <= price['window_end']
        if not in_window or (day not in price['holidays'] and _weekday_peak(local)):
            label, rates = '峰时价', price['peak']
        else:
            label, rates = '谷时价', price
        # Historical tariffs lack reasoning and cache-write rates. An explicit
        # rule may supply reasoning, but never infer an unbilled cache-write rate.
        return label, {k: rates[k] for k in ('input', 'cache_read', 'output', 'reasoning') if k in rates}
    if kind not in ('reverix_legacy', 'opencode_context'):
        from .pricing.engine import fixed_tariff
        return fixed_tariff(row, price)
    return _context_tariff(row, price, overlay=kind == 'reverix_legacy')


def _context_tariff(row, price, overlay):
    context = context_tokens(row)
    selected_context = selected_threshold = selected_peak = None
    labels = []
    tiers = price.get('tiers', [])
    if not isinstance(tiers, list):
        return None
    pattern = r'上下文\s*(>|≥)\s*([\d,]+)' if overlay else r'上下文\s*(>)\s*(\d+)'
    for tier in tiers:
        if not isinstance(tier, dict) or not isinstance(tier.get('condition', ''), str):
            return None
        condition = tier.get('condition', '')
        match = re.fullmatch(pattern, condition)
        if match:
            try:
                threshold = int(match[2].replace(',', ''))
            except ValueError:
                return None
            matches = context > threshold if match[1] == '>' else context >= threshold
            if matches and (selected_threshold is None or threshold > selected_threshold):
                selected_context, selected_threshold = tier, threshold
                labels = [f'上下文 {match[1]} {threshold:,}']
        elif overlay and '工作日高峰' in condition:
            local = datetime.fromtimestamp(row['created_ms'] / 1000, BEIJING)
            if _weekday_peak(local):
                selected_peak = tier
    # OpenCode replaces the whole base rate. Reverix overlays the largest
    # matching context tier on the base, then applies the peak overrides last.
    rate = price
    if selected_context is not None:
        rate = {**price, **selected_context} if overlay else selected_context
    if selected_peak is not None:
        rate = {**rate, **selected_peak}
        labels.append('工作日高峰')
    if any(v is not None and (not core.finite_number(v) or v < 0)
           for v in (rate.get(k) for k in ('input', 'output', 'cache_read', 'cache_write'))):
        return None
    return ' + '.join(labels) or '基础价', rate


def context_amount(row, tariff):
    """Amount in tariff currency; Reverix and OpenCode both bill reasoning as output."""
    if tariff is None:
        return None
    _, rate = tariff
    counts = {'input': row['input'], 'output': row['output'] + row['reasoning'],
              'cache_read': row['cache_read'], 'cache_write': row['cache_write']}
    if any(n and rate.get(k) is None for k, n in counts.items()):
        return None
    amount = sum(n * (rate.get(k) or 0) for k, n in counts.items()) / 1_000_000
    return amount if core.finite_number(amount) else None


def reverix_price(row, snapshot):
    models = snapshot.get('models', {}) if isinstance(snapshot, dict) else {}
    price = models.get(row['model']) if isinstance(models, dict) else None
    return context_amount(row, select_tariff(row, price, 'reverix_legacy'))


def legacy_snapshot(home):
    from .reporting import migration_marker_path
    path = price_path(home, 'reverix-prices.json')
    migrated = migration_marker_path(home, 'reverix-price-migration.json').exists()
    snapshot = json.loads(path.read_text(encoding='utf-8')) if path.exists() and not migrated else {}
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('models', {}), dict):
        raise ValueError('旧版 Reverix 价格格式无效')
    return snapshot


def pending_estimate(row, providers, settings, price_index, snapshot):
    """Price a not-yet-frozen message; also used for counts in a pre-freeze ledger."""
    from .dashboard import configured_estimate, local_price
    from .reporting import reference_estimate
    if any(row[k] for k in core.COUNTS):
        configured = configured_estimate(row, providers, settings)
        if configured is not None:
            return configured, False, 'OpenCode 配置'
        if snapshot and local_price(row, settings, price_index, snapshot)[0] == 'snapshot':
            amount = reverix_price(row, snapshot)
            return (amount or 0.0), amount is None, 'reverix-prices.json'
    amount, missing = reference_estimate(row, {}, settings, price_index=price_index)
    from .dashboard import select_price_rule
    price = select_price_rule(row, settings, price_index) if any(row[k] for k in core.COUNTS) else None
    if price:
        source = f"{price.get('source') or '价格规则'} · {price['effective_from']}"
    elif row['provider'] in settings['free_providers'] and not amount:
        source = '免费渠道'
    else:
        source = '原始费用' if row['cost'] else '内置价格'
    return amount, missing, source


def refresh(ledger, home, settings=None, providers=None, *, only_rule=None):
    """Freeze missing estimates. With only_rule, return costs added for that rule."""
    from .dashboard import select_price_rule
    from .reporting import price_rule_index, report_settings
    if settings is None:
        settings = report_settings(home)
    if providers is None:
        from .interaction import configured_providers
        providers = configured_providers()
    snapshot = legacy_snapshot(home)
    price_index = price_rule_index(settings)
    changes = {}
    with closing(core.connect(ledger)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS reference_costs (message_id TEXT PRIMARY KEY, cost_cny REAL NOT NULL, source TEXT NOT NULL, calculated_at TEXT NOT NULL)')
        from .pricing.history import exists
        from .pricing.overrides import lock_amount
        has_locks = exists(db, 'price_locks')
        # Older builds could persist an overflowed estimate. Treat it as missing
        # so a corrected price can be retried instead of poisoning every report.
        if only_rule is None:
            db.execute('DELETE FROM reference_costs WHERE cost_cny > ?', (1.7976931348623157e308,))
        query = 'SELECT ' + ','.join('u.' + k for k in core.FIELDS)
        query += ',l.spec FROM usage u LEFT JOIN price_locks l ON l.message_id=u.message_id' if has_locks else ',NULL FROM usage u'
        query += ' LEFT JOIN reference_costs r ON r.message_id=u.message_id WHERE r.message_id IS NULL'
        params = ()
        if only_rule is not None:
            from .pricing.engine import rule_scope
            scope, params = rule_scope(only_rule)
            query += ' AND ' + scope
        for values in db.execute(query, params).fetchall():
            row = dict(zip(core.FIELDS, values))
            has_tokens = any(row[k] for k in core.COUNTS)
            if only_rule is not None and (not has_tokens or select_price_rule(row, settings, price_index) != only_rule):
                continue
            if not has_tokens and not row['cost'] and not values[-1]:
                continue
            if values[-1]:
                if only_rule is not None:
                    continue
                amount, source = lock_amount(row, json.loads(values[-1]), settings)
                missing = amount is None
            else:
                amount, missing, source = pending_estimate(row, providers, settings, price_index, snapshot)
            if not missing:
                result = db.execute('INSERT OR IGNORE INTO reference_costs VALUES (?,?,?,?)',
                                    (row['message_id'], amount, source, datetime.now(timezone.utc).isoformat()))
                if only_rule is not None and result.rowcount:
                    changes[row['message_id']] = amount
    if only_rule is not None:
        return changes
