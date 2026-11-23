"""自动交易链路（第 6/7 轮）相关的命令。

系统仍在模拟/受控阶段：默认 mode=sim 走 SimChannel；mode=live 走 QmtChannel，需要
四道同时打开——三重开关（master、account.enabled、stages.execution、auto_trade.enabled）
+ `QMT_CONFIRM` 环境变量匹配 `[auto_trade].confirm_phrase` + `[qmt]` 段填齐。任一未通过
都在通知里写明是哪一层拦住的，不静默。

清单**不**从 CSV 反读——那张表只带 lines，不带 blocked / warnings / signal_date，
回读等于把风控拦过的清单洗白。命令直接调 `daily.make_ticket`，与 run-daily 用同一份代码。
"""

from __future__ import annotations

import time as _time
from datetime import date
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

console = Console()
SIDE = {"buy": "买入", "sell": "卖出"}
STATUS_ZH = {
    "pending": "未报",
    "submitted": "已报",
    "accepted": "已受理",
    "partial": "部分成交",
    "filled": "全部成交",
    "cancelled": "已撤",
    "rejected": "已拒",
}


def _fail(message: str) -> None:
    # 这些消息里带 config 的段名（[auto_trade].enabled、[qmt].path）。rich 会把方括号
    # 当样式标记吃掉，人看到的是"的 .enabled"——正好把最该看的段名丢了，所以动态文本一律 escape。
    console.print(f"[red]{escape(message)}[/red]", highlight=False)
    raise typer.Exit(code=1)


def _parse_day(text: str | None) -> date | None:
    if text is None:
        return None
    from datetime import datetime

    try:
        return datetime.strptime(text.replace("-", ""), "%Y%m%d").date()
    except ValueError:
        raise typer.BadParameter(f"日期写成 2026-11-20 或 20261120：{text!r}") from None


def _triple_gate(name: str) -> tuple[bool, str]:
    """读取三重开关 + mode + QMT 实盘确认，返回 (是否全开, 未开的原因)。

    mode=live 现在不再直接拒——第 7 轮 QmtChannel 已接入。但 gate 层额外检查两件事，
    任一不过都不让 submit / auto-run 通过：

    1. `QMT_CONFIRM` 环境变量必须等于 `config/execution.toml` 里的 confirm_phrase；
    2. `[qmt]` 段的 path / account / session_id 必须齐（ExecutorConfig 装载阶段就会拦，
       但 gate 提前拦住能给出更清楚的中文提示）。
    """
    import os

    from quant import control
    from quant.live import executor as ex

    try:
        controls = control.load()
    except control.ControlError as exc:
        return False, f"控制面配置有错：{exc}"
    if not controls.master:
        return False, "量化总开关关闭（config/control.toml 的 master.enabled）"
    switches = controls.for_account(name)
    if switches.frozen:
        return False, f"账户 {name} 的开关关闭（config/control.toml 的 account.{name}.enabled）"
    if not switches.execution:
        return (
            False,
            f"执行环节关闭（config/control.toml 的 stages.execution 或 account.{name}.execution）",
        )
    try:
        cfg = ex.load_execution_config()
    except ex.ExecutionConfigError as exc:
        return False, f"config/execution.toml 配置有误：{exc}"
    if not cfg.enabled:
        return False, "自动执行未开启（config/execution.toml 的 [auto_trade].enabled）"
    if cfg.mode == "live":
        env_confirm = os.environ.get("QMT_CONFIRM", "")
        if env_confirm != cfg.confirm_phrase:
            return False, (
                "mode=live 需要环境变量 QMT_CONFIRM 与 [auto_trade].confirm_phrase 一致："
                f"当前 QMT_CONFIRM={env_confirm!r}，confirm_phrase={cfg.confirm_phrase!r}"
                "（防止误改到 live 就自动跑起来；确认要下真实单再 export QMT_CONFIRM=...）"
            )
        missing = cfg.qmt.missing()
        if missing:
            return False, "mode=live 但 [qmt] 段缺 " + "、".join(missing)
    return True, ""


def _gate_alert(name: str, action: str, detail: str) -> None:
    """命令行这一层就被闸门/门控拦下 → 一条告警（规格 §2 产生点 7）。

    为什么这一层也要报：这条命令以后是计划任务敲的，终端上那行红字没人看。
    复用 `ChannelTrace.gate_blocked`——执行器里被拦的那条走同一个函数，级别、措辞、
    key 口径（`gate_blocked/<账户>/<动作>`）两处一致，不用人学两套。
    装配失败时资金账号还没问出来，所以账户用 quant 侧的账户名（正是 key 的口径）。

    三重开关（master / account.enabled / stages.execution / auto_trade.enabled）关着
    **不在这里报**：那是"设计上就不跑"，控制面与驾驶舱已经把它当成开关状态显示出来了，
    每敲一次命令攒一条 error 只会把真要命的告警淹掉。
    告警写不出去不改变退出码：`_fail` 已经把该说的话打在终端上了。
    """
    from quant.live.channel_trace import ChannelTrace

    if not name:
        return
    ChannelTrace("", alert_account=name).gate_blocked(action, detail)


def _build_executor(cfg, name: str = "", action: str = "submit"):
    """装配执行器，把通道层的配置/确认/连接问题翻译成中文退出，而不是一屏 traceback。

    `--force` 能跳过三重开关，但跳不过 QmtChannel 自己的确认门：mode=live 时
    环境变量不匹配、`[qmt]` 段无效、xtquant 没装、connect/subscribe 失败，
    都在这里给出可执行的下一步。

    `name`/`action` 只为了一条告警（见 `_gate_alert`）：确认门与 `[qmt]` 段是四重门控里
    最容易"人以为已经打开了"的两层，拦下来必须当天浮到眼前。xtquant 没装、连不上柜台
    不是门控拒绝（是通道本身故障，R7 另有出口），所以不在这里报。
    """
    from quant.live import executor as ex
    from quant.live import qmt as qmt_module

    try:
        return ex.Executor(cfg)
    except (
        qmt_module.QmtConfigError,
        qmt_module.QmtConfirmMismatch,
        qmt_module.QmtImportError,
        qmt_module.QmtConnectError,
        qmt_module.QmtSubscribeError,
    ) as exc:
        if isinstance(exc, (qmt_module.QmtConfigError, qmt_module.QmtConfirmMismatch)):
            _gate_alert(name, action, f"{type(exc).__name__}: {exc}")
        _fail(f"执行通道装配失败（{type(exc).__name__}）：{exc}")


def _window_precheck(
    cfg, *, action: str = "submit", label: str = "报单", name: str = ""
) -> None:  # fmt: skip
    """mode=live 时在报单之前先看一眼时段闸门。

    不提前查也能被 `QmtChannel.submit` 拦住，但那时今天的第一笔已经落了 pending；
    提前拦住只是让命令行更干净，两层判断用的是同一个函数，不会出现口径不一致。

    `action="cancel"` 给"会向柜台发指令但不报单"的动作用（撤单窗口比报单宽），
    闸门本身是 fail-closed 的：时钟不是北京时间、日历不知道今天是不是交易日，一律拒绝。
    """
    if cfg.mode != "live":
        return
    from quant.live.window import (
        TradingWindowBlocked,
        check_trading_window,
        utc_now,
    )

    try:
        check_trading_window(utc_now(), action=action)
    except TradingWindowBlocked as exc:
        _gate_alert(name, action, f"TradingWindowBlocked: {exc}")
        _fail(f"时段闸门拦住了这次{label}：{exc}")


def _reconcile_day(name: str, day: str | None) -> date:
    """对账要用哪个交易日：显式 --date 优先，其次当日订单文件在不在，都不在就用最近一天。

    重连多半发生在盘中或收盘后，而订单文件的日期才是"有没有未决委托要问清楚"的依据；
    猜一个日期去对账等于没对账，所以这里只按落盘的记录挑，挑不出来就用今天（对账自然为空）。
    """
    from quant.live import order as om

    explicit = _parse_day(day)
    if explicit is not None:
        return explicit
    today = date.today()
    account_dir = _account_dir(name)
    if om.orders_path(account_dir, today).exists():
        return today
    days = sorted(p.stem for p in (account_dir / "orders").glob("*.jsonl"))
    if days:
        return _parse_day(days[-1]) or today
    return today


def _fresh_ticket(name: str):
    """重新生成当前挂起的委托对应的清单，与 run-daily 完全同一份代码。

    返回 (ticket, market, entries, config) 供后续 nav/targets 提取。
    """
    import pandas as pd

    from quant.execution.ticket import load_risk
    from quant.paper import daily, ledger

    try:
        config = ledger.load_config(name)
        entries = ledger.read_journal(name)
    except ledger.LedgerError as exc:
        _fail(str(exc))
    if not entries:
        _fail("账户还没有处理过任何交易日，没有可以报单的委托")
    last_day = pd.Timestamp(entries[-1]["date"])
    market = daily.load_market(name, last_day)
    ticket = daily.make_ticket(name, market, load_risk())
    if ticket is None:
        _fail("当前没有挂起的委托")
    if not ticket.actionable:
        _fail(f"{ticket.trade_date} 的清单不可执行：" + "；".join(ticket.blocked or ["没有委托行"]))
    return ticket, entries, config


def _nav_and_targets(entries, config) -> tuple[float, dict[str, float]]:
    """nav 缺省与 initial_cash 对齐；submit-order 与 auto-run 用同一份，保证 fingerprint 相同。"""
    if not entries:
        return float(config.initial_cash), {}
    record = entries[-1]["record"]
    nav = float(record.get("nav") or record.get("equity") or config.initial_cash)
    targets = {k: float(v) for k, v in (record.get("weights") or {}).items()}
    return nav, targets


def register(app: typer.Typer) -> None:
    @app.command("submit-order")
    def submit_order(
        name: str = typer.Argument(..., help="账户名"),
        force: bool = typer.Option(
            False,
            "--force",
            help="即便三重开关未全开也强行提交；只用于本地演练，生产环境禁止。"
            "带 --force 会在终端上打出醒目警告",
        ),
    ) -> None:
        """把当前挂起的委托对应的调仓清单，通过执行通道报出去。

        清单走 `daily.make_ticket`，被风控 blocked 时直接停下——不会读 CSV 洗白。
        mode=sim 走模拟通道；mode=live 走 QMT 真实通道，四道门（三重开关 + enabled +
        `[qmt]` 段齐 + `QMT_CONFIRM`）全开才走到柜台，另外还有一道时段闸门（`quant.live.window`）
        只在交易时段放行报单。
        """
        from quant.live import executor as ex
        from quant.paper import ledger

        ticket, entries, config = _fresh_ticket(name)
        open_, reason = _triple_gate(name)
        if not open_:
            if not force:
                _fail(f"三重开关未全部打开：{reason}")
            console.print(
                f"[bold red]!! --force 跳过了三重开关：{escape(reason)} !![/bold red]",
                highlight=False,
            )

        cfg = ex.load_execution_config()
        executor = _build_executor(cfg, name)
        nav, targets = _nav_and_targets(entries, config)
        result = executor.submit_ticket(  # fmt: skip
            ticket, ledger.account_dir(name), nav=nav, targets=targets,
            gate_open=open_ or force, gate_reason=reason,
        )  # fmt: skip
        _print_result(name, result)

    @app.command("order-status")
    def order_status(
        name: str = typer.Argument(..., help="账户名"),
        day: str = typer.Option(None, "--date", help="交易日，默认今天"),
    ) -> None:
        """列出某天已经落盘的订单状态。"""
        from quant.live import order as om

        trade_day = _parse_day(day) or date.today()
        path = om.orders_path(_account_dir(name), trade_day)
        try:
            orders = om.read_orders(path)
        except FileNotFoundError:
            console.print(f"{trade_day} 还没有订单。")
            return
        except om.CorruptedOrderLog as exc:
            _fail(str(exc))
        if not orders:
            console.print(f"{trade_day} 还没有订单。")
            return
        table = Table(title=f"{name} {trade_day} 的订单")
        for column in (
            "委托号",
            "证券",
            "方向",
            "状态",
            "数量",
            "成交数量",
            "成交均价",
            "更新时间",
            "备注",
        ):
            table.add_column(column)  # fmt: skip
        for o in orders.values():
            table.add_row(
                o.client_order_id,
                o.symbol,
                SIDE[o.side],
                STATUS_ZH.get(o.status, o.status),
                f"{o.quantity:,}",
                f"{o.filled_quantity:,}",
                f"{o.avg_fill_price:.4f}" if o.avg_fill_price else "-",
                o.updated_at or "-",
                escape(o.reason or ""),
            )  # fmt: skip
        console.print(table)

    @app.command("auto-run")
    def auto_run(
        name: str = typer.Argument(..., help="账户名"),
        dry_run: bool = typer.Option(False, "--dry-run", help="只做前置检查，不真的报单"),
        force: bool = typer.Option(
            False, "--force", help="即便三重开关未全开也强行报单（仅用于演练）"
        ),
    ) -> None:
        """把当日清单自动化走完：三重开关检查 → 提交 → 轮询到全部终态 → 收盘对账。

        第 6 轮只在模拟通道上跑；真实通道接入后走同一份代码。轮询真的按 poll_interval_sec
        等（这是给真实柜台用的），SimChannel 是同步撮合，第一次 poll 就能收敛。
        """
        from quant.live import executor as ex
        from quant.paper import ledger

        ticket, entries, config = _fresh_ticket(name)
        open_, reason = _triple_gate(name)
        if not open_ and not force:
            _fail(f"三重开关未全部打开：{reason}")
        if not open_ and force:
            console.print(
                f"[bold red]!! --force 跳过了三重开关：{escape(reason)} !![/bold red]",
                highlight=False,
            )

        cfg = ex.load_execution_config()
        if dry_run:
            console.print(
                f"[green]dry-run：将提交 {len(ticket.lines)} 笔（gate_open={open_ or force}）[/green]"
                f"  {ticket.trade_date} {name}",
                highlight=False,
            )
            return
        _window_precheck(cfg, label="报单", name=name)

        executor = _build_executor(cfg, name)
        nav, targets = _nav_and_targets(entries, config)
        result = executor.submit_ticket(  # fmt: skip
            ticket, ledger.account_dir(name), nav=nav, targets=targets,
            gate_open=open_ or force, gate_reason=reason,
        )  # fmt: skip
        _print_result(name, result)
        trade_day = date.fromisoformat(ticket.trade_date)
        # 轮询到全部终态，最多等 poll_interval × 720 秒（≈60 分钟）
        max_polls = 720
        polls = 0
        while polls < max_polls:
            orders = executor.poll(ledger.account_dir(name), trade_day)
            if not orders or all(o.is_terminal for o in orders):
                break
            _time.sleep(cfg.poll_interval_sec)
            polls += 1
        final = executor.reconcile(ledger.account_dir(name), trade_day)
        _print_result(f"{name} 收盘对账", final)

    @app.command("auto-reconcile")
    def auto_reconcile(
        name: str = typer.Argument(..., help="账户名"),
        day: str = typer.Option(None, "--date", help="交易日，默认今天"),
        force: bool = typer.Option(
            False, "--force", help="即便三重开关未全开也照样对账（仅用于演练）"
        ),
    ) -> None:
        """手动跑一次收盘对账（重启用它把当日未决订单按 policy 处理）。

        这道命令在 `unresolved_policy = "cancel"` 时会**向通道发撤单指令**，
        所以它和 submit-order/auto-run 一样要过三重开关：mode=live 时 `QMT_CONFIRM`
        没匹配上、`[qmt]` 没填齐都必须停在这里，不能让人以为"只是对个账"就动到柜台。
        """
        from quant.live import executor as ex

        trade_day = _parse_day(day) or date.today()
        open_, reason = _triple_gate(name)
        if not open_:
            if not force:
                _fail(f"三重开关未全部打开：{reason}")
            console.print(
                f"[bold red]!! --force 跳过了三重开关：{escape(reason)} ——"
                "对账可能仍会向通道发撤单指令 !![/bold red]",
                highlight=False,
            )
        cfg = ex.load_execution_config()
        executor = _build_executor(cfg, name, action="cancel")
        result = executor.reconcile(_account_dir(name), trade_day)
        _print_result(f"{name} {trade_day} 对账", result)

    @app.command("channel-reconnect")
    def channel_reconnect(
        name: str = typer.Argument(..., help="账户名"),
        day: str = typer.Option(None, "--date", help="重连后对账哪一天，默认最近有订单的一天"),
        policy: str = typer.Option(
            "",
            "--policy",
            help="未决委托的处理：block=只问不动（默认）/ cancel=收盘撤单。"
            "本命令不报新单，但 cancel 会向柜台发撤单指令",
        ),
    ) -> None:
        """显式重连真实通道：只重连、不下单、不新增委托，重连成功后做一次全量对账。

        官方没有自动重连（U1 §1.1），所以适配器不自作主张重试；断线之后由人敲这一条。
        四道闸门一道都不跳过：三重开关（master、account.enabled、stages.execution）+
        `[auto_trade].enabled` + mode=live 时的 `QMT_CONFIRM` 与 `[qmt]` 段 + 时段闸门。
        闸门不过就退出码 1 并说清是哪一层拦的——"不知道就当可以"这种事先排除。

        重连本身是新建一个 QmtChannel（register_callback → start → connect → subscribe 七步），
        同 session 两次 connect 的 3 秒间隔由 `runs/live/qmt_session_<id>.connect` 时间戳守住。
        成功之后按 `--policy`（缺省用配置里的 unresolved_policy）把当日未决委托问清楚，
        取到的推送写进 runs/live/<资金账号>/<日>/channel_messages.jsonl。
        """
        from quant.live import executor as ex

        if policy not in ("", "block", "cancel"):
            _fail(f"--policy 只能是 block 或 cancel：{policy}")

        open_, reason = _triple_gate(name)
        if not open_:
            # 这里没有 --force：重连会把连接打到柜台，而这条命令存在的意义就是
            # "人在闸门都在的前提下主动恢复通道"。跳过任何一层都要改配置，改配置本身就是一次留痕。
            _fail(f"闸门未全部打开，拒绝重连：{reason}")

        cfg = ex.load_execution_config()
        # 时段闸门：mode=sim 时 _window_precheck 直接放行（模拟通道后面没有柜台）。
        # 动作口径按 cancel 判——重连不报单，但它会查委托、必要时发撤单指令，
        # 报单窗口（14:57 截止）比这更严会把收盘后的正常收尾挡在门外。
        _window_precheck(
            cfg, action="cancel", label="重连（不报单，含查询与可能的撤单）", name=name
        )

        executor = _build_executor(cfg, name, action="cancel")
        trade_day = _reconcile_day(name, day)
        result = executor.reconnect(_account_dir(name), trade_day, unresolved_policy=policy or None)
        _print_result(f"{name} {trade_day} 重连后对账", result)
        if result.error:
            raise typer.Exit(code=1)
        console.print(
            "重连成功：本次只做连接与对账，没有报出任何新委托。"
            "推送留痕见 runs/live/<资金账号>/ 下的 channel_messages.jsonl。",
            markup=False,
            highlight=False,
        )

    @app.command("qmt-probe")
    def qmt_probe(
        account: str = typer.Option(..., "--account", help="QMT 资金账号"),
        path: str = typer.Option(
            "",
            "--path",
            # help 文本也走 rich 的标记解析，写成 [qmt].path 会被当样式标签吃掉，
            # 人看到的是"缺省时读 .path"——段名丢了。这里用不带方括号的写法。
            help="MiniQMT 客户端 userdata_mini 完整路径；缺省时读 execution.toml 里 qmt 段的 path",
        ),
        session_id: int = typer.Option(
            0,
            "--session-id",
            help="会话 ID。缺省每次现取一个新值——官方 FAQ 里同一 session_id 两次 connect 之间要隔 "
            "3 秒（QmtConnectError 那个 95 秒报错就是这个），换新值不受限制；"
            "要复现某次探测时才手动传",
        ),
        confirm: bool = typer.Option(
            False,
            "--confirm",
            help="显式确认：不带本参数时脚本只走只读探测，且必须 QMT_CONFIRM 匹配才初始化 trader",
        ),
    ) -> None:
        """QMT 只读探测：连接七步 + asset/positions/orders 三查，不下单不撤单。

        在有 MiniQMT 客户端的机器上跑一次，把 xtquant 的实际返回结构打印出来，
        对照 review/R7_field_checklist.md 逐字段勾选。这台机器上没有终端，
        未装 xtquant 时会返回"未安装 xtquant，跳过实际连接"——不抛 traceback。

        session_id 缺省用当前时间戳现取（和 scripts/qmt_field_probe.py 一个口径），
        每次探测不同号：既不受 3 秒间隔限制，也不会撞掉 mode=live 那次 connect 的时间戳记录。
        """
        import os
        import time

        from quant.live import executor as ex
        from quant.live import qmt as qmt_module

        cfg = ex.load_execution_config()
        q = cfg.qmt
        use_path = path or q.path
        use_session = session_id or int(time.time())
        if not use_path or not os.path.isdir(use_path):
            console.print(
                f"[yellow]{escape(f'[qmt].path 无效：{use_path!r}')}[/yellow]"
                "——"
                "在有 MiniQMT 的机器上填 userdata_mini 完整路径"
            )
            return
        console.print(
            "本次探测的 session_id ="
            f" {use_session}"
            + ("" if session_id else "（现取的，下次探测会换）")
            + escape(
                " ——只读探测不改动 [qmt].session_id，也不会占用正式连接那份 session 的 3 秒间隔"
                "（间隔时间戳按 session 分文件记，探测记在探测那个号上）"
            )
        )
        if confirm and os.environ.get("QMT_CONFIRM", "") != cfg.confirm_phrase:
            console.print(
                "[red]--confirm 需要环境变量 QMT_CONFIRM 与 [auto_trade].confirm_phrase 一致[/red]——"
                f"当前 QMT_CONFIRM={os.environ.get('QMT_CONFIRM', '')!r}"
            )
            raise typer.Exit(code=1)
        try:
            channel = qmt_module.QmtChannel(
                account=account,
                path=use_path,
                session_id=use_session,
                confirm_phrase=cfg.confirm_phrase,
                read_only=True,  # 只读：submit/cancel 会被 ReadOnlyMode 拒
                account_type=q.account_type,
                strategy_name=q.strategy_name,
                order_remark_prefix=q.order_remark_prefix,
            )
        except qmt_module.QmtImportError as exc:
            console.print(f"[yellow]{escape(str(exc))}[/yellow]")
            console.print("跳过实际连接——把本文件在有 QMT 终端的机器上再跑一次")
            return
        except qmt_module.QmtConfirmMismatch as exc:
            console.print(f"[red]{escape(str(exc))}[/red]")
            console.print(
                "探测是只读的，但代码层仍要求 QMT_CONFIRM 匹配——"
                f"export QMT_CONFIRM={cfg.confirm_phrase!r} 再试"
            )
            raise typer.Exit(code=1) from None
        except (
            qmt_module.QmtConfigError,
            qmt_module.QmtConnectError,
            qmt_module.QmtSubscribeError,
        ) as exc:
            console.print(f"[red]{escape(f'探测失败：{exc}')}[/red]")
            raise typer.Exit(code=1) from None

        console.print(
            f"[green]connect + subscribe 通过[/green]  account={account}  path={use_path}  "
            f"session={use_session}"
        )
        # 三项只读查询
        for label, fn in (
            ("asset", lambda: channel.trader.query_stock_asset(channel.account)),
            ("positions", lambda: channel.trader.query_stock_positions(channel.account)),
            ("orders", lambda: channel.trader.query_stock_orders(channel.account)),
        ):
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 - 探测就是要把异常原样吐出来
                console.print(f"[red]{escape(f'{label}：抛异常 {exc!r}')}[/red]")
                continue
            if result is None:
                console.print(
                    f"[yellow]{label}：返回 None[/yellow]——U1 §2.1 说无法区分'空'与'失败'"
                )
                continue
            console.print(f"[bold]{label}[/bold] · {type(result).__name__}")
            _dump_attrs(result)
        console.print(
            "[dim]本命令只读，不会报单也不会撤单；需要看委托与成交字段的原样，"
            "在有终端的机器上跑 python scripts/qmt_field_probe.py（默认同样只读）。"
            "把两边输出对照 review/R7_field_checklist.md 逐条打勾。[/dim]"
        )


def _dump_attrs(obj) -> None:
    """把对象的公开字段名和值原样打印出来——U1 §2.2 说不同版本字段可能增删。"""
    if isinstance(obj, list):
        console.print(f"  list 长度 = {len(obj)}")
        for i, item in enumerate(obj[:3]):
            console.print(f"  [{i}] {type(item).__name__}")
            _dump_attrs(item)
        return
    for name in sorted(dir(obj)):
        if name.startswith("_"):
            continue
        try:
            value = getattr(obj, name)
        except Exception:  # noqa: BLE001
            continue
        if callable(value):
            continue
        console.print(f"  {name} = {value!r}", markup=False)


def _account_dir(name: str) -> Path:
    from quant.paper import ledger

    return ledger.account_dir(name)


def _print_result(title: str, result) -> None:
    # 下面每一处动态文本都要 escape：这些字符串里满是 [auto_trade]、[qmt] 这样的段名，
    # 不转义的话 rich 会把它们当样式标记吃掉，人正好看不到该看的那一段。
    if result.error:
        console.print(f"[red]{escape(f'{title}：{result.error}')}[/red]", highlight=False)
    if result.blocked_by_gate:
        for line in result.blocked_by_gate:
            console.print(f"[yellow]开关拦截：[/yellow] {escape(line)}", highlight=False)
    if result.blocked_by_limits:
        for line in result.blocked_by_limits:
            console.print(f"[yellow]限制拦截：[/yellow] {escape(line)}", highlight=False)
    if result.submitted:
        table = Table(title=f"{title} · 提交 {len(result.submitted)} 笔")
        for column in ("委托号", "证券", "方向", "状态", "成交数量"):
            table.add_column(column)
        for o in result.submitted:
            table.add_row(
                o.client_order_id,
                o.symbol,
                SIDE[o.side],
                STATUS_ZH.get(o.status, o.status),
                f"{o.filled_quantity:,}",
            )  # fmt: skip
        console.print(table)
    if result.skipped_idempotent:
        console.print(
            f"[green]已存在的委托 {len(result.skipped_idempotent)} 笔（幂等，不重复提交）[/green]",
            highlight=False,
        )
    if result.reconciled:
        console.print(
            f"收盘对账：终态 {len(result.reconciled)} 笔（"
            + ", ".join(
                f"{o.symbol}={STATUS_ZH.get(o.status, o.status)}" for o in result.reconciled
            )
            + "）",
            highlight=False,
        )
    if result.unresolved:
        console.print(
            f"[red]未决 {len(result.unresolved)} 笔：[/red]"
            + ", ".join(
                f"{o.symbol}={STATUS_ZH.get(o.status, o.status)}" for o in result.unresolved
            ),
            highlight=False,
        )
    for note in result.anomalies:
        # 不是错误：单子状态没变，但通道给的两个来源对不上、或状态机转不过去。
        # 藏在角落里等于没有——收盘对账要人一眼看到才有人去查。
        console.print(f"[yellow]疑点：[/yellow] {escape(note)}", highlight=False)
    if not any(
        (
            result.error,
            result.blocked_by_gate,
            result.blocked_by_limits,
            result.submitted,
            result.skipped_idempotent,
            result.reconciled,
            result.unresolved,
            result.anomalies,
        )  # fmt: skip
    ):
        console.print(f"{title}：没有需要处理的事情")
