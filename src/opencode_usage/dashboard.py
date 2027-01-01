"""The original ocstats dashboard, fed by the cumulative OCU ledger."""
import csv
import html
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import core
from .core import metadata_schema
from .files import atomic_output
from .pricing.engine import exchange_rate, fixed_amount, price_providers

FX = 6.666
BEIJING = timezone(timedelta(hours=8))


def migrate_legacy(source, ledger, device_id=None, device_name=None):
    """Read-only migration. Usage and metadata land in the independent OCU ledger."""
    count = core.import_legacy(source, ledger)
    with closing(core.readonly(source)) as old:
        tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        rows = old.execute("SELECT session_id,title,directory,project,duration_min,time_created,time_updated,last_seen FROM session_meta").fetchall() if "session_meta" in tables else []
    with closing(core.connect(ledger)) as c, c:
        metadata_schema(c)
        c.executemany("INSERT OR IGNORE INTO session_meta VALUES (?,?,?,?,?,?,?,?)", rows)
        if device_id:
            with closing(core.readonly(source)) as old:
                mids = [r[0] for r in old.execute("SELECT message_id FROM usage")]
            c.executemany("INSERT OR IGNORE INTO message_sources VALUES (?,?,?)", [(mid, device_id, device_name or device_id) for mid in mids])
    return count


def refresh_metadata(source, ledger):
    """Keep local session metadata without exporting private titles or paths."""
    with core.source_connection(source) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        table = "session_v2" if "session_v2" in tables else "session" if "session" in tables else None
        rows = c.execute(f"SELECT id,title,directory,time_created,time_updated FROM {table}").fetchall() if table else []
    with closing(core.connect(ledger)) as c, c:
        metadata_schema(c)
        for sid, title, directory, created, updated in rows:
            core.merge_metadata(c, sid, title, directory, updated, local=True, created=created,
                                seen=int(datetime.now().timestamp()*1000))


def _configured_cost(row, providers):
    for name in price_providers(row['provider']):
        provider = providers.get(name)
        models = provider.get('models') if isinstance(provider, dict) else None
        model = models.get(row['model']) if isinstance(models, dict) else None
        if isinstance(model, dict) and model.get('cost') is not None:
            return model['cost']
    return None


def configured_tariff(row, providers, settings):
    """Return (matched tariff, CNY amount) only for an eligible, complete live price."""
    if not providers or not settings or not any(row[k] for k in core.COUNTS):
        return None
    day = datetime.fromtimestamp(row['created_ms']/1000, settings['tz']).date()
    if day < datetime.now(settings['tz']).date():
        return None
    from .price_migration import convert_opencode
    from .reference_costs import context_amount, select_tariff
    try:
        cost = _configured_cost(row, providers)
        if cost is not None:
            price, = convert_opencode({row['provider']: {'models': {row['model']: {'cost': cost}}}}, '0001-01-01')
            tariff = select_tariff(row, price, 'opencode_context')
            amount = context_amount(row, tariff)
            if amount is not None:
                cny = amount * exchange_rate(row, settings)
                if core.finite_number(cny):
                    return tariff, cny
    except (ValueError, TypeError, AttributeError):
        pass
    return None


def configured_estimate(row, providers, settings):
    selected = configured_tariff(row, providers, settings)
    return selected[1] if selected is not None else None


def select_price_rule(row, settings, price_index=None):
    """Select the latest effective rule, preserving report-settings precedence."""
    if not settings:
        return None
    date = datetime.fromtimestamp(row['created_ms']/1000, settings['tz']).date().isoformat()
    names = price_providers(row['provider'])
    rules = price_index.get((names[0], row['model']), []) if price_index is not None else settings['prices']
    applicable = [price for price in rules
                  if price['provider'] in names and price['model'] == row['model']
                  and price['effective_from'] <= date]
    # max() returns the first rule on ties. report_settings() appends active-file
    # rules after explicit report rules, so this keeps the documented precedence.
    return max(applicable, key=lambda price: (price['effective_from'], price['provider'] == names[0]), default=None)


def local_price(row, settings, price_index=None, snapshot=None):
    """Resolve workspace/built-in sources after an unavailable current-config price."""
    provider = row['provider']
    price = select_price_rule(row, settings, price_index)
    if price is not None and price.get('pricing_type') != 'deepseek_legacy':
        return 'rule', price
    if price is None and price_providers(provider)[0] == 'reverix' and snapshot and row['model'] in snapshot.get('models', {}):
        return 'snapshot', snapshot['models'][row['model']]
    if provider in (settings['free_providers'] if settings else {'relay-ai', 'intern', 'paratera'}):
        return 'free', None
    if price is None and provider == 'deepseek' and not (settings and settings.get('deepseek_prices_migrated')):
        from .price_migration import BUILTIN_DEEPSEEK
        price = BUILTIN_DEEPSEEK.get(row['model'])
    # DeepSeek's historical tariff cannot price a cache write; use the recorded
    # charge if present, not a partial token estimate. This is not a free rate.
    if price is not None and not row['cache_write']:
        return 'rule', price
    return 'recorded', None


def _estimate(row, providers, settings=None, price_index=None):
    """Port the local report's reference pricing, without changing stored cost."""
    fx = exchange_rate(row, settings) if settings else FX
    if row['cost'] and not any(row[k] for k in core.COUNTS):
        # No token breakdown to price: the only evidence is the recorded charge.
        return row['cost'] * fx, False
    configured = configured_estimate(row, providers, settings)
    if configured is not None:
        return configured, False
    source, price = local_price(row, settings, price_index)
    if source == 'free':
        return 0.0, False
    if price is not None:
        kind = price.get('pricing_type')
        if kind in ('deepseek_legacy', 'reverix_legacy', 'opencode_context'):
            from .reference_costs import context_amount, select_tariff
            tariff = select_tariff(row, price, kind)
            if kind == 'deepseek_legacy':
                _, rates = tariff
                keys = ('input', 'cache_read', 'output', 'reasoning')
                if any(row[k] and rates.get(k) is None for k in keys):
                    return 0.0, True
                return sum(row[k] * (rates.get(k) or 0) for k in keys) / 1e6 * price.get('multiplier', 1), False
            amount = context_amount(row, tariff)
            if amount is None:
                return 0.0, True
            return amount * (exchange_rate(row, settings, price) if kind == 'opencode_context' else 1) * price.get('multiplier', 1), False
        amount = fixed_amount(row, price, settings)
        return (amount or 0.0), amount is None
    if row["provider"].startswith("reverix") and row["cost"] == 0 and sum(row[k] for k in core.COUNTS) and settings is None:
        prices = _configured_cost(row, providers)
        prices = [prices] if isinstance(prices, dict) else prices
        if not isinstance(prices, list):
            return 0.0, True
        context = row["input"] + row["cache_read"] + row["cache_write"]
        tiers = [p for p in prices if isinstance(p, dict) and isinstance(p.get("tier"), dict) and p["tier"].get("type") == "context" and isinstance(p["tier"].get("size"), (int, float)) and context > p["tier"]["size"]]
        price = max(tiers, key=lambda p: p["tier"]["size"]) if tiers else next((p for p in prices if isinstance(p, dict) and not p.get("tier")), {})
        cache = price.get("cache") or {}
        counts = [row["input"], row["output"] + row["reasoning"], row["cache_read"], row["cache_write"]]
        rates = [price.get("input"), price.get("output"), cache.get("read"), cache.get("write")]
        if any(n and not isinstance(rate, (int, float)) for n, rate in zip(counts, rates)):
            return 0.0, True
        return sum(n * (rate or 0) for n, rate in zip(counts, rates)) / 1e6 * fx, False
    return row["cost"] * fx, row['cost'] == 0 and any(row[k] for k in core.COUNTS)


def estimate(row, providers, settings=None, price_index=None):
    """Return a finite estimate, marking overflowed amounts as missing."""
    amount, missing = _estimate(row, providers, settings, price_index=price_index)
    if not missing and not core.finite_number(amount):
        return 0.0, True
    return amount, missing


def current_sessions(db, settings=None):
    """Read current local sessions from the live source, never the historical ledger."""
    if db is None or (not isinstance(db, sqlite3.Connection) and not Path(db).is_file()):
        return []
    with core.source_connection(db) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "session_v2" not in tables:
            return []
        rows = c.execute("SELECT id,title,directory,model,parent_id,time_archived,time_suspended,time_updated,cost,tokens_input+tokens_output+tokens_reasoning+tokens_cache_read+tokens_cache_write FROM session_v2 ORDER BY time_updated DESC").fetchall()
    result = []
    for sid, title, directory, model, parent, archived, suspended, updated, cost, total in rows:
        try:
            ref = json.loads(model or "{}")
            name = "/".join(filter(None, [ref.get("providerID"), ref.get("id")]))
        except (ValueError, AttributeError, TypeError):
            name = ""
        status = "已归档" if archived is not None else "已暂停" if suspended is not None else "未归档"
        if parent:
            status += " · 子会话"
        fx = settings['usd_to_cny'] if settings else FX
        try:
            amount = (cost or 0) * fx
        except (TypeError, ValueError, OverflowError):
            amount = None
        if not core.finite_number(amount) or amount < 0:
            amount = None
        result.append({"会话ID": sid, "会话标题": title or "", "目录": directory or "", "模型": name, "总token": total or 0, "已记录花费CNY": amount, "状态": status, "最近更新北京时间": datetime.fromtimestamp(updated / 1000, BEIJING).strftime("%Y-%m-%d %H:%M") if updated else ""})
    return result


def _dashboard_asset(name):
    """Read a packaged dashboard source asset from the installed module."""
    return Path(__file__).with_name(name).read_text(encoding="utf-8")


def dashboard_script():
    """Assemble packaged JS modules in dependency order for standalone offline HTML."""
    import re
    def include(match):
        return re.sub(r'/\* include:(\w+) \*/', include, _dashboard_asset('dashboard_'+match[1]+'.js').rstrip())
    return re.sub(r'/\* include:(\w+) \*/', include, _dashboard_asset('dashboard.js').rstrip('\n'))


def _load_report_data(ledger):
    """Read one consistent ledger snapshot and the pricing inputs used by every row."""
    from .reporting import price_rule_index, report_settings as read_settings, reference_estimate, opencode_providers
    settings = read_settings(Path(ledger).parent)
    price_index = price_rule_index(settings)
    with closing(core.readonly(ledger)) as c:
        c.execute('BEGIN')
        rows = [dict(zip(core.FIELDS, r)) for r in c.execute("SELECT " + ",".join(core.FIELDS) + " FROM usage ORDER BY created_ms DESC")]
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        frozen = {mid: (cost, source) for mid, cost, source in c.execute('SELECT message_id,cost_cny,source FROM reference_costs')
                  if core.finite_number(cost) and cost >= 0} if 'reference_costs' in tables else {}
        locks = {mid: json.loads(spec) for mid,spec in c.execute('SELECT message_id,spec FROM price_locks')} if 'price_locks' in tables else {}
        meta = {r[0]: r[1:] for r in c.execute("SELECT session_id,title,project FROM session_meta")} if "session_meta" in tables else {}
        sources = {}
        if "message_sources" in tables:
            for mid, did, name in c.execute("SELECT message_id,device_id,device_name FROM message_sources"):
                sources.setdefault(mid, []).append((did, name))
    try:
        providers = opencode_providers()
    except (OSError, ValueError):
        providers = {}
    return dict(rows=rows, tables=tables, frozen=frozen, locks=locks, meta=meta,
                sources=sources, settings=settings, price_index=price_index, providers=providers,
                reference_estimate=reference_estimate)


def _report_record(row, data):
    """Build one browser record and its local weekday without changing stored usage."""
    settings, providers = data['settings'], data['providers']
    tables, frozen, locks = data['tables'], data['frozen'], data['locks']
    meta, sources = data['meta'], data['sources']
    local = datetime.fromtimestamp(row["created_ms"] / 1000, settings['tz'])
    date, hour = local.strftime("%Y-%m-%d"), local.hour
    total = sum(row[k] for k in core.COUNTS)
    if row['message_id'] in frozen:
        cost, uncovered = frozen[row['message_id']][0], False
    elif 'reference_costs' in tables and (total or row['cost']):
        cost, uncovered = 0.0, True
    else:
        cost, uncovered = data['reference_estimate'](row, providers, settings, price_index=data['price_index'])
    title, project = meta.get(row["session_id"], ("", ""))
    title, project = title or "", project or ""
    rec = dict(t=local.strftime("%Y-%m-%d %H:%M"), d=date, h=hour, message_id=row["message_id"], sid=row["session_id"], title=title, proj=project, prov=row["provider"], model=row["model"], agent="", reason=row["reasoning"], cr=row["cache_read"], cw=row["cache_write"], tot=total, cost=cost, dur=None)
    rec.update({"in": row["input"], "out": row["output"]})
    rec['original_cost'] = row['cost']
    rec['cost_missing'] = bool(uncovered)
    rec['price_source'] = frozen.get(row["message_id"], (None,'缺价' if uncovered else '即时估算'))[1]
    lock = locks.get(row["message_id"])
    if lock or rec['price_source']=='手动覆盖':
        rec['lock'] = lock['mode'] if lock else 'total'
        if rec['lock'] == 'rate':
            rec['locked_rate'] = lock['rule']
    if row["cache_read"] and not uncovered and rec.get('lock')!='total':
        from .pricing.engine import fixed_tariff
        matched = lock['rule'] if lock else select_price_rule(row, settings, data['price_index'])
        if matched and not matched.get('pricing_type') and rec['price_source']!='OpenCode 配置':
            rates = fixed_tariff(row,matched)[1]
            if rates.get('input') is not None and rates.get('cache_read') is not None:
                fx = exchange_rate(row,settings,matched) if matched.get('currency')=='USD' else 1
                try:
                    saving = (rates['input']-rates['cache_read'])*fx*row['cache_read']/1e6*matched.get('multiplier',1)
                except OverflowError:
                    saving = None
                if core.finite_number(saving):
                    rec['saving'] = saving
    rec['device_ids'] = [did for did, _ in sources.get(row["message_id"], [('unknown', '来源未知')])]
    rec["devices"] = ", ".join(name for _, name in sources.get(row["message_id"], [])) or "来源未知"
    return rec, local.weekday()


def _build_report_data(data):
    """Aggregate records and KPI counters in one pass over the ledger rows."""
    rows, sources = data['rows'], data['sources']
    records, models, sessions, projects, daily, hours, devices = [], {}, {}, {}, {}, defaultdict(int), {}
    missing, priced = 0, False
    totals = dict(total=0, cost=0, cache=0, input=0, output=0, original_cost=0, attributed=0)
    for r in rows:
        rec, weekday = _report_record(r, data)
        records.append(rec)
        total, cost, uncovered = rec['tot'], rec['cost'], rec['cost_missing']
        if uncovered:
            missing += 1
        elif total or cost:
            priced = True
        for key, value in (('total', total), ('cost', cost), ('cache', rec['cr']),
                           ('input', rec['in']), ('output', rec['out']), ('original_cost', r['cost']),
                           ('attributed', int(bool(sources.get(r['message_id']))))):
            totals[key] += value
        if total or cost or uncovered:
            m = models.setdefault((r["provider"], r["model"]), dict(prov=r["provider"], model=r["model"], total=0, input=0, output=0, cache=0, messages=0, cost=0, missing=0, est=None, share=0))
            for field, value in (("total", total), ("input", r["input"]), ("output", r["output"]), ("cache", r["cache_read"]), ("messages", int(total > 0)), ("cost", cost), ("missing", int(uncovered))):
                m[field] += value
            d = daily.setdefault(rec['d'], dict(date=rec['d'], total=0, cost=0, missing=0, **{k: 0 for k in core.COUNTS}))
            d["total"] += total
            d["cost"] += cost
            d["missing"] += int(uncovered)
            for k in core.COUNTS:
                d[k] += r[k]
        s = sessions.setdefault(r["session_id"], dict(id=r["session_id"], title=rec['title'] or "未命名会话", project=rec['proj'] or "未知目录", models=set(), messages=0, total=0, input=0, output=0, cache=0, cost=0, missing=0, last=rec["t"]))
        s["models"].add(r["provider"] + "/" + r["model"])
        s.setdefault("device_names", set()).update(name for _, name in sources.get(r["message_id"], [("unknown", "来源未知")]))
        for field, value in (("total", total), ("input", r["input"]), ("output", r["output"]), ("cache", r["cache_read"]), ("messages", 1), ("cost", cost), ("missing", int(uncovered))):
            s[field] += value
        p = projects.setdefault(rec['proj'] or "未知目录", dict(name=rec['proj'] or "未知目录", total=0, messages=0, sessions=set()))
        p["total"] += total
        p["messages"] += 1
        p["sessions"].add(r["session_id"])
        p.setdefault("device_names", set()).update(name for _, name in sources.get(r["message_id"], [("unknown", "来源未知")]))
        if total:
            hours[(rec['d'], weekday, rec['h'])] += total
        for did, name in sources.get(r["message_id"], [("unknown", "来源未知")]):
            d = devices.setdefault(did, dict(id=did, name=name, messages=0, total=0, cost=0, missing=0))
            d["messages"] += 1
            d["total"] += total
            d["cost"] += cost
            d["missing"] += int(uncovered)
    for s in sessions.values():
        s["models"] = ", ".join(sorted(s["models"]))
        s["devices"] = ", ".join(sorted(s.pop("device_names")))
    for p in projects.values():
        p["sessions"] = len(p["sessions"])
        p["devices"] = ", ".join(sorted(p.pop("device_names")))
    model_total = sum(m["total"] for m in models.values())
    for m in models.values():
        m["share"] = m["total"] / max(1, model_total) * 100
    daily_rows = [daily[d] for d in sorted(daily)]
    return dict(records=records, models=sorted(models.values(), key=lambda m: -m["total"]),
                sessions=sorted((s for s in sessions.values() if s['total'] or s['cost'] or s['missing']), key=lambda s: -s["total"]),
                all_sessions=sessions, projects=list(projects.values()), daily=daily_rows,
                days=[d['date'] for d in daily_rows if d['total']], devices=list(devices.values()),
                activity_hours=[dict(date=d, weekday=w, hour=h, total=n) for (d, w, h), n in hours.items()],
                missing=missing, priced=priced, totals=totals)


def _build_report_payload(ledger, db, device_name, local_sessions, warnings, data, built):
    """Assemble the public payload shared by HTML, Markdown, text and CSV outputs."""
    settings, rows, meta, sources = data['settings'], data['rows'], data['meta'], data['sources']
    payload = dict(rows=built['records'], current_sessions=current_sessions(db, settings) if local_sessions is None else local_sessions,
                   models=built['models'], projects=built['projects'], sessions=built['sessions'],
                   days=built['days'], daily=built['daily'], activity_daily=built['daily'],
                   activity_hours=built['activity_hours'])
    for session in payload["current_sessions"]:
        session["设备"] = device_name
    payload["local_device"] = device_name
    payload['timezone'] = settings['label']
    payload['timezone_offset'] = settings['timezone_offset']
    payload['today'] = datetime.now(settings['tz']).date().isoformat()
    payload['warnings'] = warnings or []
    payload['completeness'] = dict(messages=len(rows), attributed=built['totals']['attributed'],
        sessions=len(built['all_sessions']),
        titled=sum(bool(meta.get(sid, ('', ''))[0]) for sid in built['all_sessions']),
        projects=sum(bool(meta.get(sid, ('', ''))[1]) for sid in built['all_sessions']))
    from .reporting import DEFAULTS
    import hashlib
    price_settings = {key: settings[key] for key in DEFAULTS if key != 'timezone_offset'}
    price_settings['fx_history'] = settings.get('fx_history', {})
    payload['pricing_version'] = hashlib.sha256(json.dumps(price_settings, sort_keys=True).encode()).hexdigest()[:12]
    from .sync import status
    payload['sync'] = status(Path(ledger).parent)
    try:
        payload['local_device_id'] = json.loads((Path(ledger).parent / 'workspace-owner.json').read_text(encoding='utf-8')).get('id')
    except (OSError, ValueError, AttributeError):
        payload['local_device_id'] = None
    if not payload['local_device_id']:
        payload['local_device_id'] = payload['sync'].get('published', {}).get('device')
    payload["projects"].sort(key=lambda p: (-p["total"], p["name"]))
    payload["devices"] = built['devices']
    payload["message_sources"] = {mid: ", ".join(name for _, name in ds) for mid, ds in sources.items()}
    return payload


def _token_display(number):
    if abs(number) < 1_000:
        return f"{number:,}"
    units = ('', 'K', 'M', 'B', 'T', 'P', 'E')
    unit = 0
    while abs(number) >= 1000 and unit < len(units) - 1:
        number /= 1000
        unit += 1
    if abs(number) >= 999.995 and unit < len(units) - 1:
        number /= 1000
        unit += 1
    return f"{number:.2f} {units[unit]}"


def _kpi_values(payload, built):
    totals, missing, priced = built['totals'], built['missing'], built['priced']
    total, cost, cache = totals['total'], totals['cost'], totals['cache']
    cache_percent = (100 * cache + total // 2) // total if total else 0
    reference_cost = "缺价" if missing and not priced else f"¥{cost:,.2f}"
    return [
        ("总 token", _token_display(total), f"{len(payload['days'])} 个活跃日"),
        ("输出 token", _token_display(totals['output']), f"输入 {_token_display(totals['input'])}"),
        ("缓存读", _token_display(cache), f"占总 token {cache_percent}%"),
        ("消息数", f"{len(payload['rows']):,}", f"{sum(1 for session in built['all_sessions'].values() if session['total'] > 0):,} 个会话有用量"),
        ("参考费用 CNY", reference_cost, f"{missing:,} 条缺价未计入" if missing else ""),
        ("原记录费用 USD", f"${totals['original_cost']:,.2f}", ""),
    ]


def _dashboard_values(dest, payload, settings, built):
    """Prepare template values without materializing the large browser JSON string."""
    kpis = _kpi_values(payload, built)
    values = dict(START=min((day['date'] for day in payload['daily']), default="无数据"),
                  END=max((day['date'] for day in payload['daily']), default="无数据"),
                  GENERATED=datetime.now(settings['tz']).strftime("%Y-%m-%d %H:%M"),
                  FX=str(settings['usd_to_cny']), MISSING=str(built['missing']),
                  KPIS="".join(f'<div class="kpi"><div class="k-label">{html.escape(k)}</div><div class="k-value">{html.escape(v)}</div><div class="k-sub">{html.escape(note)}</div></div>' for k, v, note in kpis))
    template = _dashboard_asset("dashboard.html")
    template = template.replace("@@CSS@@", _dashboard_asset("dashboard.css").rstrip("\n"))
    template = template.replace("@@SCRIPT@@", dashboard_script())
    template = template.replace('·　北京时间', '·　' + settings['label'])
    template = template.replace('时间（北京时间）', '时间（' + settings['label'] + '）')
    template = template.replace('最后消息（北京时间）', '最后消息（' + settings['label'] + '）')
    from . import __version__
    values['VERSION'] = __version__
    values['CSVPATH'] = html.escape(str(Path(dest).resolve().parent / 'total.csv'))
    browser_payload = {key: value for key, value in payload.items() if key not in ('message_sources', 'activity_daily', 'pricing_version')}
    return template, values, browser_payload


def _write_json_text(stream, text):
    stream.write(text.replace('<', '\\u003c'))


def _write_compact_json(stream, payload):
    """Write the same compact JSON as json.dumps without buffering whole collections."""
    options = dict(ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    stream.write('{')
    for index, (key, value) in enumerate(payload.items()):
        if index:
            stream.write(',')
        _write_json_text(stream, json.dumps(key, **options))
        stream.write(':')
        if isinstance(value, list) and len(value) > 128:
            stream.write('[')
            for item_index, item in enumerate(value):
                if item_index:
                    stream.write(',')
                _write_json_text(stream, json.dumps(item, **options))
            stream.write(']')
        else:
            _write_json_text(stream, json.dumps(value, **options))
    stream.write('}')


def _write_dashboard_page(stream, template, values, browser_payload):
    """Stream template tokens once; token values are never recursively expanded."""
    import re
    position = 0
    for match in re.finditer(r'@@([A-Z]+)@@', template):
        stream.write(template[position:match.start()])
        key = match.group(1)
        if key == 'DATA':
            _write_compact_json(stream, browser_payload)
        else:
            stream.write(values[key])
        position = match.end()
    stream.write(template[position:])


def render(ledger, dest, db=None, device_name="本机", local_sessions=None, warnings=None, include_csv=False, csv_only=False):
    data = _load_report_data(ledger)
    built = _build_report_data(data)
    payload = _build_report_payload(ledger, db, device_name, local_sessions, warnings, data, built)
    if csv_only:
        write_csv(data['rows'], built['records'], payload['message_sources'], Path(dest).parent)
        return payload
    template, values, browser_payload = _dashboard_values(dest, payload, data['settings'], built)
    dest = Path(dest)
    with atomic_output(dest, newline='\n') as f:
        _write_dashboard_page(f, template, values, browser_payload)
    from .markdown import write
    write(payload, dest.with_suffix(".md"))
    from .textboard import write as write_textboard
    write_textboard(payload, dest.with_suffix('.txt'))
    if include_csv:
        write_csv(data['rows'], built['records'], payload['message_sources'], dest.parent)
    return payload


def write_csv(rows, records, sources, folder):
    """Export raw usage and reference prices on explicit request."""
    dest = Path(folder)/'report.html'
    with atomic_output(dest.with_name('total.csv'), encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow([*core.FIELDS, '设备来源'])
        for r in sorted(rows, key=lambda r: r['message_id']):
            values = [r[k] for k in core.FIELDS] + [sources.get(r['message_id'], '来源未知')]
            writer.writerow(["'" + v if isinstance(v, str) and v.startswith(('=', '+', '-', '@')) else v for v in values])
    with atomic_output(dest.with_name("reference-costs.csv"), encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(["message_id", "原费用USD", "参考费用CNY", "参考费用状态"])
        writer.writerows(("'" + r['message_id'] if r['message_id'].startswith(('=', '+', '-', '@')) else r['message_id'], r["cost"], '' if rec['cost_missing'] else rec["cost"], '缺价' if rec['cost_missing'] else '已知') for r, rec in zip(rows, records))
