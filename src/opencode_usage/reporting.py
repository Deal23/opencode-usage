"""Validated, portable report settings; no credentials belong here."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from .core import finite_number
from .pricing.engine import price_providers
from .workspace import price_path, active_price_path

DEFAULTS = dict(timezone_offset=8, usd_to_cny=6.666,
                free_providers=['relay-ai', 'intern', 'paratera'], prices=[])
PRICE_MIGRATION_MARKERS = ('opencode-price-migration.json',
                           'deepseek-price-migration.json',
                           'reverix-price-migration.json')


def migration_marker_path(home, name):
    """Resolve current or legacy marker locations without hiding conflicts."""
    if name not in PRICE_MIGRATION_MARKERS:
        raise ValueError('未知价格迁移标记')
    home = Path(home)
    folder = home/'.state'
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise ValueError('内部状态目录 .state 不可用')
    legacy, current = home/name, folder/name
    if legacy.is_symlink() or current.is_symlink():
        raise ValueError('价格迁移标记不能是符号链接')
    if legacy.exists() and current.exists():
        raise ValueError(f'价格迁移标记位置冲突：{name}')
    if current.exists():
        return current
    if legacy.exists():
        return legacy
    return current


def opencode_providers():
    """Load and validate the provider mapping used for current OpenCode prices."""
    path = Path.home()/'.config/opencode/opencode.json'
    if not path.exists():
        return {}
    config = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(config, dict):
        raise ValueError('OpenCode 配置必须是 JSON 对象')
    providers = config.get('providers', {})
    if not isinstance(providers, dict):
        raise ValueError('OpenCode providers 必须是对象')
    for provider, info in providers.items():
        if not isinstance(provider, str) or not isinstance(info, dict):
            raise ValueError('OpenCode 供应商配置无效')
        models = info.get('models', {})
        if not isinstance(models, dict):
            raise ValueError(f'OpenCode 模型配置无效：{provider}')
        for model, model_config in models.items():
            if not isinstance(model, str) or not isinstance(model_config, dict):
                raise ValueError(f'OpenCode 模型配置无效：{provider}/{model}')
    return providers


def stage_report_settings(home, target):
    """Materialize the effective interactive pricing inputs in an isolated folder."""
    from . import core
    home, target = Path(home), Path(target)
    base = settings(home)
    active = active_price_path(home)
    active_bytes = active.read_bytes() if active.exists() else None
    core.atomic_json(target/'report-settings.json',
                     {key: base[key] for key in (*DEFAULTS, 'fx_history') if key in base})
    if active_bytes is not None:
        core.atomic_bytes(target/'prices/model-prices.json', active_bytes)
    for name in PRICE_MIGRATION_MARKERS:
        source = migration_marker_path(home, name)
        if source.exists():
            core.atomic_bytes(target/'.state'/name, source.read_bytes())
    return report_settings(target)


def price_rule_index(settings):
    """Group rules once so per-message estimation does not scan the full file."""
    index = {}
    for rule in (settings or {}).get('prices', []):
        index.setdefault((price_providers(rule['provider'])[0], rule['model']), []).append(rule)
    for rules in index.values():
        rules.sort(key=lambda rule: rule['effective_from'])
    return index


def reference_estimate(row, providers, settings=None, price_index=None):
    """Estimate without silently dropping separately reported DeepSeek reasoning tokens.

    The historical DeepSeek tariffs define input, cache-read and output rates only.
    There is no local evidence that reasoning is billed at the output rate, so those
    records stay missing instead of being undercounted.
    """
    from .dashboard import configured_estimate, estimate, select_price_rule
    amount, missing = estimate(row, providers, settings, price_index=price_index)
    if missing or row['provider'] != 'deepseek' or not row['reasoning']:
        return amount, missing
    if settings and row['provider'] in settings['free_providers']:
        return amount, missing
    if configured_estimate(row, providers, settings) is not None:
        return amount, missing
    if row['cache_write']:
        return amount, missing
    selected = select_price_rule(row, settings, price_index)
    legacy = selected is not None and selected.get('pricing_type') == 'deepseek_legacy'
    builtin = (selected is None and row['model'] in ('deepseek-flash', 'deepseek-v4-pro')
               and not (settings and settings.get('deepseek_prices_migrated')))
    if legacy:
        from .reference_costs import select_tariff
        tariff = select_tariff(row, selected, 'deepseek_legacy')
        if tariff is None or tariff[1].get('reasoning') is None:
            return 0.0, True
    return (0.0, True) if builtin else (amount, missing)


def settings(home):
    path = Path(home)/'report-settings.json'
    data = dict(DEFAULTS)
    if path.exists():
        value = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            raise ValueError('报表设置必须是 JSON 对象')
        data.update(value)
    return validate(data)


def report_settings(home):
    data = settings(home)
    path = active_price_path(home)
    extra = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
    if not isinstance(extra, list):
        raise ValueError('价格文件必须是数组')
    # On identical dates explicit report settings take precedence.
    data['prices'] = data['prices'] + extra
    data['opencode_prices_migrated'] = migration_marker_path(home, 'opencode-price-migration.json').exists()
    data['deepseek_prices_migrated'] = migration_marker_path(home, 'deepseek-price-migration.json').exists()
    return validate(data)


def migrate_price_rules(home):
    """Consolidate rules and remove legacy prices only after verified backup."""
    from . import core
    home = Path(home)
    path = price_path(home, 'model-prices.json')
    legacy = home/'report-settings.json'
    value = json.loads(legacy.read_text(encoding='utf-8')) if legacy.exists() else {}
    existing = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
    if not isinstance(value, dict) or not isinstance(existing, list):
        raise ValueError('价格配置格式无效，迁移未执行')
    old = value.get('prices', [])
    if not isinstance(old, list):
        raise ValueError('报表价格规则格式无效，迁移未执行')
    # Legacy report rules took precedence on identical effective dates.
    validate(dict(DEFAULTS, prices=old + existing))
    old_keys = {(p['provider'], p['model'], p['effective_from']) for p in old}
    merged = list(old) + [rule for rule in existing if (rule['provider'], rule['model'], rule['effective_from']) not in old_keys]
    builtin_marker = migration_marker_path(home, 'deepseek-price-migration.json')
    builtin = []
    if not builtin_marker.exists():
        from .price_migration import deepseek_rules
        keys = {(p['provider'], p['model'], p['effective_from']) for p in merged}
        builtin = [p for p in deepseek_rules() if (p['provider'], p['model'], p['effective_from']) not in keys]
        merged.extend(builtin)
    reverix = price_path(home, 'reverix-prices.json')
    marker = migration_marker_path(home, 'reverix-price-migration.json')
    converted = []
    reverix_original = None
    legacy_converted = []
    if reverix.exists():
        from .price_migration import convert_reverix
        reverix_original = reverix.read_bytes()
        legacy_converted = convert_reverix(json.loads(reverix_original.decode('utf-8')))
        # Existing explicit rules retain priority over legacy site prices.
        existing_keys = {(p.get('provider'), p.get('model'), p.get('effective_from')): p for p in merged}
        for rule in legacy_converted:
            key = (rule['provider'], rule['model'], rule['effective_from'])
            prior = existing_keys.get(key)
            comparable = {k: v for k, v in rule.items() if k != 'legacy_snapshot_metadata'}
            previous = {k: v for k, v in prior.items() if k != 'legacy_snapshot_metadata'} if prior else None
            if prior and previous != comparable:
                raise ValueError(f"旧价格迁移冲突：{' / '.join(key)}；请核对并保留两份价格文件")
        if marker.exists() and any((p['provider'], p['model'], p['effective_from']) not in existing_keys for p in legacy_converted):
            raise ValueError('旧价格已迁移但部分规则已移除；保留旧文件，请手动核对')
        converted += [p for p in legacy_converted if (p['provider'], p['model'], p['effective_from']) not in existing_keys]
        merged.extend(p for p in converted if (p['provider'], p['model'], p['effective_from']) not in existing_keys)
    opencode_file = Path.home()/'.config/opencode/opencode.json'
    opencode_marker = migration_marker_path(home, 'opencode-price-migration.json')
    imported = []
    opencode_ready = False
    if opencode_file.is_file() and not opencode_marker.exists():
        from .price_migration import convert_opencode
        try:
            # The old fallback only used OpenCode prices for Reverix providers.
            providers = {k: v for k, v in opencode_providers().items() if k.startswith('reverix')}
            candidates = convert_opencode(providers, datetime.now(settings(home)['tz']).date().isoformat())
            existing_models = {(price_providers(p['provider'])[0], p['model']) for p in merged}
            for p in sorted(candidates, key=lambda r: r['provider'] != price_providers(r['provider'])[0]):
                key = (price_providers(p['provider'])[0], p['model'])
                if key not in existing_models:
                    imported.append(p)
                    existing_models.add(key)
            merged.extend(imported)
            opencode_ready = True
        except (ValueError, OSError, TypeError) as exc:
            from .terminal import notice
            notice(f'OpenCode 价格暂未迁移：{exc}；保留原配置，可稍后重试。', 'warn')
    validate(dict(DEFAULTS, prices=merged))
    if old or converted or imported or builtin:
        from uuid import uuid4
        if path.exists():
            backup = home/'backups'/f'model-prices-before-migration-{uuid4().hex}.json'
            core.atomic_json(backup, existing)
        if old:
            backup = home/'backups'/f'report-settings-before-price-migration-{uuid4().hex}.json'
            core.atomic_json(backup, value)
        core.atomic_json(path, merged)
    elif not path.exists():
        core.atomic_json(path, merged)
    # When a shared file is active, migration must reach the file actually used
    # for pricing before its completion markers are committed.
    active = active_price_path(home)
    if active.resolve() != path.resolve() and (old or converted or imported or builtin or reverix_original is not None):
        from .prices import sync_file
        sync_file(home, active, 'append')
    if old:
        value['prices'] = []
        core.atomic_json(legacy, value)
    if reverix_original is not None:
        from uuid import uuid4
        backup = home/'backups'/f'reverix-prices-before-migration-{uuid4().hex}.json'
        backup.parent.mkdir(parents=True, exist_ok=True)
        with backup.open('xb') as stream:
            stream.write(reverix_original)
        if reverix.read_bytes() != reverix_original:
            raise ValueError('旧价格文件在迁移期间发生变化，保留原文件')
        if not marker.exists():
            core.atomic_json(marker, {'completed': True})
        reverix.unlink()
    if opencode_ready:
        core.atomic_json(opencode_marker, {'completed': True})
    if not builtin_marker.exists():
        core.atomic_json(builtin_marker, {'completed': True})
    return path


def initialize_prices(home):
    """Seed the editable workspace price file once without replacing user rules."""
    return migrate_price_rules(home)


def validate(data):
    """Validate a candidate before writing it, without changing caller data."""
    data = dict(data)
    from .pricing.engine import validate_fx, validate_extras
    validate_fx(data.get('fx_history', {}))
    for key, low, high in [('timezone_offset', -12, 14), ('usd_to_cny', 0.000001, 10000)]:
        if not finite_number(data[key]) or not low <= data[key] <= high:
            raise ValueError(f'报表设置 {key} 无效')
    if not isinstance(data['free_providers'], list) or any(not isinstance(v, str) for v in data['free_providers']):
        raise ValueError('free_providers 必须是字符串数组')
    if not isinstance(data['prices'], list):
        raise ValueError('prices 必须是数组')
    from datetime import date
    for price in data['prices']:
        if not isinstance(price, dict) or any(not isinstance(price.get(k), str) for k in ('provider', 'model', 'effective_from')):
            raise ValueError('价格规则需要 provider、model 和 effective_from')
        date.fromisoformat(price['effective_from'])
        validate_extras(price)
        if price.get('currency', 'CNY') not in ('CNY', 'USD'):
            raise ValueError('价格规则 currency 必须是 CNY 或 USD')
        if price.get('pricing_type') == 'reverix_legacy':
            from .price_migration import validate_legacy_rule
            if price.get('currency', 'CNY') != 'CNY':
                raise ValueError('旧版 Reverix 规则必须使用 CNY')
            try:
                validate_legacy_rule(price)
            except OverflowError as exc:
                raise ValueError('旧版 Reverix 价格数值超出支持范围') from exc
        elif price.get('pricing_type') == 'deepseek_legacy':
            from datetime import date
            if price.get('currency') != 'CNY' or not isinstance(price.get('peak'), dict):
                raise ValueError('DeepSeek 峰谷价格无效')
            try:
                start, end = price.get('window_start'), price.get('window_end')
                holidays = price.get('holidays')
                if (not isinstance(start, str) or not isinstance(end, str)
                        or not isinstance(holidays, list)
                        or any(not isinstance(day, str) for day in holidays)):
                    raise ValueError('日期字段必须是字符串')
                start_day, end_day = date.fromisoformat(start), date.fromisoformat(end)
                for day in holidays:
                    date.fromisoformat(day)
            except (TypeError, ValueError) as exc:
                raise ValueError('DeepSeek 峰谷日期无效') from exc
            if start_day > end_day:
                raise ValueError('DeepSeek 峰谷日期无效')
            for rates in (price, price['peak']):
                for key in ('input', 'cache_read', 'output'):
                    rate = rates.get(key)
                    if not finite_number(rate) or rate < 0:
                        raise ValueError('DeepSeek 峰谷单价无效')
                if 'reasoning' in rates and (not finite_number(rates['reasoning']) or rates['reasoning'] < 0):
                    raise ValueError('DeepSeek 峰谷推理单价无效')
        elif price.get('pricing_type') == 'opencode_context':
            from .price_migration import validate_legacy_rule
            import re
            if price.get('currency') != 'USD':
                raise ValueError('OpenCode 价格规则必须使用 USD')
            try:
                validate_legacy_rule(price)
            except OverflowError as exc:
                raise ValueError('OpenCode 价格数值超出支持范围') from exc
            if any(not re.fullmatch(r'上下文\s*>\s*\d+', t['condition']) for t in price.get('tiers', [])):
                raise ValueError('OpenCode 价格分档条件无效')
        elif 'pricing_type' in price or 'tiers' in price:
            raise ValueError('价格规则类型或分档不受支持')
        for key in ('input', 'output', 'reasoning', 'cache_read', 'cache_write', 'audio_input', 'cache_write_1h'):
            rate = price.get(key)
            if rate is None:
                continue
            if not finite_number(rate) or rate < 0:
                raise ValueError(f'价格规则 {key} 无效')
    data['tz'] = timezone(timedelta(hours=data['timezone_offset']))
    data['label'] = f"UTC{data['timezone_offset']:+g}"
    return data
