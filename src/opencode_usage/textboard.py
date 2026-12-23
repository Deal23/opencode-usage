"""Read-only terminal summary of the dashboard's deduplicated message ledger."""
from datetime import datetime, timedelta, timezone
import re
import unicodedata

from .files import atomic_output
from .markdown import compact


def clean(text):
    return ''.join(' ' if unicodedata.category(c).startswith('C') or c in '\u2028\u2029' else c for c in str(text))


def cell_width(text):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in str(text))


def wrap(text, width):
    """Wrap prose, keeping words together and indenting continuation lines."""
    text = clean(text)
    if cell_width(text) <= width:
        yield text
        return
    indent = '  ' if width >= 8 else ''
    part, size, end = '', 0, 0
    for match in re.finditer(r'[^ ]+', text):
        word = match.group()
        gap = match.start() - end
        end = match.end()
        if size + gap + cell_width(word) > width:
            if part:
                yield part
                part, size = indent, len(indent)
            gap = 0
        part += ' ' * gap
        size += gap
        for char in word:
            cells = cell_width(char)
            if size + cells > width and part:
                yield part
                part, size = indent, len(indent)
            part += char
            size += cells
    yield part


SEP = ' │ '
PERIOD = ('范围', 'Token', '消息', '参考费用')
MODEL = ('模型 / 供应商', 'Token', '占比', '参考费用')
SESSION = ('会话标题', 'Token', '消息', '参考费用')
RECENT_MODEL = (MODEL[0], '累计 Token', '参考费用', '最近活跃')
RECENT_SESSION = (SESSION[0], '累计 Token', '参考费用', '最近活跃')
RANK_HEADERS = (MODEL, SESSION, RECENT_MODEL, RECENT_SESSION,
                ('模型 / 供应商', 'Token', '占比'), ('会话标题', 'Token', '消息', '参考费用', '最近活跃'),
                ('模型 / 供应商', 'Token', '累计 Token', '最近活跃'),
                ('会话标题', 'Token', '累计 Token', '最近活跃'))


def clip(text, width):
    if cell_width(text) <= width:
        return text
    used = 0
    for i, char in enumerate(text):
        used += cell_width(char)
        if used >= width:
            return text[:i] + '…'


def token_amount(n):
    amount = compact(n)
    if amount[-1] in 'KMB':
        amount = f'{amount[:-1]} {amount[-1]}'
    return f'{amount} Token'


def reference_amount(cost, missing, messages, digits=4):
    amount = f'{cost:.{digits}f} 元'
    if missing:
        return '缺价' if missing == messages else '*' + amount
    return amount


def pad_cell(value, width, *, right=False):
    pad = ' ' * max(0, width - cell_width(value))
    return pad + value if right else value + pad


def table(rows, width):
    """Left-align headings and labels; align quantities at their unit's right edge."""
    widths = [max(map(cell_width, col)) for col in zip(*rows)]
    room = width - sum(widths[1:]) - cell_width(SEP) * (len(widths) - 1)
    if rows[0] in RANK_HEADERS:
        widths[0] = min(widths[0], max(cell_width(rows[0][0]), room))
    if widths[0] > room:
        label_width = max(map(cell_width, rows[0][1:]))
        value_width = min(max(widths[1:]), max(0, width - label_width - 4))
        for i, row in enumerate(rows[1:]):
            if i:
                yield ''
            yield from wrap(row[0], width)
            yield '─' * min(width, label_width + value_width + 4)
            for label, value in zip(rows[0][1:], row[1:]):
                if cell_width(value) <= value_width:
                    yield f'  {pad_cell(label, label_width)}  {pad_cell(value, value_width, right=True)}'
                else:
                    yield from wrap(label, width)
                    for part in wrap(value, width):
                        yield pad_cell(part, width, right=True)
        return
    for row_index, row in enumerate(rows):
        fields = [pad_cell(clip(value, widths[i]), widths[i], right=row_index > 0 and i > 0)
                  for i, value in enumerate(row)]
        yield SEP.join(fields)
        if row_index == 0:
            yield '─┼─'.join('─' * size for size in widths)


def display_lines(snapshot, width):
    """Fit saved tables to this terminal; older plain-text snapshots still work."""
    lines = snapshot.splitlines()
    i = 0
    while i < len(lines):
        header = tuple(s.strip() for s in lines[i].split(SEP))
        if header != PERIOD and header not in RANK_HEADERS:
            yield from wrap(lines[i], width)
            i += 1
            continue
        rows = [header]
        i += 1
        if i < len(lines) and re.fullmatch(r'─+(?:┼─+)+', lines[i]):
            i += 1  # Regenerate the rule at the viewer's width.
        while i < len(lines):
            fields = tuple(clean(s.strip()) for s in lines[i].split(SEP))
            if len(fields) != len(header):
                break
            rows.append(fields)
            i += 1
        yield from table(rows, width)


def session_title(title, sid):
    title = clean(title).replace('│', '|').strip()
    return title if title and title != '未命名会话' else f"未命名 · {clean(sid[-8:]).replace('│', '|')}"


def recent_totals(rows, key_for, name_for):
    # Dashboard rows are newest first (created_ms, before rounding for display).
    # Keep the first five distinct entries, but count their entire ledger history.
    latest = {}
    for row in rows:
        key = key_for(row)
        if key not in latest:
            if len(latest) == 5:
                continue
            latest[key] = dict(name=name_for(row), last=row['t'], total=0, cost=0, missing=0, messages=0)
        entry = latest[key]
        entry['total'] += row['tot']
        entry['cost'] += row['cost']
        entry['messages'] += 1
        entry['missing'] += int(bool(row.get('cost_missing')))
    return latest.values()


def recent_model_rows(rows):
    entries = recent_totals(rows, lambda r: (r['prov'], r['model']),
                            lambda r: clean(f"{r['model']} / {r['prov']}").replace('│', '|'))
    return [RECENT_MODEL, *[(f"{rank}. {entry['name']}", token_amount(entry['total']),
                             reference_amount(entry['cost'], entry['missing'], entry['messages'], 2), entry['last'])
                            for rank, entry in enumerate(entries, 1)]]


def recent_session_rows(rows):
    entries = recent_totals(rows, lambda r: r['sid'],
                            lambda r: session_title(r['title'], r['sid']))
    return [RECENT_SESSION, *[(f"{rank}. {entry['name']}", token_amount(entry['total']),
                               reference_amount(entry['cost'], entry['missing'], entry['messages'], 2), entry['last'])
                              for rank, entry in enumerate(entries, 1)]]


def render(payload, now=None, width=10000):
    tz = timezone(timedelta(hours=payload.get('timezone_offset', 8)))
    now = now.astimezone(tz) if now is not None else datetime.now(tz)
    today = now.date()
    rows = payload['rows']
    title = 'OCU  /  用量报告'
    lines = [title, '─' * min(width, cell_width(title)),
             f"快照时间  {now:%Y-%m-%d %H:%M}  {payload.get('timezone', 'UTC+8')}"]
    week = []
    if rows:
        lines += [f"记录区间  {min(r['d'] for r in rows)} 至 {max(r['d'] for r in rows)}", '', '── 用量对比 ──']
        periods = [PERIOD]
        for label, span in (('今日', 1), ('近 7 天', 7), ('近 30 天', 30), ('累计总览', None)):
            subset = rows
            if span:
                start = (today - timedelta(days=span-1)).isoformat()
                subset = [r for r in rows if start <= r['d'] <= today.isoformat()]
            if span == 7:
                week = subset
            total = sum(r['tot'] for r in subset)
            absent = sum(bool(r.get('cost_missing')) for r in subset)
            amount = reference_amount(sum(r['cost'] for r in subset), absent, len(subset))
            periods.append((label, token_amount(total), f'{len(subset):,} 条', amount))
        lines.extend(table(periods, width))
    else:
        lines += ['', '暂无用量记录；在主菜单选 1 刷新，或在数据菜单导入快照。']

    # Use the same seven-day window as the comparison, not lifetime model aggregates.
    totals = {}
    for r in week:
        key = (r['model'], r['prov'])
        entry = totals.setdefault(key, dict(total=0, cost=0, missing=0, messages=0))
        entry['total'] += r['tot']
        entry['cost'] += r['cost']
        entry['messages'] += 1
        entry['missing'] += int(bool(r.get('cost_missing')))
    active = {key: entry for key, entry in totals.items() if entry['total']}
    if active:
        week_total = sum(entry['total'] for entry in active.values())
        models = [MODEL]
        for (model, provider), entry in sorted(active.items(), key=lambda p: (-p[1]['total'], p[0]))[:5]:
            name = clean(f'{model} / {provider}').replace('│', '|')
            models.append((name, token_amount(entry['total']), f"{100*entry['total']/week_total:.1f} %",
                           reference_amount(entry['cost'], entry['missing'], entry['messages'], 2)))
        lines += ['', '── 近 7 天模型 · 按 Token 前 5 ──', *table(models, width)]

    ranked = sorted((s for s in payload['sessions'] if s['total'] > 0),
                    key=lambda s: (-s['total'], s['id']))[:5]
    if ranked:
        sessions = [SESSION]
        for rank, s in enumerate(ranked, 1):
            title = session_title(s['title'], s['id'])
            sessions.append((f'{rank}. {title}', token_amount(s['total']), f"{s['messages']:,} 条",
                             reference_amount(s['cost'], s['missing'], s['messages'])))
        lines += ['', '── 会话排行 · 累计 Token 前 5 ──', *table(sessions, width)]

    if rows:
        lines += ['', '── 最近活跃会话 · 前 5 ──', *table(recent_session_rows(rows), width),
                  '', '── 最近活跃模型 · 前 5 ──', *table(recent_model_rows(rows), width)]

    alerts = list(payload.get('warnings', []))
    missing = sum(bool(r.get('cost_missing')) for r in rows)
    if missing:
        alerts.insert(0, f'累计 {missing:,} 条消息缺价；* 表示仅计已知费用，缺价不等于免费。')
    devices = payload.get('sync', {}).get('devices', {}).values()
    stale = sum(bool(d.get('stale')) for d in devices)
    failed = sum(d.get('collection_ok') is False for d in devices)
    if stale:
        alerts.append(f'{stale} 台设备超过 24 小时未检查或无新快照。')
    if failed:
        alerts.append(f'{failed} 台设备最近一次采集失败，请检查对应设备。')
    if alerts:
        lines += ['', '── 数据状态 ──', *alerts]
    lines += ['', '趋势、会话和设备明细：主菜单 v']
    return '\n'.join(part for line in lines for part in wrap(line, width)) + '\n'


def write(payload, dest):
    with atomic_output(dest) as stream:
        stream.write(render(payload))
