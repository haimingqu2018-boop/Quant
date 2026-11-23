"""自动交易链路（第 6 轮）相关的命令。

系统仍在模拟/受控阶段：真实通道未接入（mode=live 直接拒绝）；三重开关
（master、account.enabled、stages.execution、auto_trade.enabled + mode!=live）
任意一层未打开都不报单。

清单**不**从 CSV 反读——那张表只带 lines，不带 blocked / warnings / signal_date，
回读等于把风控拦过的清单洗白。命令直接调 `daily.make_ticket`，与 run-daily 用同一份代码。
"""

from __future__ import annotations

import time as _time
from datetime import date
from pathlib import Path

import typer
from rich.console import Console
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
    console.print(f"[red]{message}[/red]", highlight=False)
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
    """读取三重开关 + mode，返回 (是否全开, 未开的原因)。

    mode=live 现在还没接入真实通道，也在这一层拦下——省得 ExecutorConfig 构造时才炸，
    也保证所有入口用同一段代码判定，不会哪一条命令漏了检查。
    """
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
    cfg = ex.load_execution_config()
    if not cfg.enabled:
        return False, "自动执行未开启（config/execution.toml 的 [auto_trade].enabled）"
    if cfg.mode == "live":
        return False, (
            "mode=live 需要真实通道，第 7 轮才接入；"
            "请把 config/execution.toml 的 [auto_trade].mode 改回 sim"
        )
    return True, ""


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
        """把当前挂起的委托对应的调仓清单，通过模拟通道报出去。

        清单走 `daily.make_ticket`，被风控 blocked 时直接停下——不会读 CSV 洗白。真实通道未接入
        （mode=live 会在 _triple_gate 里拒绝）。
        """
        from quant.live import executor as ex
        from quant.paper import ledger

        ticket, entries, config = _fresh_ticket(name)
        open_, reason = _triple_gate(name)
        if not open_:
            if not force:
                _fail(f"三重开关未全部打开：{reason}")
            console.print(
                f"[bold red]!! --force 跳过了三重开关：{reason} !![/bold red]", highlight=False
            )

        cfg = ex.load_execution_config()
        executor = ex.Executor(cfg)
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
                o.reason or "",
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
                f"[bold red]!! --force 跳过了三重开关：{reason} !![/bold red]", highlight=False
            )

        cfg = ex.load_execution_config()
        if dry_run:
            console.print(
                f"[green]dry-run：将提交 {len(ticket.lines)} 笔（gate_open={open_ or force}）[/green]"
                f"  {ticket.trade_date} {name}",
                highlight=False,
            )
            return

        executor = ex.Executor(cfg)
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
    ) -> None:
        """手动跑一次收盘对账（重启用它把当日未决订单按 policy 处理）。"""
        from quant.live import executor as ex

        trade_day = _parse_day(day) or date.today()
        cfg = ex.load_execution_config()
        executor = ex.Executor(cfg)
        result = executor.reconcile(_account_dir(name), trade_day)
        _print_result(f"{name} {trade_day} 对账", result)


def _account_dir(name: str) -> Path:
    from quant.paper import ledger

    return ledger.account_dir(name)


def _print_result(title: str, result) -> None:
    if result.error:
        console.print(f"[red]{title}：{result.error}[/red]", highlight=False)
    if result.blocked_by_gate:
        for line in result.blocked_by_gate:
            console.print(f"[yellow]开关拦截：[/yellow] {line}", highlight=False)
    if result.blocked_by_limits:
        for line in result.blocked_by_limits:
            console.print(f"[yellow]限制拦截：[/yellow] {line}", highlight=False)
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
    if not any(
        (
            result.error,
            result.blocked_by_gate,
            result.blocked_by_limits,
            result.submitted,
            result.skipped_idempotent,
            result.reconciled,
            result.unresolved,
        )  # fmt: skip
    ):
        console.print(f"{title}：没有需要处理的事情")
