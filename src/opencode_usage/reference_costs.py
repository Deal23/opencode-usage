"""Freeze reference costs per message; retry only records without a price."""
from contextlib import closing
from datetime import datetime, timezone, timedelta
import json
import re

from . import core
from .workspace import price_path


def reverix_price(row, snapshot):
    models = snapshot.get('models', {}) if isinstance(snapshot, dict) else {}
    price = models.get(row['model']) if isinstance(models, dict) else None
    if not isinstance(price, dict):
        return None
    rate = dict(price)
    context = row['input'] + row['cache_read'] + row['cache_write']
    local = datetime.fromtimestamp(row['created_ms'] / 1000, timezone(timedelta(hours=8)))
    selected_context = None
    selected_threshold = None
    selected_peak = None
    tiers = price.get('tiers', [])
    if not isinstance(tiers, list):
        return None
    for tier in tiers:
        if not isinstance(tier, dict):
            return None
        condition = tier.get('condition', '')
        if not isinstance(condition, str):
            return None
        match = re.fullmatch(r'上下文\s*(>|≥)\s*([\d,]+)', condition)
        if match:
            try:
                threshold = int(match[2].replace(',', ''))
            except ValueError:
                return None
            matches = context > threshold if match[1] == '>' else context >= threshold
            if matches and (selected_threshold is None or threshold > selected_threshold):
                selected_context, selected_threshold = tier, threshold
        elif '工作日高峰' in condition and local.weekday() < 5 and (9 <= local.hour < 12 or 14 <= local.hour < 18):
            selected_peak = tier
    # Context tiers are alternatives: the greatest matching threshold wins,
    # independent of JSON order. A matching peak tariff is then applied as the
    # time-specific override.
    if selected_context is not None:
        rate.update(selected_context)
    if selected_peak is not None:
        rate.update(selected_peak)
    counts = {'input': row['input'], 'output': row['output'] + row['reasoning'],
              'cache_read': row['cache_read'], 'cache_write': row['cache_write']}
    if any(n and rate.get(k) is None for k, n in counts.items()):
        return None
    if any(value is not None and (not core.finite_number(value) or value < 0)
           for value in (rate.get(k) for k in counts)):
        return None
    if any(n and rate.get(k) is None for k, n in counts.items()):
        return None
    amount = sum(n * (rate.get(k) or 0) for k, n in counts.items()) / 1_000_000
    return amount if core.finite_number(amount) else None


def refresh(ledger, home, settings=None, providers=None):
    """Freeze missing estimates, using the workspace pricing context by default."""
    from .dashboard import configured_estimate
    from .reporting import migration_marker_path, price_rule_index, reference_estimate, report_settings
    if settings is None:
        settings = report_settings(home)
    if providers is None:
        from .interaction import configured_providers
        providers = configured_providers()
    path = price_path(home, 'reverix-prices.json')
    migrated = migration_marker_path(home, 'reverix-price-migration.json').exists()
    snapshot = json.loads(path.read_text(encoding='utf-8')) if path.exists() and not migrated else {}
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('models', {}), dict):
        raise ValueError('旧版 Reverix 价格格式无效')
    price_index = price_rule_index(settings)
    with closing(core.connect(ledger)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS reference_costs (message_id TEXT PRIMARY KEY, cost_cny REAL NOT NULL, source TEXT NOT NULL, calculated_at TEXT NOT NULL)')
        # Older builds could persist an overflowed estimate. Treat it as missing
        # so a corrected price can be retried instead of poisoning every report.
        db.execute('DELETE FROM reference_costs WHERE cost_cny > ?', (1.7976931348623157e308,))
        query = 'SELECT ' + ','.join('u.' + k for k in core.FIELDS) + ' FROM usage u LEFT JOIN reference_costs r ON r.message_id=u.message_id WHERE r.message_id IS NULL'
        for values in db.execute(query).fetchall():
            row = dict(zip(core.FIELDS, values))
            has_tokens = any(row[k] for k in core.COUNTS)
            if not has_tokens and not row['cost']:
                continue
            # Token tariffs do not apply to a recorded charge without tokens.
            date = datetime.fromtimestamp(row['created_ms'] / 1000, settings['tz']).date().isoformat()
            explicit = any(price['effective_from'] <= date for price in price_index.get((row['provider'], row['model']), []))
            configured = configured_estimate(row, providers, settings) if has_tokens else None
            legacy = has_tokens and row['provider'] == 'reverix' and row['model'] in snapshot.get('models', {}) and not explicit
            price = reverix_price(row, snapshot) if configured is None and legacy else None
            if configured is not None:
                amount, missing, source = configured, False, 'OpenCode 配置'
            elif price is not None:
                amount, missing, source = price, False, 'reverix-prices.json'
            elif legacy:
                # A partial price cannot safely price a record with additional token types.
                amount, missing, source = 0, True, 'reverix-prices.json'
            else:
                amount, missing = reference_estimate(row, providers, settings, price_index=price_index)
                source = 'report rules / source cost'
            if not missing:
                db.execute('INSERT OR IGNORE INTO reference_costs VALUES (?,?,?,?)',
                           (row['message_id'], amount, source, datetime.now(timezone.utc).isoformat()))
