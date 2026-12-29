"""Currency and fixed / threshold rates. Unknown rates are never free."""
from datetime import date, datetime

from .. import core


# Only price lookup is shared. Message identity, locks and expenses keep the
# original provider. The first name wins for rules with the same start date.
SHARED_PROVIDERS = ('reverix', 'reverix_sdu')


def price_providers(provider):
    return SHARED_PROVIDERS if provider in SHARED_PROVIDERS else (provider,)


def rule_scope(rule):
    """SQL scope used by both the missing-cost preview and its write."""
    names = price_providers(rule['provider'])
    placeholders = ','.join('?' for _ in names)
    return f'u.provider IN ({placeholders}) AND u.model=?', (*names, rule['model'])


def validate_extras(rule):
    for field, low in [('multiplier', 0), ('fixed_fx', .000001)]:
        if field in rule and (not core.finite_number(rule[field]) or not low <= rule[field] <= 10000):
            raise ValueError(f'{field} 数值无效')
    if 'fixed_fx' in rule and rule.get('currency') != 'USD':
        raise ValueError('仅美元价格可锁定汇率')
    if 'context_rates' in rule:
        if 'pricing_type' in rule or not isinstance(rule['context_rates'], list):
            raise ValueError('上下文阶梯格式无效')
        last = -1
        for tier in rule['context_rates']:
            if (not isinstance(tier, dict) or set(tier) - {'above', *core.COUNTS} or len(tier) < 2
                    or type(tier.get('above')) is not int or not last < tier['above'] <= core.SQLITE_MAX_INT):
                raise ValueError('分档请按上下文阈值递增填写，且每档至少一个单价。')
            for k, v in tier.items():
                if not core.finite_number(v) or v < 0:
                    raise ValueError(f'分档 {k} 单价无效')
            last = tier['above']


def validate_fx(history):
    if not isinstance(history, dict):
        raise ValueError('历史汇率必须是日期到汇率的映射')
    for day, fx in history.items():
        if (not isinstance(day, str) or date.fromisoformat(day).isoformat() != day
                or not core.finite_number(fx) or not .000001 <= fx <= 10000):
            raise ValueError('历史汇率日期或数值无效')


def exchange_rate(row, settings, rule=None):
    if rule and 'fixed_fx' in rule:
        return rule['fixed_fx']
    history = settings.get('fx_history')
    if history:
        day = datetime.fromtimestamp(row['created_ms']/1000, settings['tz']).date().isoformat()
        key = max((d for d in history if d <= day), default=None)
        if key:
            return history[key]
    return settings['usd_to_cny']


def fixed_tariff(row, rule):
    length = row['input'] + row['cache_read'] + row['cache_write']
    tier = next((t for t in reversed(rule.get('context_rates', [])) if length > t['above']), None)
    if tier:
        return f"上下文 > {tier['above']:,}", {**rule, **tier}
    return '固定价', rule


def fixed_amount(row, rule, settings):
    _, rates = fixed_tariff(row, rule)
    if any(row[k] and rates.get(k) is None for k in core.COUNTS):
        return None
    try:
        value = sum(row[k] * (rates.get(k) or 0) for k in core.COUNTS)/1e6
        if rule.get('currency') == 'USD':
            value *= exchange_rate(row, settings, rule)
        value *= rule.get('multiplier', 1)
    except OverflowError:
        return None
    return value if core.finite_number(value) else None
