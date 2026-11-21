"""账户相关的命令：建账、每日流程、状态、核对，以及实盘的成交导入、资金进出、对账。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from quant.ops.commands_data import parse_day, print_problems, print_update_report

console = Console()
SIDE = {"buy": "买入", "sell": "卖出"}


def _fail(message: str) -> None:
    console.print(f"[red]{message}[/red]", highlight=False)
    raise typer.Exit(code=1)


def _trading_day(text: str | None):
    import pandas as pd

    from quant.data import calendar

    day = parse_day(text) or date.today()
    if not calendar.is_trading_day(day):
        _fail(f"{day} 不是交易日")
    return pd.Timestamp(day)


def register(app: typer.Typer) -> None:
    @app.command("account-create")
    def account_create(
        name: str = typer.Argument(..., help="账户名，例如 paper1"),
        mode: str = typer.Option("paper", help="paper（模拟盘）或 live（实盘，人工下单）"),
        cash: float = typer.Option(20000.0, help="初始资金"),
        start: str = typer.Option(None, help="第一个要处理的交易日，默认最近一个交易日"),
        lookback: int = typer.Option(..., help="动量回看的交易日数"),
        top_k: int = typer.Option(..., help="持有只数"),
        frequency: str = typer.Option("weekly", help="weekly 或 monthly"),
    ) -> None:
        """新建一个账户。配置在建账时写定，之后不能改；要换参数就另建一个账户。"""
        from quant.data import calendar
        from quant.paper import ledger

        first = parse_day(start) or calendar.latest_trading_day(date.today()).date()
        if not calendar.is_trading_day(first):
            _fail(f"{first} 不是交易日")
        config = ledger.AccountConfig(
            name=name, mode=mode, initial_cash=cash, start=first.isoformat(),
            strategy={"lookback": lookback, "top_k": top_k, "frequency": frequency},
        )  # fmt: skip
        try:
            folder = ledger.create_account(config)
        except (ledger.LedgerError, ValueError) as exc:
            _fail(str(exc))
        console.print(
            f"已建立账户 {name}（{mode}），从 {first} 开始。目录：{folder}", highlight=False
        )

    @app.command("run-daily")
    def run_daily(
        asof: str = typer.Option(None, "--date", help="处理到哪一天，默认今天"),
        account: list[str] = typer.Option(None, "--account", "-a", help="只处理指定账户，默认全部"),
        no_fetch: bool = typer.Option(False, "--no-fetch", help="不联网更新数据"),
    ) -> None:
        """每日流程：更新数据、校验、推进账户、回放核对、出调仓清单和日报。收盘后执行。"""
        from quant.config import load_costs, load_universe
        from quant.execution.ticket import load_risk
        from quant.paper import daily, ledger

        day = parse_day(asof) or date.today()
        names = account or ledger.list_accounts()
        if not names:
            _fail("还没有任何账户，先用 quant account-create 建一个")
        results, problems, data_report = daily.run_daily(
            day, names, load_universe(), load_costs(), load_risk(), fetch=not no_fetch
        )
        if not no_fetch:
            print_update_report(data_report)
        print_problems(problems, day)
        failed = False
        for result in results:
            status = "[green]正常[/green]" if result.ok else "[red]需要处理[/red]"
            days = (
                f"推进了 {len(result.advanced)} 个交易日" if result.advanced else "没有新的交易日"
            )
            console.print(
                f"{status} {result.account}：{days}。日报：{result.report}", highlight=False
            )
            if result.halted:
                console.print(f"  [red]{result.halted}[/red]", highlight=False)
            for mismatch in result.mismatches:
                console.print(f"  [red]回放核对不一致：{mismatch}[/red]", highlight=False)
            if result.ticket is not None and result.ticket.lines:
                for reason in result.ticket.blocked:
                    console.print(f"  [yellow]不出清单：{reason}[/yellow]", highlight=False)
                for line in result.ticket.lines:
                    console.print(
                        f"  {result.ticket.trade_date} {SIDE[line.side]} {line.symbol} "
                        f"{line.quantity:,}，建议限价 {line.limit_price}",
                        highlight=False,
                    )
                if result.ticket_file:
                    console.print(f"  调仓清单：{result.ticket_file}", highlight=False)
            failed |= not result.ok
        if failed:
            raise typer.Exit(code=1)

    @app.command("account-status")
    def account_status(name: str = typer.Argument(None, help="账户名；不写则列出全部账户")) -> None:
        """查看账户的当前状态。"""
        from quant.paper import ledger

        names = [name] if name else ledger.list_accounts()
        if not names:
            console.print("还没有任何账户。")
            return
        for item in names:
            try:
                config, entries = ledger.load_config(item), ledger.read_journal(item)
            except ledger.LedgerError as exc:
                _fail(str(exc))
            console.print(
                f"[bold]{item}[/bold]（{config.mode}），起始 {config.start}，"
                f"初始资金 {config.initial_cash:,.0f}，策略参数 {config.strategy}",
                highlight=False,
            )
            if not entries:
                console.print("  还没有处理过任何交易日")
                continue
            last = entries[-1]
            record, state = last["record"], last["state"]
            console.print(
                f"  处理到 {last['date']}：总资产 {record['equity']:,.2f}，现金 {state['cash']:,.2f}，"
                f"净值 {record['nav']:.4f}，持仓 {record['positions'] or '无'}",
                highlight=False,
            )
            for order in state["pending"]:
                console.print(
                    f"  等待执行：{SIDE[order['side']]} {order['symbol']} {order['quantity']:,}"
                    f"（信号日 {order['created']}）",
                    highlight=False,
                )

    @app.command("account-verify")
    def account_verify(name: str = typer.Argument(..., help="账户名")) -> None:
        """用当前的数据和代码把账户的全部历史重算一遍，与日志逐日比对。"""
        import pandas as pd

        from quant.config import load_costs, load_universe
        from quant.market import MarketData
        from quant.paper import ledger

        entries = ledger.read_journal(name)
        if not entries:
            console.print("账户还没有处理过任何交易日。")
            return
        universe = load_universe()
        market = MarketData.load(universe, until=pd.Timestamp(entries[-1]["date"]))
        found = ledger.verify(name, market, universe, load_costs())
        if found:
            for mismatch in found:
                console.print(f"[red]{mismatch}[/red]", highlight=False)
            raise typer.Exit(code=1)
        console.print(f"[green]{len(entries)} 个交易日全部与日志一致[/green]")

    # ---- 实盘的外部输入

    def _live_inputs(name: str, day):
        from quant.paper import ledger

        config = ledger.load_config(name)
        if config.mode != ledger.LIVE:
            _fail(f"{name} 是模拟盘账户，成交由系统自动撮合，不需要导入")
        return ledger, ledger.read_inputs(name, f"{day:%Y-%m-%d}")

    @app.command("fills-import")
    def fills_import(
        name: str = typer.Argument(..., help="账户名"),
        file: Path = typer.Option(
            ..., "--file", help="券商客户端导出的当日成交明细（CSV 或 Excel）"
        ),
        day_text: str = typer.Option(None, "--date", help="成交日期，默认今天"),
    ) -> None:
        """导入某个交易日的实际成交。导入后执行 quant run-daily 记账。"""
        from quant.config import load_costs, load_universe
        from quant.execution import fills as fills_module
        from quant.market import MarketData

        day = _trading_day(day_text)
        ledger, inputs = _live_inputs(name, day)
        universe, costs = load_universe(), load_costs()
        account = ledger.load_account(name)
        if account.last_day and f"{day:%Y-%m-%d}" <= account.last_day:
            _fail(f"{day:%Y-%m-%d} 已经处理完并记入日志（账面截至 {account.last_day}），不能再导入")
        expected = _next_day(account.last_day or ledger.load_config(name).start, account.last_day)
        if day != expected:
            _fail(
                f"账面截至 {account.last_day}，下一个要处理的交易日是 {expected:%Y-%m-%d}，不是 {day:%Y-%m-%d}"
            )
        try:
            rows = fills_module.parse_fills(file, day, universe)
        except (fills_module.FillImportError, OSError) as exc:
            _fail(str(exc))
        if not rows:
            _fail(
                f"文件里没有 {day:%Y-%m-%d} 的成交。当天确实没有成交的话，用 quant fills-none 确认"
            )
        market = MarketData.load(universe, until=day)
        fills = fills_module.consolidate(rows, day, account.pending, market, universe, costs)
        problems = fills_module.check_against_account(fills, account, universe)
        if problems:
            _fail("；".join(problems))
        inputs.fills = fills_module.fills_to_dicts(fills)
        try:
            target = ledger.write_inputs(name, f"{day:%Y-%m-%d}", inputs)
        except ledger.LedgerError as exc:
            _fail(str(exc))
        table = Table(
            title=f"{day:%Y-%m-%d} 导入的成交（{len(rows)} 条明细合并为 {len(fills)} 笔）"
        )
        for column in ("证券", "方向", "数量", "均价", "金额", "费用", "费用来源"):
            table.add_column(column)
        for fill in fills:
            table.add_row(
                fill.symbol, SIDE[fill.side], f"{fill.quantity:,}", f"{fill.price:.4f}",
                f"{fill.amount:,.2f}", f"{fill.fees:.2f}",
                "按成本模型估算" if "estimated" in fill.source else "文件",
            )  # fmt: skip
        console.print(table)
        console.print(f"已保存：{target}。执行 quant run-daily 记账。", highlight=False)

    @app.command("fills-none")
    def fills_none(
        name: str = typer.Argument(..., help="账户名"),
        day_text: str = typer.Option(None, "--date", help="日期，默认今天"),
    ) -> None:
        """确认某个交易日没有任何成交（没下单，或下了单没成交）。"""
        day = _trading_day(day_text)
        ledger, inputs = _live_inputs(name, day)
        inputs.fills = []
        try:
            ledger.write_inputs(name, f"{day:%Y-%m-%d}", inputs)
        except ledger.LedgerError as exc:
            _fail(str(exc))
        console.print(f"已确认 {day:%Y-%m-%d} 没有成交。未成交的委托会顺延。", highlight=False)

    @app.command("cash-flow")
    def cash_flow(
        name: str = typer.Argument(..., help="账户名"),
        deposit: float = typer.Option(
            0.0, help="转入的金额（转出写负数）。按当日净值折成份额，不影响净值"
        ),
        adjust: float = typer.Option(
            0.0, help="把账面现金修正这么多，使它与券商实际现金一致。计入收益，会影响净值"
        ),
        note: str = typer.Option("", help="说明"),
        day_text: str = typer.Option(None, "--date", help="生效的交易日，默认今天"),
    ) -> None:
        """登记资金进出或现金修正，在该交易日收盘后生效。"""
        from quant.paper import ledger

        if not deposit and not adjust:
            _fail("--deposit 和 --adjust 至少写一个")
        day = _trading_day(day_text)
        key = f"{day:%Y-%m-%d}"
        inputs = ledger.read_inputs(name, key)
        inputs.deposit, inputs.adjustment = inputs.deposit + deposit, inputs.adjustment + adjust
        inputs.note = "；".join(x for x in (inputs.note, note) if x)
        try:
            ledger.load_config(name)
            ledger.write_inputs(name, key, inputs)
        except ledger.LedgerError as exc:
            _fail(str(exc))
        console.print(
            f"已登记 {key}：资金进出合计 {inputs.deposit:+,.2f}，现金修正合计 {inputs.adjustment:+,.2f}",
            highlight=False,
        )

    @app.command("reconcile")
    def reconcile(
        name: str = typer.Argument(..., help="账户名"),
        cash: float = typer.Option(..., help="券商账户里的可用资金加冻结资金"),
        position: list[str] = typer.Option(
            None, "--position", "-p", help="实际持仓，写成 510300=9900，可重复"
        ),
    ) -> None:
        """把账面的现金和持仓与券商账户里的实际情况逐项比较。只比较，不修改账面。"""
        from quant.data.symbols import Symbol
        from quant.execution import fills as fills_module
        from quant.execution.ticket import load_risk
        from quant.paper import ledger

        actual = {}
        for item in position or []:
            code, _, quantity = item.partition("=")
            try:
                actual[str(Symbol.parse(code))] = int(quantity)
            except ValueError:
                _fail(f"持仓写成 510300=9900 这种形式：{item!r}")
        try:
            account = ledger.load_account(name)
        except ledger.LedgerError as exc:
            _fail(str(exc))
        rows = fills_module.compare_positions(account, cash, actual, load_risk().cash_tolerance)
        table = Table(title=f"{name} 对账（账面截至 {account.last_day}）")

        def fmt(value, signed: bool = False) -> str:
            spec = ("+" if signed else "") + (",.2f" if isinstance(value, float) else ",")
            return format(value, spec)

        for column in ("项目", "账面", "券商", "差额", "结论"):
            table.add_column(column, justify="right")
        for row in rows:
            table.add_row(
                row["item"], fmt(row["book"]), fmt(row["broker"]), fmt(row["diff"], True),
                "[green]一致[/green]" if row["ok"] else "[red]不一致[/red]",
            )  # fmt: skip
        console.print(table)
        if not all(row["ok"] for row in rows):
            console.print(
                "现金差额如果来自分红到账时间、利息或费用差异，可以用 quant cash-flow --adjust 修正；"
                "持仓不一致要先查明原因。",
                highlight=False,
            )
            raise typer.Exit(code=1)

    @app.command("execution-stats")
    def execution_stats(name: str = typer.Argument(..., help="账户名")) -> None:
        """汇总历史成交的质量：成交率、相对开盘价的滑点、费率，并与成本假设对照。"""
        import pandas as pd

        from quant.config import load_costs
        from quant.execution import fills as fills_module
        from quant.paper import ledger

        entries, costs = ledger.read_journal(name), load_costs()
        frames = []
        new_orders = 0
        for previous, entry in zip(entries, entries[1:], strict=False):
            orders = previous["state"]["pending"]
            # 顺延的委托每天都会再出现一次，统计成交率时只在它第一次出现的那天计入
            new_orders += sum(o["quantity"] for o in orders if o["created"] == previous["date"])
            if orders or entry["record"]["fills"]:
                frame = fills_module.execution_quality(entry["record"]["fills"], orders, costs)
                frame.insert(0, "date", entry["date"])
                frames.append(frame)
        if not frames:
            console.print("还没有任何成交。")
            return
        table = pd.concat(frames, ignore_index=True)
        done = table[table["filled"] > 0]
        console.print(f"委托 {len(table)} 笔次，其中有成交的 {len(done)} 笔次", highlight=False)
        if new_orders:
            ratio = table["filled"].sum() / new_orders
            console.print(
                f"按数量计的成交率（成交数量 ÷ 清单上的数量）：{ratio:.1%}", highlight=False
            )
        if "slippage_vs_open" in done and done["slippage_vs_open"].notna().any():
            console.print(
                f"相对开盘价的平均滑点：{done['slippage_vs_open'].mean():.3%}"
                f"（成本假设 {costs.slippage_rate:.3%}）；平均费率：{done['fee_rate'].mean():.3%}",
                highlight=False,
            )


def _next_day(anchor: str, last_day: str | None):
    """账户下一个要处理的交易日：还没处理过任何一天时是起始日，否则是 last_day 之后的第一个交易日。"""
    import pandas as pd

    from quant.data import calendar

    if last_day is None:
        return pd.Timestamp(anchor)
    return calendar.next_trading_day(pd.Timestamp(last_day).date())
