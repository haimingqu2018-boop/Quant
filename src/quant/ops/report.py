"""账户日报：一个自包含的 HTML 文件，回答「今天发生了什么、明天要做什么、有没有需要处理的问题」。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd

from quant import paths
from quant.backtest import metrics
from quant.config import Universe
from quant.execution.ticket import Ticket
from quant.market import MarketData
from quant.ops import html as h
from quant.paper import ledger

SIDE = {"buy": "买入", "sell": "卖出"}
MODE = {"paper": "模拟盘", "live": "实盘（人工下单）"}


def reports_dir(name: str) -> Path:
    return paths.project_root() / "reports" / name


def _positions_html(entry: dict, market: MarketData, names: dict, day: pd.Timestamp) -> str:
    state, record = entry["state"], entry["record"]
    equity = record["equity"]
    rows = []
    for symbol, position in state["positions"].items():
        price = market.last_close(symbol, day) or 0.0
        value = position["shares"] * price
        pnl = value - position["cost"]
        stale = "（停牌，按最近收盘价）" if symbol in record["stale"] else ""
        rows.append([
            f"{symbol} {names.get(symbol, '')}{stale}", f"{position['shares']:,}", h.num(price, 3),
            h.num(value), h.pct(value / equity if equity else 0, 1),
            (h.num(pnl), pnl), (h.pct(pnl / position["cost"] if position["cost"] else 0), pnl),
        ])  # fmt: skip
    rows.append(
        [
            "现金",
            "",
            "",
            h.num(state["cash"]),
            h.pct(state["cash"] / equity if equity else 0, 1),
            "",
            "",
        ]
    )
    # 已除息、账面还没转入现金的分红。它算在总资产里，但到账前不能用来买入
    for item in state.get("receivables", []):
        rows.append(
            [
                f"应收分红 {item['symbol']}（{item['ex_date']} 除息）",
                "",
                "",
                h.num(item["amount"]),
                h.pct(item["amount"] / equity if equity else 0, 1),
                "",
                "",
            ]
        )
    return h.table(["持仓", "数量", "收盘价", "市值", "占比", "浮动盈亏", "盈亏比例"], rows, (5, 6))


RULE_NAMES = {
    "max_weight": "单只上限",
    "class_cap": "资产类别上限",
    "vol_target": "波动率目标",
    "drawdown": "回撤降仓",
    "drawdown_pending": "回撤档位（待恢复）",
    "drop_dust": "零头留作现金",
}

RISK_HEADS = {
    "signal": "今天的信号经过风控之后",
    "drawdown": "今天的回撤减仓",
    "drawdown_pending": "今天的回撤档位",
}


def step_detail(step: dict) -> str:
    """一条风控记录写成一句人话。旧日志里的字段形状（classes 只有合计、没有 to）也要能读。"""
    rule = step["rule"]
    note = str(step.get("note") or "")
    base = ""
    if rule == "max_weight":
        limit = step.get("limit")
        parts = []
        for symbol, value in (step.get("symbols") or {}).items():
            before = value["from"] if isinstance(value, dict) else value
            parts.append(f"{symbol} {before:.1%} → {limit:.1%}")
        base = "、".join(parts) + f"（单只上限 {limit:.1%}）"
    elif rule == "class_cap":
        limit = step.get("limit")
        parts = [
            f"{name} {value['from']:.1%} → {value['to']:.1%}"
            if isinstance(value, dict)
            else f"{name} {value:.1%} → {limit:.1%}"
            for name, value in (step.get("classes") or {}).items()
        ]
        base = "、".join(parts) + f"（同一资产类别合计上限 {limit:.1%}）"
    elif rule == "vol_target":
        scale = step.get("scale", 1.0)
        base = (
            f"估计年化波动 {step['estimated']:.1%}，目标 {step['target']:.1%}，"
            f"仓位乘 {scale:.4f}（按最近 {step.get('lookback', '?')} 个交易日、"
            f"{step.get('history_days', 0)} 天样本）"
            if "estimated" in step
            else f"仓位乘 {scale:.4f}，历史不足，没有缩放"
        )
    elif rule == "drawdown":
        base = (
            f"回撤 {step.get('drawdown', 0):.2%}：仓位系数 {step['from']:.0%} → "
            f"{step['to']:.0%}，持仓按比例乘 {step.get('scale', 1):.4f}"
            if "to" in step
            else f"回撤 {step.get('drawdown', 0):.2%}：仓位乘 {step.get('scale', 1):.4f}"
        )
    elif rule == "drawdown_pending":
        base = (
            f"回撤 {step.get('drawdown', 0):.2%}：这一档允许 {step.get('tier_scale', 0):.0%}，"
            f"账上是 {step.get('applied_scale', 0):.0%}"
        )
    elif rule == "drop_dust":
        base = f"丢掉 {len(step.get('symbols') or {})} 条零头权重"
    return "；".join(text for text in (base, note) if text)


def risk_lines(snapshot: dict, names: dict | None = None) -> list[tuple[str, str]]:
    """风险快照写成（项目，内容）的列表，日报和命令行共用。算不出来的写「数据不足」。"""
    names = names or {}

    def pct(value: float | None, digits: int = 2) -> str:
        return "数据不足" if value is None else f"{value:.{digits}%}"

    focus = snapshot["concentration"]
    vol_note = snapshot.get("volatility_note") or ""
    vol_days = (snapshot.get("volatility_sample") or {}).get("days") or 0
    var_note = snapshot.get("var_note") or ""
    if snapshot["volatility"] is None:
        vol_text = f"数据不足：{vol_note}" if vol_note else "数据不足"
    else:
        vol_text = f"{snapshot['volatility']:.2%}"
        if vol_note:
            vol_text += f"（{vol_note}）"
        if vol_days:
            vol_text += f"，样本 {vol_days} 天"
    if snapshot["var"] is None:
        var_text = f"数据不足：{var_note}" if var_note else "数据不足"
    else:
        var_text = (
            f"{snapshot['var']:.2%} / {snapshot['es']:.2%}"
            f"（约 {snapshot['var_amount']:,.0f} 元 / {snapshot['es_amount']:,.0f} 元，"
            f"样本 {snapshot['var_sample']['days']} 天）"
        )
    rows = [
        ("组合年化波动（近 60 个交易日）", vol_text),
        ("一日 95% VaR / ES（历史模拟，近 250 个交易日）", var_text),
        (
            "最大单只权重",
            "空仓"
            if focus["max_symbol"] is None
            else f"{focus['max_symbol']} {names.get(focus['max_symbol'], '')} {focus['max_weight']:.1%}",
        ),
        (
            "各资产类别",
            "、".join(f"{k} {v:.1%}" for k, v in focus["by_class"].items()) or "无",
        ),
        ("现金与应收", pct(focus["cash"], 1)),
    ]
    corr = snapshot["correlation"]
    if corr is not None:
        pairs = [
            f"{a[:6]}–{b[:6]} {corr.loc[a, b]:+.2f}"
            for i, a in enumerate(corr.index)
            for b in corr.columns[i + 1 :]
        ]
        rows.append(("持仓两两相关系数（近 60 个交易日）", "、".join(pairs)))
    elif len(snapshot["weights"]) >= 2:
        rows.append(("持仓两两相关系数（近 60 个交易日）", "数据不足"))
    state = snapshot["drawdown"]
    if state is not None:
        text = f"从最高净值 {state['peak']:.4f} 回撤 {state['depth']:.2%}"
        text += (
            f"（最高点已过去 {state['age']} 个交易日）；这一档的仓位系数 {state['tier_scale']:.0%}"
        )
        if state["to_next_tier"] is not None:
            text += f"；再回撤 {state['to_next_tier']:.2%} 到下一档"
        if state.get("gap"):
            text += f"。{state['gap']}"
        rows.append(("回撤规则", text))
    rows.append(("启用的风控规则", "；".join(snapshot["rules"]) or "没有启用"))
    return rows


def risk_html(
    entry: dict, market: MarketData, universe: Universe, overlay, names: dict | None = None
) -> str:
    from quant.risk import metrics as risk_metrics

    record, state = entry["record"], entry["state"]
    snapshot = risk_metrics.snapshot(
        record["positions"], record["equity"], record["nav"], state.get("risk_state"), market,
        universe, pd.Timestamp(entry["date"]), overlay,
    )  # fmt: skip
    out = "<h3>风险</h3>" + h.table(
        ["项目", "当前"], [[k, v] for k, v in risk_lines(snapshot, names)], css="text"
    )
    note = record.get("risk")
    if note and note["steps"]:
        rows = [
            [RULE_NAMES.get(step["rule"], step["rule"]), step_detail(step)]
            for step in note["steps"]
        ]
        raw = "、".join(f"{s} {w:.1%}" for s, w in note["raw"].items()) or "空仓"
        head = RISK_HEADS.get(note["trigger"], "今天的信号经过风控之后")
        out += f'<p class="muted">{head}：改动前的权重是 {h.esc(raw)}。</p>'
        out += h.table(["规则", "做了什么"], rows, css="text")
    return out


def _fills_html(record: dict, names: dict) -> str:
    if not record["fills"]:
        return '<p class="muted">今天没有成交。</p>'
    rows = [
        [f"{f['symbol']} {names.get(f['symbol'], '')}", SIDE[f["side"]], f"{f['quantity']:,}",
         h.num(f["price"], 4), h.num(f["amount"]),
         h.num(f["commission"] + f["stamp_duty"] + f["transfer_fee"]),
         h.num(f["open_price"], 3) if f["open_price"] else "-",
         "模拟" if f["source"] == "sim" else ("实际成交（费用为估算）" if "estimated" in f["source"] else "实际成交")]
        for f in record["fills"]
    ]  # fmt: skip
    return h.table(["成交", "方向", "数量", "成交价", "金额", "费用", "当日开盘价", "来源"], rows)


TRACE_KINDS = {
    "message": "成交推送",
    "status": "委托状态主推",
    "info": "连接与持仓推送",
}
TRACE_NOTES = {
    "message": "柜台推来的每一笔成交；账面里的成交应当与它对得上",
    "status": "委托状态变化；没推到终态的委托要人工确认",
    "info": "连接与持仓；disconnected 条目会变成 error 告警",
}
TRACE_DETAIL_LIMIT = 15


def _trace_summary(payload) -> str:
    """一条推送的载荷压成一句能读的话（太长就截断）。

    `info` 类在落盘时被整形成 `{"type": 种类, "data": 对象}`（见 `channel_trace._row_payload`），
    这里把它摊平，不然日报里看到的是一串字典 repr。
    """
    if isinstance(payload, dict):
        flat = payload
        if set(payload) == {"type", "data"} and isinstance(payload["data"], dict):
            flat = {"type": payload["type"], **payload["data"]}
        text = " ".join(f"{k}={v}" for k, v in flat.items() if v not in (None, "", [], {}))
    else:
        text = str(payload)
    return text[:160]


def _channel_html(name: str, day: pd.Timestamp) -> str:
    """实盘日报的「通道留痕」：柜台说过什么、我们做了什么（第 8 轮 §5.1）。

    两个来源并排放，缺口才当场看得出来：
    - `runs/live/<资金账号>/<日>/channel_messages.jsonl`：盯盘与收盘对账时 drain 到的推送原话；
    - `data/accounts/<账户>/orders/<日>.jsonl`：我们报出去的委托与它现在的状态。
    "柜台推了成交、账面却没记上"、"委托停在非终态而柜台一句话都没说"——这两类事过去只存在于
    内存队列和终端输出里，第二天就查无此事；这一段把它们摆在同一天同一页上。

    只读，不参与任何判断；读不出来就这一段降级成一句话（留痕不该把整份日报拖垮）。
    """
    from quant.live import channel_trace, order

    out = ["<h2>通道留痕</h2>"]
    try:
        root = channel_trace.live_runs_dir()
        paths = sorted(root.glob(f"*/{day:%Y-%m-%d}/{channel_trace.FILE_NAME}"))
        accounts = [p.parent.parent.name for p in paths]
        rows: list[dict] = []
        for path in paths:
            rows.extend(channel_trace.read_lines(path))
    except Exception as exc:  # noqa: BLE001 - 留痕读不出来不能让整份日报出不来
        return "".join(out) + (
            f'<p class="fail">通道留痕读不出来：{h.esc(type(exc).__name__)}: {h.esc(exc)}</p>'
        )
    try:
        orders = list(
            order.read_orders(order.orders_path(ledger.account_dir(name), day.date())).values()
        )
    except Exception as exc:  # noqa: BLE001 - 同上，订单账本读不出来也只说一句话
        return "".join(out) + (
            f'<p class="fail">委托账本读不出来：{h.esc(type(exc).__name__)}: {h.esc(exc)}</p>'
        )

    out.append(
        f'<p class="muted">资金账号：{h.esc("、".join(accounts) or "今天没有留痕目录")}；'
        f"留痕文件 runs/live/&lt;资金账号&gt;/{day:%Y-%m-%d}/{channel_trace.FILE_NAME}。"
        "留痕只记录柜台主动推送过的话，不改变任何执行结果。</p>"
    )
    if not rows and not orders:
        return "".join(out) + (
            '<p class="muted">今天既没有报出委托，也没有取到柜台推送'
            "（闸门关着、或盯盘进程没跑，都会是这个样子）。</p>"
        )

    counts = {kind: sum(1 for r in rows if r.get("kind") == kind) for kind in TRACE_KINDS}
    out.append(
        h.table(
            ["柜台推送", "条数", "这一类是什么"],
            [[TRACE_KINDS[k], str(counts[k]), TRACE_NOTES[k]] for k in TRACE_KINDS],
            css="text",
        )
    )

    pushed: dict[str, int] = {}
    for row in rows:
        payload = row.get("payload")
        if row.get("kind") == "message" and isinstance(payload, dict):
            cid = payload.get("client_order_id")
            if cid:
                pushed[str(cid)] = pushed.get(str(cid), 0) + 1

    if orders:
        out.append(
            h.table(
                ["委托", "证券", "方向", "数量", "已成交", "状态", "成交推送", "柜台编号", "原因"],
                [
                    [
                        o.client_order_id,
                        o.symbol,
                        SIDE.get(o.side, o.side),
                        f"{o.quantity:,}",
                        f"{o.filled_quantity:,}",
                        o.status,
                        str(pushed.get(o.client_order_id, 0)),
                        o.external_order_id or "-",
                        o.reason or "",
                    ]
                    for o in sorted(orders, key=lambda item: item.client_order_id)
                ],
                css="text",
            )
        )
        filled_no_push = [
            o.client_order_id
            for o in orders
            if o.filled_quantity and not pushed.get(o.client_order_id)
        ]
        if filled_no_push:
            out.append(
                f'<p class="warn">有 {len(filled_no_push)} 笔委托账面上有成交、留痕里却没有对应的'
                f"柜台成交推送：{h.esc('、'.join(filled_no_push[:5]))}。"
                "成交是从同步查询而不是推送来的；日报与对账以查询为准，但推送没接住这件事要查盯盘进程。</p>"
            )
        pending = [o.client_order_id for o in orders if not o.is_terminal]
        if pending:
            out.append(
                f'<p class="warn">有 {len(pending)} 笔委托不在终态：'
                f"{h.esc('、'.join(pending[:5]))}。柜台一句话都没说也要收尾——"
                "收盘前用 quant auto-reconcile 处理，别把未决委托留到明天。</p>"
            )
    else:
        out.append('<p class="muted">今天没有报出委托（订单账本里没有这个账户这一天的记录）。</p>')

    if rows:
        recent = sorted(rows, key=lambda r: str(r.get("time") or ""))[-TRACE_DETAIL_LIMIT:]
        out.append(
            f"<h3>柜台原话（最近 {len(recent)} 条）</h3>"
            + h.table(
                ["时间", "类别", "内容"],
                [
                    [
                        str(r.get("time") or ""),
                        TRACE_KINDS.get(str(r.get("kind")), str(r.get("kind"))),
                        _trace_summary(r.get("payload")),
                    ]
                    for r in recent
                ],
                css="text",
            )
        )
    return "".join(out)


def _ticket_html(ticket: Ticket | None, mode: str) -> str:
    if ticket is None or not ticket.lines:
        return '<p class="muted">下一个交易日没有要执行的委托。</p>'
    rows = [
        [f"{line.symbol[:6]} {line.name}", SIDE[line.side], f"{line.quantity:,}",
         h.num(line.reference_price, 3), h.num(line.limit_price, 3), h.num(line.amount), line.note]
        for line in ticket.lines
    ]  # fmt: skip
    out = []
    for reason in ticket.blocked:
        out.append(f'<p class="warn"><b>不出清单：</b>{h.esc(reason)}</p>')
    for warning in ticket.warnings:
        out.append(f'<p class="warn">{h.esc(warning)}</p>')
    title = f"{ticket.trade_date} 开盘执行（信号日 {ticket.signal_date}）"
    if mode == ledger.PAPER:
        title += "。模拟盘按次日开盘价自动撮合，不需要操作"
    elif ticket.blocked:
        title += "。以下内容仅供参考，不要照此下单"
    out.append(f"<p>{h.esc(title)}</p>")
    out.append(
        h.table(
            ["证券", "方向", "数量", "信号日收盘价", "建议限价", "估算金额", "备注"],
            rows,
            css="text",
        )
    )
    return "".join(out)


def _scores_html(config: ledger.AccountConfig, market: MarketData, universe: Universe,
                 day: pd.Timestamp, names: dict, held: list[str],
                 is_signal: bool | None = None) -> str:  # fmt: skip
    """策略今天想持有什么。is_signal 给的是记账时记下的判断；不给时问策略。

    凡是拿到目标权重的证券都要出现在表里，包括不在排名里的兜底品种；
    一只都没有时也要写明「目标是全部现金」，不能整段不出。
    """
    strategy = config.build_strategy()
    view = market.view(day)
    weights = strategy.target_weights(view, held)
    if is_signal is None:
        is_signal = strategy.is_signal_day(day)
    note = (
        ""
        if is_signal
        else (
            '<p class="muted">今天不是信号日，下面的内容只供参考；持仓和委托以最近一个信号日的结果为准。</p>'
        )
    )

    def label(symbol: str) -> str:
        return f"{symbol} {names.get(symbol, '')}"

    def kind(symbol: str) -> str:
        return universe.instruments[symbol].asset_class

    if not hasattr(strategy, "scores"):
        # 没有排名的策略（固定权重等）：列出设定的每一只。当天没有行情的拿不到目标权重，要写明它没有被移出
        rows = []
        for symbol, weight in sorted(getattr(strategy, "weights", weights).items()):
            remark = "持有中" if symbol in held else ""
            if symbol not in weights:
                remark = "今天没有行情，" + ("已持有的不动" if symbol in held else "暂不买入")
            rows.append([label(symbol), kind(symbol), h.pct(weight, 1), remark])
        return (
            f"<h3>目标权重（截至 {day:%Y-%m-%d} 收盘）</h3>"
            + note
            + h.table(["证券", "资产类别", "目标权重", ""], rows, css="text")
        )
    scores = strategy.scores(view)
    mark = "入选" if is_signal else "若今天是信号日则入选"
    fallback = getattr(strategy, "fallback", None)

    def remark(symbol: str) -> str:
        parts = []
        if symbol in weights:
            parts.append(f"{mark}，权重 {weights[symbol]:.1%}")
            if symbol == fallback:
                parts.append(
                    "含空出名额的部分" if symbol in scores.index else "空出的名额给它（兜底）"
                )
        if symbol in held:
            parts.append("持有中")
        return " ".join(parts)

    rows = [
        [str(i), label(symbol), kind(symbol), (h.pct(score), score), remark(symbol)]
        for i, (symbol, score) in enumerate(scores.items(), 1)
    ]
    # 拿到权重但不在排名里的（兜底品种不受动量和趋势过滤限制）
    rows += [
        ["—", label(symbol), kind(symbol), "—", remark(symbol)]
        for symbol in sorted(weights)
        if symbol not in scores.index
    ]
    title = f"<h3>动量排名（{strategy.score_label()}，截至 {day:%Y-%m-%d} 收盘）</h3>"
    if not rows:
        return (
            title
            + note
            + '<p class="muted">今天没有证券满足入选条件（行情不够回看期，或都被过滤掉了），目标是全部持有现金。</p>'
        )
    cash = 1.0 - sum(weights.values())
    tail = f'<p class="muted">目标里留作现金的部分：{cash:.1%}。</p>' if cash > 1e-9 else ""
    return (
        title
        + note
        + h.table(["名次", "证券", "资产类别", "涨幅", ""], rows, (3,), css="text")
        + tail
    )


def build_report(
    name: str,
    market: MarketData,
    *,
    problems: list,
    mismatches: list,
    ticket: Ticket | None,
    names: dict[str, str],
    halted: str = "",
    update_notes: list[str] | None = None,
    notices: list[str] | None = None,
) -> Path:
    config = ledger.load_config(name)
    universe = config.build_universe()
    entries = ledger.read_journal(name)
    parts = [f"<h1>{h.esc(name)}：{MODE[config.mode]}日报</h1>"]
    parts.append(
        f'<p class="muted">生成于 {datetime.now():%Y-%m-%d %H:%M}。'
        f"策略：{h.esc(config.build_strategy().summary())}。本报告不构成投资建议。</p>"
    )
    if halted:
        parts.append(f'<p class="warn"><b>今天的流程没有执行完：</b>{h.esc(halted)}</p>')
    for notice in notices or []:
        if notice:
            parts.append(f'<p class="warn"><b>开关状态：</b>{h.esc(notice)}</p>')
    errors = [p for p in problems if p.level == "error"]
    if errors or mismatches:
        items = "".join(f"<li>{h.esc(p)}</li>" for p in errors)
        items += "".join(f"<li>回放核对不一致：{h.esc(m)}</li>" for m in mismatches)
        parts.append(
            f'<section class="card"><h3 class="fail">需要处理</h3><ul>{items}</ul></section>'
        )

    if entries:
        last = entries[-1]
        record, day = last["record"], pd.Timestamp(last["date"])
        nav = ledger.nav_series(entries, config.start)
        summary = metrics.summarize(nav)
        previous = entries[-2]["record"]["nav"] if len(entries) > 1 else 1.0
        parts.append(f"<h2>{last['date']} 收盘</h2>")
        parts.append(h.kpis([
            ("总资产（元）", h.num(record["equity"])),
            ("当日涨跌", h.pct(record["nav"] / previous - 1)),
            ("累计收益", h.pct(record["nav"] - 1)),
            ("最大回撤", h.pct(summary.get("max_drawdown", 0.0))),
            ("累计投入本金（元）", h.num(last["state"]["contributed"])),
            ("已运行交易日", str(len(entries))),
        ]))  # fmt: skip
        parts.append(_positions_html(last, market, names, day))
        parts.append("<h3>今日成交</h3>" + _fills_html(record, names))
        if record["rejected"]:
            rows = [[f"{r['symbol']} {names.get(r['symbol'], '')}", SIDE.get(r["side"], "—"), f"{r['quantity']:,}", r["reason"]]
                    for r in record["rejected"]]  # fmt: skip
            parts.append(
                "<h3>未成交或有出入的委托</h3>"
                + h.table(["证券", "方向", "数量", "原因"], rows, css="text")
            )
        if record["events"]:
            rows = []
            for e in record["events"]:
                if e["type"] == "dividend":
                    rows.append(
                        [
                            "现金分红（应收）",
                            e["symbol"],
                            f"每份 {e['per_share']} 元，共 {e['amount']:,.2f} 元，"
                            f"记账后第 {e['lag']} 个交易日转入现金",
                        ]
                    )
                elif e["type"] == "dividend_received":
                    kind = "分红到账（提前）" if e.get("early") else "分红到账"
                    tail = "：当天的买入用到了它，说明钱已经到了" if e.get("early") else ""
                    rows.append([kind, "", f"{e['amount']:+,.2f} 元转入现金{tail}"])
                elif e["type"] == "position_adjustment":
                    rows.append(
                        [
                            "持仓修正",
                            e["symbol"],
                            f"{e['before']:,} 份 → {e['after']:,} 份（{e['delta']:+,}）",
                        ]
                    )
                elif e["type"] == "split":
                    rows.append(
                        [
                            "份额折算",
                            e["symbol"],
                            f"比例 {e['ratio']}，{e['before']:,} 份 → {e['after']:,} 份",
                        ]
                    )
                elif e["type"] == "deposit":
                    rows.append(["资金进出", "", f"{e['amount']:+,.2f} 元"])
                else:
                    rows.append(["现金修正", "", f"{e['amount']:+,.2f} 元"])
            parts.append("<h3>今日事件</h3>" + h.table(["类型", "证券", "内容"], rows, css="text"))
        if config.mode == ledger.LIVE:
            # 只有实盘账户有柜台推送可留痕；模拟盘的通道是自己写的，留出来只会误导人去找"柜台"
            parts.append(_channel_html(name, day))
        parts.append("<h2>下一个交易日</h2>" + _ticket_html(ticket, config.mode))
        try:
            # 是不是信号日用记账时记下的判断；这一天没有问过（开关关着、或更早的日志）时现在问
            parts.append(
                _scores_html(config, market, universe, day, names,
                             sorted(last["state"]["positions"]), last.get("signal_day"))
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001 这一段只是说明，算不出来不能让整份日报出不来
            parts.append(
                f'<p class="warn">「策略想持有什么」这一段没有算出来：{h.esc(type(exc).__name__)}: {h.esc(exc)}</p>'
            )
        parts.append(risk_html(last, market, universe, config.build_overlay(), names))

        if len(entries) > 1:
            parts.append("<h2>运行以来</h2>")
            series = {"账户净值": nav}
            bench = market.bars.get(universe.benchmark)
            if bench is not None:
                closes = bench["close"]
                base = closes[closes.index < pd.Timestamp(config.start)]
                window = closes[
                    (closes.index >= pd.Timestamp(config.start)) & (closes.index <= day)
                ]
                if len(base) and len(window):
                    series["沪深300 指数（不含分红）"] = pd.concat(
                        [pd.Series([1.0], index=[nav.index[0]]), window / base.iloc[-1]]
                    )
            parts.append(h.line_chart(series, title="净值"))
            fees = sum(f["commission"] + f["stamp_duty"] + f["transfer_fee"]
                       for e in entries for f in e["record"]["fills"])  # fmt: skip
            trades = sum(len(e["record"]["fills"]) for e in entries)
            parts.append(
                f'<p class="muted">累计成交 {trades} 笔，费用 {fees:,.2f} 元；'
                f"年化波动 {h.pct(summary.get('annual_volatility'))}。</p>"
            )
        check = "回放核对：用当前的数据和代码把全部历史重算了一遍，"
        check += (
            "与日志完全一致。" if not mismatches else f"发现 {len(mismatches)} 处不一致，见上。"
        )
        parts.append(f'<p class="muted">{check}</p>')
    else:
        parts.append('<p class="muted">账户还没有处理过任何交易日。</p>')

    warnings = [p for p in problems if p.level != "error"]
    notes = [*(update_notes or []), *[str(p) for p in warnings]]
    if notes:
        parts.append(
            "<h2>数据提醒</h2><ul>" + "".join(f"<li>{h.esc(n)}</li>" for n in notes) + "</ul>"
        )

    folder = reports_dir(name)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = entries[-1]["date"] if entries else f"{datetime.now():%Y-%m-%d}"
    content = h.page(f"{name} 日报 {stamp}", "".join(parts))
    target = folder / f"{stamp}.html"
    target.write_text(content, encoding="utf-8")
    (folder / "latest.html").write_text(content, encoding="utf-8")
    return target
