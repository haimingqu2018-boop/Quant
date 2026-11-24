"""不依赖任何绘图库的静态图表与 HTML 片段。输出是自包含的 HTML，双击即可打开。"""

from __future__ import annotations

import html
import math
import os
from pathlib import Path

import pandas as pd

PALETTE = ["#1f6feb", "#d1242f", "#8250df", "#1a7f37", "#9a6700", "#57606a"]


def write_atomic(target: Path, content: str) -> Path:
    """先写同目录的临时文件、再原子替换过去。

    给人双击打开的 HTML 不能直接 `write_text`：进程正好死在写的中途时，留在磁盘上的是半份
    HTML，而半份 HTML 看起来仍然像一份完整报告——第 9 轮用 `faults.die_mid_write` 注入
    测出来的就是这个后果（日报的 `latest.html` 会被截断）。
    临时文件必须和目标在同一个目录：跨目录的 `os.replace` 不保证原子。
    """
    tmp = target.with_name(f"{target.name}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)  # 崩过一次也不该在 reports 目录里留下一堆 .tmp
    return target


STYLE = """
body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;color:#1f2328;margin:0;
background:#f6f8fa;line-height:1.6}
main{max-width:1040px;margin:0 auto;padding:28px 24px 64px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:36px 0 10px;padding-top:8px;
border-top:1px solid #d0d7de}h3{font-size:15px;margin:22px 0 8px}
p,li{font-size:14px}.muted{color:#57606a;font-size:13px}
section.card{background:#fff;border:1px solid #d0d7de;border-radius:8px;padding:16px 18px;margin:14px 0}
table{border-collapse:collapse;font-size:13px;margin:8px 0;width:100%}
th,td{border-bottom:1px solid #d8dee4;padding:6px 10px;text-align:right;white-space:nowrap}
table.text td,table.text th{white-space:normal;text-align:left;vertical-align:top}
th{background:#f6f8fa;font-weight:600}th:first-child,td:first-child{text-align:left}
td.pos{color:#cf222e}td.neg{color:#1a7f37}
.pass{color:#1a7f37;font-weight:600}.fail{color:#cf222e;font-weight:600}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:10px 0}
.kpi{background:#fff;border:1px solid #d0d7de;border-radius:8px;padding:10px 12px}
.kpi b{display:block;font-size:20px}.kpi span{font-size:12px;color:#57606a}
.warn{background:#fff8c5;border:1px solid #d4a72c;border-radius:8px;padding:10px 14px;font-size:14px}
svg{max-width:100%;height:auto}code{background:#eff1f3;padding:1px 5px;border-radius:4px;font-size:12px}
"""


def esc(value: object) -> str:
    return html.escape(str(value))


def pct(value: float | None, digits: int = 2) -> str:
    return "-" if value is None or value != value else f"{value:.{digits}%}"


def num(value: float | None, digits: int = 2) -> str:
    return "-" if value is None or value != value else f"{value:,.{digits}f}"


def page(title: str, body: str) -> str:
    return (
        f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{esc(title)}</title>'
        f'<meta name="viewport" content="width=device-width,initial-scale=1"><style>{STYLE}</style>'
        f"</head><body><main>{body}</main></body></html>"
    )


def table(
    headers: list[str], rows: list[list], color_columns: tuple[int, ...] = (), css: str = ""
) -> str:
    """rows 里的单元格可以是字符串，或 (显示文本, 数值)；后者在 color_columns 里按正负着色（红涨绿跌）。

    css="text" 用于以文字为主的表格：左对齐、允许换行。
    """
    head = f'<table class="{css}"><thead><tr>' if css else "<table><thead><tr>"
    out = [head, *[f"<th>{esc(h)}</th>" for h in headers], "</tr></thead><tbody>"]
    for row in rows:
        out.append("<tr>")
        for i, cell in enumerate(row):
            text, value = cell if isinstance(cell, tuple) else (cell, None)
            css = ""
            if i in color_columns and value is not None and value == value and value != 0:
                css = ' class="pos"' if value > 0 else ' class="neg"'
            out.append(f"<td{css}>{text if isinstance(cell, tuple) else esc(text)}</td>")
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def kpis(items: list[tuple[str, str]]) -> str:
    cells = "".join(
        f'<div class="kpi"><b>{esc(v)}</b><span>{esc(k)}</span></div>' for k, v in items
    )
    return f'<div class="kpis">{cells}</div>'


def _nice_ticks(low: float, high: float, count: int = 5) -> list[float]:
    if high <= low:
        return [low]
    raw = (high - low) / count
    magnitude = 10 ** math.floor(math.log10(raw))
    step = min((m for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw), default=10) * magnitude
    first = math.ceil(low / step) * step
    ticks = []
    value = first
    while value <= high + 1e-12:
        ticks.append(round(value, 10))
        value += step
    return ticks


def line_chart(
    series: dict[str, pd.Series],
    *,
    width: int = 980,
    height: int = 340,
    percent: bool = False,
    log: bool = False,
    title: str = "",
) -> str:
    """多条时间序列的折线图。log=True 时纵轴取对数，适合跨多年的净值。"""
    series = {k: v.dropna() for k, v in series.items() if len(v.dropna()) > 1}
    if not series:
        return ""
    left, right, top, bottom = 58, 16, 30 if title else 14, 46
    plot_w, plot_h = width - left - right, height - top - bottom
    start = min(s.index[0] for s in series.values())
    end = max(s.index[-1] for s in series.values())
    span = max((end - start).days, 1)

    def fy(value: float) -> float:
        return math.log(value) if log else value

    low = min(fy(float(s.min())) for s in series.values())
    high = max(fy(float(s.max())) for s in series.values())
    pad = (high - low) * 0.05 or 0.01
    low, high = low - pad, high + pad

    def x(day: pd.Timestamp) -> float:
        return left + (day - start).days / span * plot_w

    def y(value: float) -> float:
        return top + (high - fy(value)) / (high - low) * plot_h

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        'xmlns="http://www.w3.org/2000/svg" role="img">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#fff"/>',
    ]
    if title:
        parts.append(
            f'<text x="{left}" y="18" font-size="13" font-weight="600">{esc(title)}</text>'
        )
    if log:
        ticks = [t for t in _log_ticks(math.exp(low), math.exp(high))]
    else:
        ticks = _nice_ticks(low, high)
    for tick in ticks:
        yy = y(tick)
        label = f"{tick:.0%}" if percent else f"{tick:g}"
        parts.append(
            f'<line x1="{left}" y1="{yy:.1f}" x2="{width - right}" y2="{yy:.1f}" stroke="#eaeef2"/>'
            f'<text x="{left - 6}" y="{yy + 4:.1f}" font-size="11" text-anchor="end" '
            f'fill="#57606a">{label}</text>'
        )
    for day, label in _time_ticks(start, end):
        xx = x(day)
        parts.append(
            f'<line x1="{xx:.1f}" y1="{top}" x2="{xx:.1f}" y2="{top + plot_h}" stroke="#f3f4f6"/>'
            f'<text x="{xx:.1f}" y="{top + plot_h + 15}" font-size="11" text-anchor="middle" '
            f'fill="#57606a">{label}</text>'
        )
    for i, (name, data) in enumerate(series.items()):
        step = max(1, len(data) // 1500)  # 点太多时抽稀，文件不至于过大
        sampled = data.iloc[::step]
        if sampled.index[-1] != data.index[-1]:
            sampled = pd.concat([sampled, data.iloc[[-1]]])
        points = " ".join(f"{x(d):.1f},{y(float(v)):.1f}" for d, v in sampled.items())
        color = PALETTE[i % len(PALETTE)]
        parts.append(
            f'<polyline fill="none" stroke="{color}" stroke-width="1.6" points="{points}"/>'
        )
        lx = left + 4 + i * 250
        parts.append(
            f'<rect x="{lx}" y="{height - 16}" width="14" height="3" fill="{color}"/>'
            f'<text x="{lx + 20}" y="{height - 11}" font-size="12">{esc(name)}</text>'
        )
    parts.append(
        f'<rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}" fill="none" stroke="#d0d7de"/>'
        "</svg>"
    )
    return "".join(parts)


def _log_ticks(low: float, high: float) -> list[float]:
    candidates = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10, 15, 20]
    ticks = [c for c in candidates if low <= c <= high]
    return ticks or _nice_ticks(low, high)


def _time_ticks(start: pd.Timestamp, end: pd.Timestamp) -> list[tuple[pd.Timestamp, str]]:
    """横轴刻度随时间跨度变化：几年的按年，一两年的按月，几周的按周。"""
    span = (end - start).days
    if span > 800:
        years = range(start.year + 1, end.year + 1)
        stride = max(1, len(years) // 12)
        return [(pd.Timestamp(year=y, month=1, day=1), str(y)) for y in list(years)[::stride]]
    if span > 100:
        months = pd.date_range(start, end, freq="MS")
        stride = max(1, len(months) // 12)
        return [(m, f"{m:%Y-%m}") for m in months[::stride]]
    days = pd.date_range(start, end, freq="D")
    stride = max(1, len(days) // 8)
    return [(d, f"{d:%m-%d}") for d in days[stride // 2 :: stride]]
