"""驾驶舱：一个静态 HTML 文件，回答「现在这套量化开着什么、账上有什么、数据可不可信」。

规格（docs/升级计划_第8轮规格.md §3）定的几条都在这里：

- 五个区块（开关 / 账户 / 数据健康 / 风险 / 前向跟踪）+ 顶部两块（最近一次每日流程的阶段三态、
  未确认告警）。**本页不计算任何东西**：每个区块的值全部来自既有函数
  （`control.load()`、`paper/ledger`、`data/health.py`、`risk/metrics.snapshot` + `ops/report.risk_lines`、
  `research/forward.daily_tracking`），与对应命令行读的是同一处。
- 每块右上角写「数据截至 <时间>｜来源：<命令名>」，人可以照着那条命令自己复核。
- 任何一块取数失败都不能让整页崩：该块显示失败原因与重试建议，页面顶部给一条告警级提示。
- 空态（还没账户、还没数据、还没运行记录）用文字说明，不画空图。
- 顶部常驻一行：本系统不连接券商，清单供人工执行，真实通道默认关闭且未经实测。

样式复用 `ops/html.py`（含 `STYLE`），不另写一份 CSS；输出是单文件自包含 HTML，
默认 `reports/dashboard.html`（与 `ops/report.py::reports_dir` 同源的路径口径）。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pandas as pd

from quant import paths
from quant.ops import html as h
from quant.ops import report

NOTICE = (
    "本系统不连接券商，调仓清单供人工执行；"
    "真实通道默认关闭且未经实测（mode=live 需回填实测清单第 1、2、3、12 项）。"
)

# 每个区块的「来源命令」——都是仓库里真实存在的命令名（见 ops/cli.py 与各 commands_*.py）
SOURCE = {
    "stages": "quant daily-log",
    "alerts": "quant alerts",
    "switches": "quant control",
    "accounts": "quant account-status",
    "data": "quant data-health",
    "risk": "quant risk",
    "forward": "quant study",
}
# 复核一条命令不够时补上的（数据健康那块还看得到裁决与版本清单）
EXTRA_SOURCE = {"data": ["quant data-adjudications", "quant data-versions"]}
RETRY = {
    "stages": "跑 quant run-daily 生成阶段记录（或 quant daily-log 看已有记录）",
    "alerts": "跑 quant alerts 复核告警",
    "switches": "跑 quant control 复核开关",
    "accounts": "跑 quant account-status <账户> 复核账户",
    "data": "跑 quant data-health 复核数据健康度",
    "risk": "跑 quant risk <账户> 复核风险",
    "forward": "跑 quant study 重跑研究流程后复核前向跟踪",
}
BLOCKS = ("stages", "alerts", "switches", "accounts", "data", "risk", "forward")


def _stamp(value: object) -> str:
    """把各种时间形状统一成 'YYYY-MM-DD HH:MM'（只有日期时补时间戳本身）。"""
    if value is None or value == "":
        return "-"
    if isinstance(value, dt.datetime | pd.Timestamp):
        return f"{value:%Y-%m-%d %H:%M}"
    if isinstance(value, dt.date):
        return f"{value:%Y-%m-%d}"
    text = str(value).replace("T", " ")
    return text[:16]


def _ledger():
    """账户与净值一律走 `paper/ledger`（与 `quant account-status` 同一套函数）。"""
    from quant.paper import ledger

    return ledger


def _control():
    from quant import control

    return control


def _health():
    from quant.data import health

    return health


def _risk_metrics():
    from quant.risk import metrics

    return metrics


def _forward():
    from quant.research import forward

    return forward


def _daily():
    """行情入口与 `quant risk` 相同：`paper/daily.load_market`（本模块只读它，不改它）。"""
    from quant.paper import daily

    return daily


# ============================================================ 取数（每块一个函数）


def gather_stages() -> dict:
    """最近一次每日流程：阶段三态（正常 / 要处理 / 没做）。来源是 runs/daily 的运行记录。"""
    from quant.ops import stages

    path = stages.latest_run()
    if path is None:
        return {"asof": None, "path": None, "payload": None, "empty": True}
    payload = stages.read_run(path)
    return {
        "asof": payload.get("finished_at") or payload.get("started_at"),
        "path": path,
        "payload": payload,
        "empty": False,
    }


def gather_alerts() -> dict:
    """未确认告警（error 排前面）。只读 alerts/alerts.jsonl，不产生、不确认。"""
    from quant.ops import alerts

    unacked = alerts.list_alerts(unacked_only=True)
    stats = alerts.counts(unacked_only=True)
    newest = max((a.last_at for a in unacked), default=None)
    return {
        "asof": newest,
        "alerts": unacked,
        "counts": stats,
        # 历史上响过几条（含已确认）：这块空着时用来分清"没出过事"和"出过事但都处理完了"
        "history": alerts.counts(unacked_only=False)["total"],
        "summary": alerts.summary_text(),
        "path": alerts.alerts_path(),
        "empty": not unacked,
    }


def gather_switches() -> dict:
    """开关：总闸、各环节闸、每账户覆盖、最近 5 次改动。"""
    control = _control()
    ledger = _ledger()

    controls = control.load()
    names = ledger.list_accounts()
    changes = control.read_changes()[-5:]
    asof = changes[-1]["time"] if changes else None
    return {
        "asof": asof,
        "controls": controls,
        "names": names,
        "changes": changes,
        "unknown": controls.unknown_accounts(names),
        "path": control.control_path(),
        "empty": not changes and controls == control.Controls(),
    }


def gather_accounts() -> dict:
    """账户：模式、净值、当日/累计收益、待处理事项、最新清单与日报路径。

    取值方式照 `ops/commands_account.py::account-status`：`list_accounts` + `load_config` +
    `read_journal` + `nav_series`，不另算一套收益。
    """
    from quant.ops import report as report_module

    ledger = _ledger()
    out = []
    for name in ledger.list_accounts():
        config = ledger.load_config(name)
        entries = ledger.read_journal(name)
        folder = report_module.reports_dir(name)
        reports = sorted(folder.glob("*.html")) if folder.exists() else []
        tickets = (
            sorted((ledger.account_dir(name) / "tickets").glob("*.csv"))
            if (ledger.account_dir(name) / "tickets").exists()
            else []
        )
        item = {
            "name": name,
            "mode": config.mode,
            "start": config.start,
            "initial_cash": config.initial_cash,
            "strategy": config.build_strategy().summary(),
            "rules": config.build_overlay().describe(),
            "days": len(entries),
            "date": entries[-1]["date"] if entries else None,
            "equity": None,
            "nav": None,
            "cash": None,
            "day_return": None,
            "total_return": None,
            "positions": {},
            "pending": [],
            "receivables": [],
            "frozen": False,
            "report": reports[-1] if reports else None,
            "ticket": tickets[-1] if tickets else None,
            "ticket_date": tickets[-1].stem if tickets else None,
            "input_days": [],
            "error": "",
        }
        if entries:
            last = entries[-1]
            record, state = last["record"], last["state"]
            previous = entries[-2]["record"]["nav"] if len(entries) > 1 else 1.0
            flags = last.get("controls") or {}
            item |= {
                "equity": record["equity"],
                "nav": record["nav"],
                "cash": state["cash"],
                "day_return": record["nav"] / previous - 1,
                "total_return": record["nav"] - 1,
                "positions": dict(record["positions"]),
                "pending": list(state["pending"]),
                "receivables": list(state.get("receivables", [])),
                "frozen": bool(flags.get("frozen")),
            }
            inputs = ledger.account_dir(name) / "inputs"
            if inputs.exists():
                item["input_days"] = sorted(p.name for p in inputs.iterdir())
        out.append(item)
    dates = [item["date"] for item in out if item["date"]]
    return {
        "asof": max(dates) if dates else None,
        "accounts": out,
        "empty": not out,
    }


def gather_data() -> dict:
    """数据健康：每来源完整度/新鲜度/偏离度 + 待查（未撤销的人工裁决）条数 + 数据版本清单。"""
    from quant.config import load_universe
    from quant.data import adjudicate, versions

    health = _health()
    universe = load_universe()
    symbols = [*universe.symbols, universe.benchmark]
    asof = dt.date.today()
    report_health = health.check_all_sources(symbols, asof)
    pending = [a for a in adjudicate.list_adjudications() if not a.superseded]
    latest = versions.latest_version()
    return {
        "asof": asof,
        "symbols": symbols,
        "health": report_health,
        "thresholds": health.health_config(),
        "pending": pending,
        "adjudications_summary": adjudicate.adjudications_summary(),
        "versions": latest,
        "empty": not report_health,
    }


def gather_risk() -> dict:
    """风险：持仓波动、VaR/ES、集中度、回撤规则状态。

    走 `quant risk` 背后那套：`risk/metrics.snapshot` + `ops/report.risk_lines`，
    行情用 `paper/daily.load_market`（与 `quant risk` 同一个取数入口）。
    """
    from quant.execution import ticket as ticket_module

    daily = _daily()
    ledger = _ledger()
    risk_metrics = _risk_metrics()
    names = ticket_module.load_risk()
    rows = []
    errors: list[str] = []
    for account in ledger.list_accounts():
        try:
            config = ledger.load_config(account)
            entries = ledger.read_journal(account)
            if not entries:
                rows.append({"account": account, "date": None, "lines": [], "error": ""})
                continue
            last = entries[-1]
            day = pd.Timestamp(last["date"])
            market = daily.load_market(account, day)
            snapshot = risk_metrics.snapshot(
                last["record"]["positions"], last["record"]["equity"], last["record"]["nav"],
                last["state"].get("risk_state"), market, config.build_universe(), day,
                config.build_overlay(),
            )  # fmt: skip
            rows.append({
                "account": account,
                "date": last["date"],
                "lines": report.risk_lines(snapshot, daily.names_lookup()),
                "error": "",
            })  # fmt: skip
        except Exception as exc:  # noqa: BLE001 单个账户算不出来只影响这一行
            errors.append(f"{account}: {type(exc).__name__}: {exc}")
            rows.append({"account": account, "date": None, "lines": [], "error": errors[-1]})
    dates = [r["date"] for r in rows if r["date"]]
    return {
        "asof": max(dates) if dates else None,
        "rows": rows,
        "limits": names,
        "errors": errors,
        "empty": not rows,
    }


def gather_forward() -> dict:
    """前向跟踪：登记的预期区间 vs 实测，越界就标红。取 research/forward.daily_tracking。"""
    daily = _daily()
    ledger = _ledger()
    forward = _forward()

    accounts = ledger.list_accounts()
    if not accounts:
        return {"asof": None, "rows": [], "empty": True}
    name = accounts[0]
    nav = forward.account_nav(name)
    day = nav.index[-1] if not nav.empty else None
    status = forward.daily_tracking(
        name, market=daily.load_market(name, day) if day is not None else None
    )
    dates = [status.get("start_day")]
    if day is not None:
        dates.insert(0, f"{day:%Y-%m-%d}")
    return {
        "asof": next((d for d in dates if d), None),
        "rows": [{"account": name, "status": status}],
        "empty": False,
    }


# ============================================================ 渲染


def _meta(block: str, asof: object) -> str:
    source = "、".join([SOURCE[block], *EXTRA_SOURCE.get(block, [])])
    return f'<div class="meta">数据截至 {_stamp(asof)}｜来源：{h.esc(source)}</div>'


def _section(key: str, title: str, asof: object, body: str) -> str:
    return (
        f'<section class="card" id="{key}"><div class="blockhead"><h2>{h.esc(title)}</h2>'
        f"{_meta(key, asof)}</div>{body}</section>"
    )


def _failed_block(key: str, reason: str) -> str:
    """取数失败的一块：显示原因与重试建议，不画空图、不影响其余区块。"""
    return _section(
        key,
        TITLES[key],
        None,
        f'<p class="fail">这一块取数失败：{h.esc(reason)}</p>'
        f'<p class="muted">重试建议：跑 quant {SOURCE[key].split()[1]} 复核'
        f"（{h.esc(RETRY[key])}）。失败只影响这一块，页面其余部分照常渲染。</p>",
    )


def render_stages(data: dict) -> str:
    from quant.ops import stages

    if data["empty"]:
        return _section(
            "stages",
            "最近一次每日流程",
            None,
            '<p class="muted">还没有运行记录：runs/daily 目录里没有 JSON 文件。'
            "跑一次 quant run-daily 才会有阶段记录。</p>",
        )
    payload = data["payload"]
    counts = {"ok": 0, "attention": 0, "not_run": 0}
    for record in payload.get("stages", []):
        counts[record.get("status", "ok")] = counts.get(record.get("status", "ok"), 0) + 1
    head = (
        f"<p>日期 {h.esc(payload.get('date') or '-')}｜命令 {h.esc(payload.get('command') or '-')}"
        f"｜开始 {h.esc(_stamp(payload.get('started_at')))}｜退出码 "
        f"{h.esc('—' if payload.get('exit') is None else payload['exit'])}</p>"
    )
    head += h.kpis(
        [
            ("正常", str(counts["ok"])),
            ("要处理", str(counts["attention"])),
            ("没做", str(counts["not_run"])),
        ]
    )
    rows = []
    for record in stages.order_for_display(payload.get("stages", [])):
        status = record.get("status", "")
        mark = stages.STATUS_TEXT.get(status, status)
        extra = " ".join(f"{k}={v}" for k, v in (record.get("counts") or {}).items())
        rows.append(
            [
                f'<span class="{status}">{h.esc(mark)}</span>',
                h.esc(record.get("name", "")),
                h.esc(record.get("account") or "全局"),
                f"{float(record.get('seconds') or 0.0):.2f}s",
                h.esc("；".join(t for t in (extra, record.get("reason") or "") if t)) or "—",
            ]
        )
    table = (
        h.table(["状态", "阶段", "账户", "用时", "说明"], rows, css="text")
        if rows
        else '<p class="muted">这份运行记录里没有阶段条目。</p>'
    )
    tail = f'<p class="muted">记录文件：<code>{h.esc(data["path"])}</code></p>'
    return _section("stages", "最近一次每日流程", data["asof"], head + table + tail)


def render_alerts(data: dict) -> str:
    stats = data["counts"]
    if data["empty"]:
        # 空块有两件事，得分开说：真的一条没响过，与响过但都确认过了——后者说明这段时间出过事
        note = (
            f"此前响过的 {data['history']} 条都已确认，历史仍然留在文件里，用 quant alerts --all 查看。"
            if data["history"]
            else "这份文件里还没有任何告警记录。"
        )
        body = f'<p class="pass">{h.esc(data["summary"])}</p><p class="muted">{h.esc(note)}</p>'
        return _section("alerts", "未确认告警", data["asof"], body)
    rows = []
    for alert in data["alerts"]:
        cls = "fail" if alert.is_error else "warnlevel"
        rows.append(
            [
                f'<span class="{cls}">{h.esc(alert.level)}</span>',
                h.esc(alert.title),
                h.esc(alert.source),
                h.esc(alert.account or "全局"),
                _stamp(alert.last_at),
                str(alert.count),
                h.esc(alert.key),
            ]
        )
    head = h.kpis(
        [
            ("未确认", str(stats["total"])),
            ("error", str(stats["error"])),
            ("warn", str(stats["warn"])),
            ("info", str(stats["info"])),
        ]
    )
    note = (
        '<p class="muted">上面这些都要人去看、去处理；确认后才会从这块消失'
        "（quant alerts ack &lt;id&gt; --reason ...）。</p>"
    )
    body = (
        head
        + h.table(["级别", "标题", "来源", "账户", "最近", "次数", "key"], rows, css="text")
        + note
        + f'<p class="muted">文件：<code>{h.esc(data["path"])}</code></p>'
    )
    return _section("alerts", "未确认告警", data["asof"], body)


def render_switches(data: dict) -> str:
    control = _control()

    controls = data["controls"]
    rows = [["master.enabled", controls.master]] + [
        [f"stages.{name}", getattr(controls, name)] for name in control.STAGES
    ]
    table_rows = [
        [
            f'<span class="{"pass" if value else "fail"}">{"开" if value else "关"}</span>',
            key,
            h.esc(control.MEANING[key]),
        ]
        for key, value in rows
    ]
    body = h.table(["值", "开关", "含义"], table_rows, css="text")
    body += f'<p class="muted">{h.esc(control.NOT_A_SWITCH)}。</p>'
    if data["names"]:
        acc = []
        for name in data["names"]:
            own = controls.accounts.get(name, {})
            eff = controls.for_account(name)
            acc.append(
                [
                    h.esc(name),
                    "开" if eff.advance else "关",
                    "冻结" if eff.frozen else "开",
                    "开" if (not eff.frozen and eff.signal) else "关",
                    "开" if (not eff.frozen and eff.execution) else "关",
                    h.esc("、".join(f"{k}={'开' if v else '关'}" for k, v in own.items()) or "无"),
                ]
            )
        body += "<h3>对各账户实际生效（总闸 + 环节闸 + 账户覆盖合起来）</h3>" + h.table(
            ["账户", "记账", "量化", "产生新委托", "执行委托", "账户自己的覆盖"],
            acc,
            css="text",
        )
    else:
        body += '<h3>对各账户实际生效</h3><p class="muted">还没有任何账户，谈不上账户级覆盖。</p>'
    for unknown in data["unknown"]:
        body += (
            f'<p class="warn">control.toml 里给账户 {h.esc(unknown)} 写了覆盖，但没有这个账户'
            "（名字拼错了？）</p>"
        )
    if data["changes"]:
        ch = [
            [
                h.esc(item["time"]),
                h.esc(item["key"]),
                f"{('开' if item['old'] else '关')} → {('开' if item['new'] else '关')}",
                h.esc(item["reason"]),
            ]
            for item in data["changes"]
        ]
        body += "<h3>最近 5 次改动</h3>" + h.table(["时间", "开关", "变化", "原因"], ch, css="text")
    else:
        body += (
            '<h3>最近 5 次改动</h3><p class="muted">还没有改动留痕'
            "（logs/control_changes.jsonl 是空的）。用 quant control set &lt;开关&gt; &lt;true|false&gt; "
            "--reason ... 改，改动会记在这里。</p>"
        )
    body += f'<p class="muted">配置文件：<code>{h.esc(data["path"])}</code></p>'
    return _section("switches", "开关", data["asof"], body)


def render_accounts(data: dict) -> str:
    if data["empty"]:
        return _section(
            "accounts",
            "账户",
            None,
            '<p class="muted">还没有任何账户。跑 quant account-create &lt;名字&gt; 建一个'
            "（模拟盘 paper；实盘 live 也只是出人工执行的清单）。</p>",
        )
    parts = []
    for item in data["accounts"]:
        mode = report.MODE.get(item["mode"], item["mode"])
        parts.append(f"<h3>{h.esc(item['name'])}（{h.esc(mode)}）</h3>")
        if not item["days"]:
            parts.append(
                '<p class="muted">这个账户还没有处理过任何交易日：'
                "净值、收益、待处理事项都无从谈起。跑 quant run-daily 推进它。</p>"
            )
            continue
        parts.append(
            h.kpis(
                [
                    ("总资产（元）", h.num(item["equity"])),
                    ("净值", h.num(item["nav"], 4)),
                    ("当日涨跌", h.pct(item["day_return"])),
                    ("累计收益", h.pct(item["total_return"])),
                    ("现金（元）", h.num(item["cash"])),
                    ("已处理交易日", str(item["days"])),
                ]
            )
        )
        info = [
            ["策略", h.esc(item["strategy"])],
            ["风控规则", h.esc("；".join(item["rules"]) or "没有启用")],
            ["起始日 / 初始资金", h.esc(f"{item['start']} / {item['initial_cash']:,.0f} 元")],
            [
                "处理到",
                h.esc(item["date"]) + ("（这一天在冻结状态下记的）" if item["frozen"] else ""),
            ],
            ["最新日报", h.esc(str(item["report"] or "还没有（开关关闭或没生成）"))],
            [
                "最新调仓清单",
                h.esc(
                    f"{item['ticket']}（执行日 {item['ticket_date']}，供人工执行）"
                    if item["ticket"]
                    else "还没有"
                ),
            ],
        ]
        parts.append(h.table(["项目", "内容"], info, css="text"))
        todo = []
        for order in item["pending"]:
            side = report.SIDE.get(order.get("side", ""), order.get("side", ""))
            todo.append(
                [
                    "等待执行的委托",
                    h.esc(
                        f"{side} {order.get('symbol', '')} {order.get('quantity', 0):,}"
                        f"（信号日 {order.get('created', '')}）"
                    ),
                ]
            )
        for recv in item["receivables"]:
            todo.append(
                [
                    "应收分红",
                    h.esc(
                        f"{recv['symbol']} {recv['amount']:,.2f} 元（{recv['ex_date']} 除息，"
                        "账面尚未转入现金）"
                    ),
                ]
            )
        for day in item["input_days"]:
            todo.append(["等待处理的输入", h.esc(f"{day}：成交导入 / 资金进出还没记账")])
        if todo:
            parts.append("<h4>待处理事项</h4>" + h.table(["类型", "内容"], todo, css="text"))
        else:
            parts.append('<p class="muted">待处理事项：没有。</p>')
        if item["positions"]:
            parts.append(
                "<h4>持仓</h4>"
                + h.table(
                    ["证券", "份额"],
                    [[h.esc(s), f"{q:,}"] for s, q in sorted(item["positions"].items())],
                )
            )
        else:
            parts.append('<p class="muted">持仓：空仓（全部现金）。</p>')
    return _section("accounts", "账户", data["asof"], "".join(parts))


def render_data(data: dict) -> str:
    thresholds = data["thresholds"]
    parts = []
    if not data["health"]:
        parts.append('<p class="muted">标的池里没有任何证券，健康度无从检查。</p>')
    else:
        rows = []
        for source, item in data["health"].items():
            rows.append(
                [
                    f'<span class="{"pass" if item.healthy else "fail"}">'
                    f"{'正常' if item.healthy else '异常'}</span>",
                    h.esc(source),
                    h.pct(item.completeness, 1),
                    str(item.staleness_days),
                    h.pct(item.deviation, 4) if item.deviation is not None else "无参考源",
                    _stamp(item.last_updated),
                    h.esc(
                        f"{len(item.problem_symbols)} 只：" + "、".join(item.problem_symbols[:5])
                        if item.problem_symbols
                        else "无"
                    ),
                ]
            )
        parts.append(
            h.table(
                ["结论", "数据源", "完整度", "新鲜度（天）", "偏离度", "最后更新", "问题标的"],
                rows,
                css="text",
            )
        )
        parts.append(
            '<p class="muted">阈值：完整度不低于 '
            f"{thresholds.get('min_completeness', 0.95):.1%}、陈旧不超过 "
            f"{thresholds.get('max_staleness_days', 3)} 天、偏离不超过 "
            f"{thresholds.get('max_deviation', 0.05):.2%}（config/data_health.toml）；"
            f"回看 {thresholds.get('lookback_days', 60)} 天，标的 {len(data['symbols'])} 只。</p>"
        )
    pending = data["pending"]
    if pending:
        rows = [
            [
                h.esc(a.key),
                h.num(a.value, 4),
                h.esc(a.reason),
                h.esc(a.adjudicated_by),
                _stamp(a.adjudicated_at),
            ]
            for a in pending[-10:]
        ]
        parts.append(
            f"<h3>待查数据：{len(pending)} 条未撤销的人工裁决</h3>"
            + h.table(["Key", "裁决值", "理由", "裁决人", "裁决时间"], rows, css="text")
        )
        if len(pending) > 10:
            parts.append(
                '<p class="muted">只列最近 10 条，全部用 quant data-adjudications 看。</p>'
            )
    else:
        parts.append(
            '<h3>待查数据</h3><p class="muted">没有未撤销的人工裁决（'
            + h.esc(data["adjudications_summary"])
            + "）。各来源一直对不上时用 quant data-override 做裁决，裁决本身留痕、可撤销。</p>"
        )
    version = data["versions"]
    if version is None:
        parts.append(
            '<h3>数据版本清单</h3><p class="muted">还没有数据版本记录'
            "（logs/data_versions.jsonl 为空）。跑 quant update-data 或 run-daily 后会写入；"
            "已有记录用 quant data-versions 看。</p>"
        )
    else:
        parts.append(
            "<h3>数据版本清单（最近一次运行）</h3>"
            + h.table(
                ["项目", "内容"],
                [
                    ["运行号", h.esc(version.run_id)],
                    ["运行时间", h.esc(_stamp(version.run_at))],
                    ["证券数", str(len(version.data_versions))],
                    ["日历版本", h.esc(version.calendar_version or "—")],
                    ["使用的裁决", str(len(version.adjudications_used))],
                ],
                css="text",
            )
        )
    return _section("data", "数据健康", data["asof"], "".join(parts))


def render_risk(data: dict) -> str:
    if data["empty"]:
        return _section(
            "risk",
            "风险",
            None,
            '<p class="muted">还没有账户，风险快照无从算起。</p>',
        )
    parts = []
    if data["errors"]:
        parts.append(
            '<p class="warn">以下账户的风险没算出来：' + h.esc("；".join(data["errors"])) + "</p>"
        )
    limits = data["limits"]
    parts.append(
        '<p class="muted">清单闸门（config/risk.toml）：单笔金额上限 '
        f"{limits.max_order_amount:,.0f} 元、单笔比例上限 {limits.max_order_pct:.0%}、"
        f"委托笔数上限 {limits.max_orders}、换手上限 {limits.max_turnover_pct:.0%}、"
        f"回撤暂停线 {limits.max_drawdown_pause:.0%}、现金容差 {limits.cash_tolerance:.2%}。</p>"
    )
    for row in data["rows"]:
        parts.append(f"<h3>{h.esc(row['account'])}</h3>")
        if row["error"]:
            parts.append(f'<p class="muted">这一行失败：{h.esc(row["error"])}</p>')
            continue
        if not row["date"]:
            parts.append('<p class="muted">这个账户还没有处理过任何交易日，风险快照为空。</p>')
            continue
        parts.append(f'<p class="muted">截至 {h.esc(row["date"])} 收盘：</p>')
        parts.append(
            h.table(["项目", "当前"], [[h.esc(k), h.esc(v)] for k, v in row["lines"]], css="text")
        )
    return _section("risk", "风险", data["asof"], "".join(parts))


def render_forward(data: dict) -> str:
    if data["empty"]:
        return _section(
            "forward",
            "前向跟踪",
            None,
            '<p class="muted">还没有账户，前向跟踪没有净值可跟。</p>',
        )
    parts = []
    for row in data["rows"]:
        status = row["status"]
        parts.append(f"<h3>{h.esc(row['account'])}</h3>")
        if not status.get("registered"):
            parts.append(
                '<p class="muted">'
                + h.esc(status.get("headline") or status.get("message") or "未登记")
                + "</p>"
            )
            continue
        breach = bool(status.get("today_breach")) or int(status.get("streak") or 0) > 0
        cls = "fail" if breach else "pass"
        parts.append(
            f'<p class="{cls}">'
            + h.esc(status.get("headline") or status.get("message") or "")
            + "</p>"
        )
        judged = status.get("judged") or {}
        rows = [
            ["起算日", h.esc(status.get("start_day") or "—")],
            ["已跟踪交易日", str(status.get("n", 0))],
            ["今日越界", "是" if breach else "否"],
            ["连续越界天数", str(status.get("streak", 0))],
            [
                "距告警还需",
                "—" if status.get("days_to_alert") is None else str(status["days_to_alert"]),
            ],
            ["首次越界日", h.esc(status.get("first_breach_day") or "—")],
            ["首次告警日", h.esc(status.get("first_alert_day") or "—")],
            ["累计对数收益", h.pct(status.get("cum_log_return"), 4)],
            ["下界（当前）", h.pct(status.get("lower_band"), 4)],
            ["判据", h.esc("、".join(f"{k}={v}" for k, v in judged.items()) or "未登记")],
            ["判据所属账户", h.esc(status.get("tracking_account") or "—")],
            ["是否适用本账户", "是" if status.get("applies", True) else "否"],
            ["登记的处理动作", h.esc(status.get("action") or "—")],
        ]
        if status.get("insufficient"):
            rows.insert(1, ["样本", "不足，不下结论"])
        parts.append(h.table(["项目", "内容"], rows, css="text"))
        replay = status.get("replay")
        if replay:
            color = "fail" if replay.get("alert") else "muted"
            parts.append(
                f'<p class="{color}">重放偏离：' + h.esc(replay.get("message") or "") + "</p>"
            )
        else:
            parts.append(
                '<p class="muted">重放偏离：这次没有比（需要账户有净值与行情；'
                "每日流程里由 run-daily 触发）。</p>"
            )
    parts.append(
        '<p class="muted">这块展示的是 research/forward.py 按 config/research.toml 的 '
        "[forward_tracking] 判据算出的既有结果，本页不重算表现。</p>"
    )
    return _section("forward", "前向跟踪", data["asof"], "".join(parts))


RENDERERS = {
    "stages": render_stages,
    "alerts": render_alerts,
    "switches": render_switches,
    "accounts": render_accounts,
    "data": render_data,
    "risk": render_risk,
    "forward": render_forward,
}
GATHERERS = {
    "stages": gather_stages,
    "alerts": gather_alerts,
    "switches": gather_switches,
    "accounts": gather_accounts,
    "data": gather_data,
    "risk": gather_risk,
    "forward": gather_forward,
}
TITLES = {
    "stages": "最近一次每日流程",
    "alerts": "未确认告警",
    "switches": "开关",
    "accounts": "账户",
    "data": "数据健康",
    "risk": "风险",
    "forward": "前向跟踪",
}

DASH_STYLE = """
.blockhead{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
.blockhead h2{border:0;margin:6px 0 8px;padding:0}
.meta{color:#57606a;font-size:12px;text-align:right;white-space:nowrap}
.notice{background:#ddf4ff;border:1px solid #54aeff;border-radius:8px;padding:10px 14px;font-size:14px}
.notrun{color:#57606a;font-weight:600}.warnlevel{color:#9a6700;font-weight:600}
h4{font-size:14px;margin:16px 0 6px}
"""


def render_dashboard(gathered: dict[str, dict], failures: dict[str, str], now: dt.datetime) -> str:
    parts = [
        "<h1>驾驶舱</h1>",
        f'<p class="muted">生成于 {now:%Y-%m-%d %H:%M}。本页只读取已有记录与已有函数的结果，'
        "不计算策略表现，不构成投资建议。</p>",
        f'<p class="notice"><b>{h.esc(NOTICE)}</b></p>',
    ]
    if failures:
        items = "".join(
            f"<li>{h.esc(TITLES[key])}：{failures[key]}｜重试建议：{h.esc(RETRY[key])}</li>"
            for key in BLOCKS
            if key in failures
        )
        parts.append(
            f'<section class="warn"><b>有 {len(failures)} 块没能取到数据'
            f"（其余区块照常显示）：</b><ul>{items}</ul></section>"
        )
    for key in BLOCKS:
        if key in failures:
            parts.append(_failed_block(key, failures[key]))
            continue
        parts.append(RENDERERS[key](gathered[key]))
    return h.page("驾驶舱", "".join(parts)).replace("</style>", f"{DASH_STYLE}</style>")


def _patchable(key: str):
    """取「当前生效」的取数函数。

    `build_dashboard` 在模块顶部就把 GATHERERS 绑成了字典（默认那份），所以生产路径就是查这个字典；
    测试用 `monkeypatch.setattr(dashboard, "gather_xxx", ...)` 或
    `monkeypatch.setitem(dashboard.GATHERERS, key, ...)` 换掉某一块时，
    这里先看模块级的名字（被 setattr 改过就是它），再看 GATHERERS（被 setitem 改过就是它），
    都没有改动才回到默认字典。不引入第二套取数逻辑。
    """
    module_level = globals()[f"gather_{key}"]
    if module_level is not DEFAULT_GATHERERS[key]:
        return module_level
    return GATHERERS[key]


DEFAULT_GATHERERS = dict(GATHERERS)


def build_dashboard(out: Path | None = None, now: dt.datetime | None = None) -> dict:
    """生成驾驶舱静态页面，返回 {"path": 写出的文件, "data": 各块取到的原始结果, "failures": 失败原因}。

    任何一块失败都不会让整页崩：那一块换成「失败原因 + 重试建议」，其余照常渲染。
    `data` 一起返回，调用方（命令行、测试）可以直接核对页面上的数字与函数取到的是不是同一份。
    """
    moment = now or dt.datetime.now()
    gathered: dict[str, dict] = {}
    failures: dict[str, str] = {}
    for key in BLOCKS:
        try:
            gathered[key] = _patchable(key)()
        except Exception as exc:  # noqa: BLE001 规格 §3：单块取数失败不能让整页崩
            failures[key] = f"{type(exc).__name__}: {str(exc)[:300]}"
    content = render_dashboard(gathered, failures, moment)
    target = Path(out) if out is not None else paths.project_root() / "reports" / "dashboard.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    h.write_atomic(target, content)  # 半份驾驶舱和半份日报一样危险：它看起来是完整的
    return {"path": target, "data": gathered, "failures": failures}
