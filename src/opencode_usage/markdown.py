"""Terminal-friendly companion to the HTML dashboard (standard library only)."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .files import atomic_output


def cell(value):
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ").replace("<", "&lt;").replace(">", "&gt;")


def table(headers, rows):
    return "\n".join(["| " + " | ".join(map(cell, headers)) + " |", "| " + " | ".join("---" for _ in headers) + " |", *["| " + " | ".join(map(cell, row)) + " |" for row in rows]])


def compact(n):
    for scale, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= scale:
            return f"{n/scale:.2f}{suffix}"
    return f"{n:,}"


def cost_text(amount, missing=0):
    """Keep unknown prices distinct from explicitly free usage."""
    if missing:
        return f"¥{amount:.4f}（仅已知部分）" if amount else "缺价"
    return f"¥{amount:.4f}"


def write(payload, dest):
    rows, models, sessions = payload["rows"], payload["models"], payload["sessions"]
    daily = payload['activity_daily']
    days = [d['date'] for d in daily]  # Includes charge-only dates, not just token-active days.
    generated = datetime.now(timezone(timedelta(hours=payload.get('timezone_offset', 8))))
    summary = dict(total=0, cost=0, missing=0, input=0, output=0, reason=0, cache_read=0, cache_write=0, messages=0)
    end = datetime.strptime(days[-1], "%Y-%m-%d") if days else None
    periods = []
    for label, span in (("全部", None), ("近 30 天", 30), ("近一周", 7)):
        start = max(days[0], (end - timedelta(days=span-1)).strftime("%Y-%m-%d")) if span and end else days[0] if days else ""
        totals = summary if span is None else dict(total=0, cost=0, missing=0)
        periods.append((label, start, days[-1] if days else "—", totals))
    # Aggregate lifetime KPIs and every reporting window in the same ledger pass.
    window_periods = periods[1:]
    for row in rows:
        absent = bool(row.get('cost_missing'))
        summary['total'] += row['tot']
        summary['cost'] += row['cost']
        summary['missing'] += absent
        summary['input'] += row['in']
        summary['output'] += row['out']
        summary['reason'] += row['reason']
        summary['cache_read'] += row['cr']
        summary['cache_write'] += row['cw']
        summary['messages'] += 1
        for _, start, _, totals in window_periods:
            if row['d'] >= start:
                totals['total'] += row['tot']
                totals['cost'] += row['cost']
                totals['missing'] += absent
    period_rows = [(label, start or "—", finish, f"{totals['total']:,}",
                    cost_text(totals['cost'], totals['missing']))
                   for label, start, finish, totals in periods]
    timezone_label = payload.get('timezone', 'UTC+8')
    lines = ["# OpenCode 用量报告", "", *[cell(w) for w in payload.get('warnings', [])],
             f"生成时间：{generated:%Y-%m-%d %H:%M}（{timezone_label}）；数据日期及小时：{timezone_label}。", "",
             f"统计范围：{days[0] if days else '无数据'} 至 {days[-1] if days else '无数据'}。汇总本机与已成功导入的累计历史。", "", "## 总览", "",
             table(["指标", "数值"], [
                 ("总 token", f"{summary['total']:,}"),
                 ("输入", f"{summary['input']:,}"),
                 ("输出", f"{summary['output']:,}"),
                 ("推理", f"{summary['reason']:,}"),
                 ("缓存读", f"{summary['cache_read']:,}"),
                 ("缓存写", f"{summary['cache_write']:,}"),
                 ("消息 / 会话 / 活跃天数", f"{summary['messages']:,} / {len(sessions):,} / {len(payload['days']):,}"),
                 ("参考花费", cost_text(summary['cost'], summary['missing']))]),
             "", "## 设备来源", "",
             table(["设备", "消息数", "Token", "参考花费", "缺价消息"],
                   [(d["name"], d["messages"], f"{d['total']:,}", cost_text(d['cost'], d.get('missing', 0)), d.get('missing', 0))
                    for d in payload.get("devices", [])]),
             "", "## 时间范围", "", table(["范围", "起始", "结束", "总 token", "参考花费"], period_rows)]
    for heading, key, fmt in (("模型 token 分布", "total", compact), ("模型花费分布", "cost", lambda n: f"¥{n:.4f}")):
        sorted_models = sorted(models, key=lambda m: -m[key])
        denominator = sum(m[key] for m in models)
        distribution = [(m["prov"] + " / " + m["model"], m[key], m.get('missing', 0)) for m in sorted_models[:5]]
        if len(sorted_models) > 5:
            distribution.append(("其他模型", sum(m[key] for m in sorted_models[5:]), sum(m.get('missing', 0) for m in sorted_models[5:])))
        lines += ["", f"## {heading}", "", table(["模型", "用量" if key == "total" else "参考花费", "占比", "缺价消息"], [(name, cost_text(n, absent) if key == 'cost' else fmt(n), f"{n/denominator*100:.2f}%" if denominator else "0.00%", absent) for name, n, absent in distribution])]
    maximum = max((d["total"] for d in daily), default=0)
    # Preserve the established blank-line layout without emitting the removed caveats.
    lines += ["", "## 每日 token 与花费", "", "",
              table(["日期", "Token", "参考花费", "相对用量"], [(d["date"], f"{d['total']:,}", cost_text(d['cost'], d.get('missing', 0)), "█" * max(1, round(d["total"] / maximum * 20)) if d["total"] and maximum else "") for d in daily])]
    matrix = defaultdict(int)
    for h in payload["activity_hours"]:
        matrix[(h["weekday"], h["hour"])] += h["total"]
    lines += ["", "## 活跃时段", "", ""]
    for start in (0, 12):
        lines += [table(["星期 / 小时", *[f"{h:02d}" for h in range(start, start+12)]], [(name, *[compact(matrix[(w, h)]) if matrix[(w, h)] else "—" for h in range(start, start+12)]) for w, name in enumerate(("周一", "周二", "周三", "周四", "周五", "周六", "周日"))]), ""]
    lines += ["## 模型排行", "", "",
              table(["供应商 / 模型", "Token", "消息数", "参考花费", "缺价消息"], [(m["prov"] + " / " + m["model"], f"{m['total']:,}", m["messages"], cost_text(m['cost'], m.get('missing', 0)), m.get('missing', 0)) for m in models]),
              "", "## 历史会话排行（前 20）", "",
              table(["会话", "会话 ID", "Token", "参考花费", "缺价消息", "最后消息"], [(s["title"], s["id"], f"{s['total']:,}", cost_text(s['cost'], s.get('missing', 0)), s.get('missing', 0), s["last"]) for s in sessions[:20]]),
              "", f"## 本机现存会话 · {cell(payload.get('local_device', '本机'))}", "", "",
              table(["会话", "模型", "Token", "状态", "最近更新"], [(s["会话标题"], s["模型"], f"{s['总token']:,}", s["状态"], s["最近更新北京时间"]) for s in payload["current_sessions"]]),
              "", "## 项目与会话设备来源", "",
              table(["项目", "设备来源", "Token"], [(p["name"], p.get("devices", "来源未知"), f"{p['total']:,}") for p in payload["projects"]]),
              "", table(["会话 ID", "会话", "设备来源"], [(s["id"], s["title"], s.get("devices", "来源未知")) for s in sessions[:20]]),
              "", "参考费用非账单 · 历史高水位统计 · 设备分项可能重叠。",
              "完整数据：total.csv · 费用对照：reference-costs.csv · 看板：report.html", ""]
    lines = [line.replace('数据日期及小时：北京时间', '数据日期及小时：' + timezone_label) for line in lines]
    if summary['missing']:
        lines += [f'参考费用缺价 {summary["missing"]} 条；费用汇总仅包含已知部分，不应将未知视为免费。', '']
    with atomic_output(dest) as f:
        f.write("\n".join(lines))
