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
        lookback: int = typer.Option(None, help="动量回看的交易日数（rotation 策略必填）"),
        top_k: int = typer.Option(None, help="持有只数（rotation 策略必填）"),
        frequency: str = typer.Option(None, help="调仓频率，写法见 quant schedule --help"),
        strategy: str = typer.Option("rotation", help="策略类型，见 quant strategies"),
        param: list[str] = typer.Option(
            None,
            "--param",
            "-P",
            help="策略的其他参数，写成 trend_ma=60 或 weights.510300.SH=0.6，可重复",
        ),
        risk: list[str] = typer.Option(
            None,
            "--risk",
            "-R",
            # help 文本走 rich 的标记解析：写成 [overlay] 会被当样式标签吃掉，
            # 人只看到"config/risk.toml 的 "——段名正好是要看的那个。
            help="风险覆盖层的规则，写成 vol_target=0.12，可重复；不写则取 config/risk.toml 里 overlay 段的规则",
        ),
    ) -> None:
        """新建一个账户。建账时把策略、标的池、费率、撮合设定、风控规则写进账户；之后用 account-reconfigure 调整。"""
        from quant.config import ConfigError, load_costs, load_universe
        from quant.data import calendar
        from quant.execution.ticket import load_overlay
        from quant.ops import params as params_module
        from quant.paper import ledger
        from quant.strategy import etf_rotation as strategies

        first = parse_day(start) or calendar.latest_trading_day(date.today()).date()
        if not calendar.is_trading_day(first):
            _fail(f"{first} 不是交易日")
        try:
            spec = params_module.strategy_spec(strategy, lookback, top_k, frequency, param)
            missing = strategies.required(spec)
            if missing:
                # --lookback 20 与 -P lookback=20 写进配置的是同一个键，哪种写法都算数
                _fail(f"{strategy} 策略要写明 {'、'.join(missing)}（例如 -P {missing[0]}=…）")
            rules = load_overlay()
            for path, raw in params_module.pairs(risk):
                params_module.assign(rules, path, raw)
        except (ValueError, ConfigError) as exc:
            _fail(str(exc))
        config = ledger.AccountConfig(
            name=name, mode=mode, initial_cash=cash, start=first.isoformat(), strategy=spec
        )
        try:
            # 建账时把当前的标的池、费率、风控规则写进账户配置，之后不随全局文件变化
            folder = ledger.create_account(config, load_universe(), load_costs(), rules)
        except (ledger.LedgerError, ValueError, TypeError) as exc:
            _fail(str(exc))
        console.print(
            f"已建立账户 {name}（{mode}），从 {first} 开始。策略：{config.build_strategy().summary()}。"
            f"目录：{folder}",
            highlight=False,
        )
        rules_text = config.build_overlay().describe()
        console.print(
            "风控规则：" + ("；".join(rules_text) if rules_text else "没有启用"), highlight=False
        )

    @app.command("run-daily")
    def run_daily(
        asof: str = typer.Option(None, "--date", help="处理到哪一天，默认今天"),
        account: list[str] = typer.Option(None, "--account", "-a", help="只处理指定账户，默认全部"),
        no_fetch: bool = typer.Option(False, "--no-fetch", help="不联网更新数据"),
    ) -> None:
        """每日流程：更新数据、校验、回放核对、推进账户、出调仓清单和日报。收盘后执行。

        每个环节做不做由 config/control.toml 决定（quant control 查看）。
        退出码：0 正常；1 有事情需要处理；3 没有出错，但按开关的设定没有完整运行（冻结、暂停记账等）。
        """
        from quant import control
        from quant.config import load_universe
        from quant.execution.ticket import load_risk
        from quant.paper import daily, ledger

        day = parse_day(asof) or date.today()
        try:
            controls = control.load()
        except control.ControlError as exc:
            _fail(f"控制面配置有错，今天什么都不做：{exc}")
        if not controls.master:
            console.print(
                "[yellow]量化总开关处于关闭状态（config/control.toml 的 master.enabled）："
                "全部账户冻结，只估值记账，不出信号、不执行。[/yellow]"
            )
        names = account or ledger.list_accounts()
        if not names:
            _fail("还没有任何账户，先用 quant account-create 建一个")
        from quant.ops import stages

        # 阶段记录：一次运行一份 runs/daily/<时间>.json，边跑边写，中途崩了前面的还在
        log = stages.StagesLog(command="run-daily", day=day)
        collected: list = []
        for unknown in controls.unknown_accounts(ledger.list_accounts()):
            console.print(
                f"[yellow]control.toml 里给账户 {unknown} 写了覆盖，但没有这个账户（名字拼错了？）[/yellow]",
                highlight=False,
            )
        from quant.data import adjudicate as adjudicate_module
        from quant.data import calendar as calendar_module
        from quant.data import overrides as overrides_module

        try:
            results, problems, data_report = daily.run_daily(
                day, names, load_universe(), load_risk(), fetch=not no_fetch, controls=controls,
                log=log, collected=collected,
            )  # fmt: skip
        except (overrides_module.OverrideError, adjudicate_module.AdjudicationError) as exc:
            # 第 9 轮 §8：裁决文件（overrides / adjudications）半行或被写坏时，读取挂在取数与校验
            # 路径上，原来是一屏 JSONDecodeError 的 traceback。换成说清"哪个文件第几行、能怎么修"，
            # 停住、退出码 1，一行数据都不动。
            _fail(f"人工裁决文件有问题，今天什么都不做：{exc}")
        except calendar_module.CalendarError as exc:
            # 第 9 轮：交易日历覆盖不到（年初还没更新、日历文件被删）是最常见的一类"数据不在"。
            # 原来它一路把命令打崩：现场看到的是一屏 traceback，而不是"接下来该干什么"。
            # pre-market 那边早就把同一种情况说成了人话（commands_observability.py:190），
            # run-daily 补齐——停住、退出码 1、给出可执行的下一步。
            _fail(
                f"交易日历有问题，今天什么都不做：{exc}。"
                "先 quant update-data 把日历更新到覆盖今天，或用 --date 指到日历里已有的日子再跑。"
            )
        if not no_fetch and controls.fetch:
            print_update_report(data_report)
        elif not controls.fetch:
            console.print("[yellow]联网更新已关闭（stages.fetch），只用本地已有的数据。[/yellow]")
        print_problems(problems, day)
        limited = not controls.master
        failed = False
        summary = []
        for result in results:
            switches = controls.for_account(result.account)
            limited |= not switches.normal
            summary.append({"account": result.account, "advanced": result.advanced,
                            "halted": result.halted, "skipped": result.skipped,
                            "flags": switches.step_flags()})  # fmt: skip
            if result.skipped:
                console.print(
                    f"[yellow]跳过[/yellow] {result.account}：{result.skipped}", highlight=False
                )
                continue
            status = "[green]正常[/green]" if result.ok else "[red]需要处理[/red]"
            days = (
                f"推进了 {len(result.advanced)} 个交易日" if result.advanced else "没有新的交易日"
            )
            console.print(
                f"{status} {result.account}：{days}。日报：{result.report or '（已关闭）'}",
                highlight=False,
            )
            for notice in result.notices:
                console.print(f"  [yellow]{notice}[/yellow]", highlight=False)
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
        code = 1 if failed else (3 if limited else 0)
        log.set_accounts(summary)  # 带 flags 的那份，与 runs.jsonl 里同一口径
        console.print("阶段：", markup=False, highlight=False)
        for line in log.text_lines():
            console.print(f"  {line}", markup=False, highlight=False)
        if log.degraded:
            # 第 9 轮 §8：runs/daily 写不下去只让"这份证据"缺一块，记账和日报照做
            console.print(f"  {log.flush_notice()}", markup=False, highlight=False)
        run_entry = {
            "date": str(day),
            "exit": code,
            "fetch": not no_fetch and controls.fetch,
            "master": controls.master,
            "accounts": summary,
        }
        try:
            from quant.ops import alerts

            console.print(alerts.summary_text(), markup=False, highlight=False)
        except Exception as exc:  # noqa: BLE001 告警摘要读不出来不影响流程
            console.print(f"告警摘要读不出来：{type(exc).__name__}: {exc}", markup=False)
        lost = [detail for _lvl, kind, detail in collected if kind == "failed"]
        if lost:
            # 第 9 轮 §8：告警写不出去时必须让人看见"写不出去"这件事本身，
            # 但它是告警出口的故障，不参与退出码——记账结果不受它影响
            console.print(
                f"告警写不下去：{len(lost)} 条（不影响记账与退出码）。"
                f"第一条原因：{lost[0]}。检查 alerts 目录（默认 QUANT_HOME/alerts）是否可写。",
                markup=False,
                highlight=False,
            )
        run_entry["stages"] = log.finish(code)["stages"]
        _log_run(run_entry)
        if code:
            if code == 3:
                console.print(
                    "[yellow]没有出错，但按开关的设定没有完整运行（退出码 3）。quant control 查看。[/yellow]"
                )
            raise typer.Exit(code=code)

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
                f"初始资金 {config.initial_cash:,.0f}",
                highlight=False,
            )
            console.print(f"  策略：{config.build_strategy().summary()}", highlight=False)
            rules = config.build_overlay().describe()
            console.print("  风控规则：" + ("；".join(rules) or "没有启用"), highlight=False)
            for mark in ledger.config_marks(item):
                console.print(
                    f"  配置调整（{mark['after'] or '起始日'} 之后生效）：{'；'.join(mark['diff'])}"
                    f"。原因：{mark['reason']}",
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
            flags = last.get("controls") or {}
            if flags.get("frozen"):
                console.print("  这一天是在量化关闭（冻结）的状态下记的", highlight=False)
            for item_ in state.get("receivables", []):
                console.print(
                    f"  应收分红：{item_['symbol']} {item_['amount']:,.2f} 元"
                    f"（{item_['ex_date']} 除息，账面尚未转入现金）",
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
        from quant.paper import daily, ledger

        entries = ledger.read_journal(name)
        if not entries:
            console.print("账户还没有处理过任何交易日。")
            return
        import pandas as pd

        market = daily.load_market(name, pd.Timestamp(entries[-1]["date"]))
        found = ledger.verify(name, market)
        if found:
            for mismatch in found:
                console.print(f"[red]{mismatch}[/red]", highlight=False)
            raise typer.Exit(code=1)
        console.print(f"[green]{len(entries)} 个交易日全部与日志一致[/green]")

    @app.command("account-rebase")
    def account_rebase(
        name: str = typer.Argument(..., help="账户名"),
        reason: str = typer.Option(..., help="为什么要重新定基（会写进日志）"),
    ) -> None:
        """回放核对不一致、并且已经查明原因时：声明从最后一天起以日志里的状态为准。

        之前的记录原样保留，只在日志末尾追加一条标记。之后的核对从这一天的状态开始。
        """
        from quant.paper import ledger

        try:
            mark = ledger.rebase(name, reason)
        except ledger.LedgerError as exc:
            _fail(str(exc))
        console.print(f"已在 {mark['date']} 重新定基。原因：{mark['reason']}", highlight=False)

    @app.command("account-reconfigure")
    def account_reconfigure(
        name: str = typer.Argument(..., help="账户名"),
        reason: str = typer.Option(..., help="为什么要调整（会写进日志）"),
        lookback: int = typer.Option(None, help="动量回看的交易日数"),
        top_k: int = typer.Option(None, help="持有只数"),
        frequency: str = typer.Option(None, help="调仓频率"),
        setting: list[str] = typer.Option(
            None,
            "--set",
            help="任意一项，写成 sim.price_band=0.03 或 costs.fees.fund.commission_min=0，可重复。"
            "去掉一个可选参数写 strategy.trend_ma=null；换策略类型写 strategy.type=fixed，"
            "并在同一条命令里把新类型的参数给全",
        ),
        use_global_universe: bool = typer.Option(
            False, "--use-global-universe", help="把标的池换成现在 config/universe_etf.toml 里的"
        ),
        use_global_costs: bool = typer.Option(
            False, "--use-global-costs", help="把费率换成现在 config/costs.toml 里的"
        ),
        effective_from: str = typer.Option(
            None, "--from", help="从哪个交易日起生效；不写则从账户还没记账的第一天起"
        ),
    ) -> None:
        """中途调整账户的策略参数、撮合设定、费率、标的池或风控规则。

        从账户还没记账的第一天起生效（或 --from 指定的那一天），之前的记录不动；调整记在日志里，
        重放时按当时生效的配置算。先套用 --use-global-*，再套用 --set。模式、初始资金、起始日不能改。
        换策略类型（--set strategy.type=…）时旧类型的参数全部作废，新类型的参数要在这条命令里给全。
        """
        import copy

        from quant import config as config_module
        from quant.config import load_costs, load_universe
        from quant.data import calendar
        from quant.ops import params as params_module
        from quant.paper import ledger
        from quant.strategy import etf_rotation as strategies

        try:
            current = ledger.load_config(name)
            settings = params_module.pairs(setting)
        except (ledger.LedgerError, ValueError) as exc:
            _fail(str(exc))
        changes: dict[str, dict] = {}

        def section(key: str) -> dict:
            if key not in changes:
                changes[key] = copy.deepcopy(getattr(current, key))
            return changes[key]

        # 先换成全局的，再套用逐项的修改：两者同时给出时都生效
        if use_global_universe:
            changes["universe"] = config_module.universe_to_dict(load_universe())
        if use_global_costs:
            changes["costs"] = config_module.costs_to_dict(load_costs())
        # 换策略类型：从空的参数表开始。--set 只能加键改键，留着旧类型的参数新类型不认
        kinds = [params_module.parse_value(raw) for path, raw in settings
                 if path.strip() == "strategy.type"]  # fmt: skip
        default_kind = strategies.EtfRotation.kind
        if kinds and kinds[-1] != current.strategy.get("type", default_kind):
            changes["strategy"] = {}
        for key, value in (("lookback", lookback), ("top_k", top_k), ("frequency", frequency)):
            if value is not None:
                section("strategy")[key] = value
        try:
            for path, raw in settings:
                head = params_module.split_path(path)[:1]
                if not head or head[0] not in ledger.RECONFIGURABLE or "." not in path:
                    _fail(
                        f"--set 的键要以 {list(ledger.RECONFIGURABLE)} 之一开头，"
                        f"例如 sim.price_band=0.03：{path!r}"
                    )
                params_module.assign(section(head[0]), path.split(".", 1)[1], raw)
        except ValueError as exc:
            _fail(str(exc))
        if not changes:
            _fail("没有指定任何要改的项")
        if "strategy" in changes:
            spec = changes["strategy"]
            if spec.get("type") == default_kind:
                del spec["type"]  # rotation 不写 type，与建账时的写法一致
            # 这次设成 null 的可选参数就是「不设」，从配置里去掉（原来就是 null 的不动）
            for key in [k for k, v in spec.items()
                        if v is None and current.strategy.get(k, 0) is not None]:  # fmt: skip
                del spec[key]
            missing = strategies.required(spec)
            if missing:
                _fail(f"{spec.get('type', default_kind)} 策略要写明 {'、'.join(missing)}")
        try:
            after = None
            if effective_from is not None:
                first = parse_day(effective_from)
                if not calendar.is_trading_day(first):
                    _fail(f"{first} 不是交易日")
                after = f"{calendar.prev_trading_day(first):%Y-%m-%d}"
            mark = ledger.reconfigure(name, changes, reason, after)
        except (ledger.LedgerError, calendar.CalendarError) as exc:
            _fail(str(exc))
        since = mark["after"] or "起始日"
        console.print(f"已调整，{since} 之后的交易日生效：", highlight=False)
        for line in mark["diff"]:
            console.print(f"  {line}", highlight=False)

    # ---- 实盘的外部输入

    def _live_inputs(name: str, day):
        """实盘账户某天的外部输入。日期必须是账户下一个要处理的交易日，写错日期等于没有登记。"""
        from quant.paper import ledger

        try:
            config = ledger.load_config(name)
            account = ledger.load_account(name, config)
        except ledger.LedgerError as exc:
            _fail(str(exc))
        if config.mode != ledger.LIVE:
            _fail(f"{name} 是模拟盘账户，成交由系统自动撮合，不需要导入")
        if account.last_day and f"{day:%Y-%m-%d}" <= account.last_day:
            _fail(f"{day:%Y-%m-%d} 已经处理完并记入日志（账面截至 {account.last_day}），不能再改")
        try:
            expected = _next_day(config.start, account.last_day)
        except RuntimeError as exc:  # 交易日历覆盖不到
            _fail(str(exc))
        if day != expected:
            _fail(
                f"账面截至 {account.last_day or '（还没有开始）'}，下一个要处理的交易日是 "
                f"{expected:%Y-%m-%d}，不是 {day:%Y-%m-%d}"
            )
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
        from quant.execution import fills as fills_module
        from quant.paper import daily

        day = _trading_day(day_text)
        ledger, inputs = _live_inputs(name, day)
        config = ledger.load_config(name)
        universe, costs = config.build_universe(), config.build_costs()
        account = ledger.load_account(name)
        try:
            rows = fills_module.parse_fills(file, day, universe)
        except (fills_module.FillImportError, OSError) as exc:
            _fail(str(exc))
        if not rows:
            _fail(
                "文件里没有任何成交记录。当天确实没有成交的话，用 quant fills-none 确认；"
                "否则检查是不是导出了空文件"
            )
        market = daily.load_market(name, day)
        fills = fills_module.consolidate(rows, day, account.pending, market, universe, costs)
        # 在账户副本上用正式的记账代码试记一遍（包含当天的除权除息、资金进出、持仓修正）。
        # 试记要用到当天的行情；收盘后先导入、再跑每日流程时行情还没更新，这时留到记账时再检查
        checked = any(market.bar(symbol, day) is not None for symbol in universe.symbols)
        if checked:
            simulator = ledger.make_simulator(config, market)
            problem = fills_module.dry_run(simulator, account, fills, day, inputs)
            if problem:
                _fail(
                    f"这些成交记不进账面：{problem}。账面可能与实际不符，先用 quant reconcile 对账"
                )
        replaced = len(inputs.fills or [])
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
        if replaced:
            console.print(f"[yellow]替换了之前为这一天导入的 {replaced} 笔成交。[/yellow]")
        if not checked:
            console.print(
                "[yellow]当天的行情还没有更新，这些成交能不能记进账面要等记账时才知道。[/yellow]"
                "记不进去的话 run-daily 会停下并说明原因，改正后重新导入即可。",
                highlight=False,
            )
        console.print(f"已保存：{target}。执行 quant run-daily 记账。", highlight=False)

    @app.command("fills-none")
    def fills_none(
        name: str = typer.Argument(..., help="账户名"),
        day_text: str = typer.Option(None, "--date", help="日期，默认今天"),
        discard: bool = typer.Option(
            False, "--discard", help="这一天已经导入过成交时，确认要把它们作废"
        ),
    ) -> None:
        """确认某个交易日没有任何成交（没下单，或下了单没成交）。"""
        day = _trading_day(day_text)
        ledger, inputs = _live_inputs(name, day)
        if inputs.fills and not discard:
            _fail(
                f"{day:%Y-%m-%d} 已经导入了 {len(inputs.fills)} 笔成交。"
                "确实要把它们作废、改成「没有成交」的话，加上 --discard"
            )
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
            0.0, help="转入的金额（转出写负数）。按上一交易日收盘的净值折成份额，不影响净值"
        ),
        adjust: float = typer.Option(
            0.0, help="把账面现金修正这么多，使它与券商实际现金一致。计入收益，会影响净值"
        ),
        note: str = typer.Option("", help="说明"),
        day_text: str = typer.Option(None, "--date", help="生效的交易日，默认今天"),
        force: bool = typer.Option(
            False, "--force", help="修正金额恰好等于账面的应收分红时，确认这不是分红提前到账"
        ),
    ) -> None:
        """登记资金进出或现金修正，在该交易日开盘前生效（当天的买入可以用到转入的钱）。

        同一天可以登记多次，金额累加；登记错了就再登记一笔相反的数。
        """
        from itertools import combinations

        from quant.paper import ledger

        if not deposit and not adjust:
            _fail("--deposit 和 --adjust 至少写一个")
        day = _trading_day(day_text)
        key = f"{day:%Y-%m-%d}"
        try:
            inputs = ledger.read_inputs(name, key)
            inputs.deposit, inputs.adjustment = inputs.deposit + deposit, inputs.adjustment + adjust
            inputs.note = "；".join(x for x in (inputs.note, note) if x)
            account = ledger.load_account(name)
            # 转出和负的修正都只能动用现金。按记账时的顺序（先资金进出、后现金修正）用账面现金查一遍，
            # 免得到了那天记不进去、账户停住
            cash = account.cash
            if cash + inputs.deposit < 0:
                _fail(
                    f"账面现金只有 {cash:,.2f}，不够转出 {-inputs.deposit:,.2f}。"
                    "要先卖出持仓，钱到账后再转出"
                )
            if cash + inputs.deposit + inputs.adjustment < 0:
                _fail(f"现金修正 {inputs.adjustment:+,.2f} 之后账面现金为负，登记的数有误")
            # 分红提前到账造成的差额不能用修正去补：到期时账面自己会把应收转入现金，补了就记了两次
            amounts = [r.amount for r in account.receivables]
            groups = (g for n in range(1, len(amounts) + 1) for g in combinations(amounts, n))
            if adjust > 0 and not force and len(amounts) <= 12:
                if any(abs(adjust - sum(g)) <= 0.01 for g in groups):
                    _fail(
                        f"修正金额 {adjust:,.2f} 正好等于账面上的应收分红。分红提前到账不需要修正："
                        "账面到期会自动把它转入现金，当天的买入要用到它时也会自动提前转入。"
                        "确实是别的原因造成的差额，加上 --force"
                    )
            ledger.write_inputs(name, key, inputs)
        except ledger.LedgerError as exc:
            _fail(str(exc))
        console.print(
            f"已登记 {key}：资金进出合计 {inputs.deposit:+,.2f}，现金修正合计 {inputs.adjustment:+,.2f}",
            highlight=False,
        )

    @app.command("position-adjust")
    def position_adjust(
        name: str = typer.Argument(..., help="账户名"),
        position: list[str] = typer.Option(
            ..., "--position", "-p", help="券商账户里的实际份额，写成 512100=3619，可重复"
        ),
        reason: str = typer.Option(..., help="为什么账面与实际不符（会写进日志）"),
        day_text: str = typer.Option(None, "--date", help="生效的交易日，默认今天"),
    ) -> None:
        """把账面的持仓份额改成券商账户里的实际数。只在查明了原因之后用。

        典型的情况是份额折算：账面把不足 1 份的零头舍去，有的基金是进一，会差 1 份。
        在该交易日开盘前生效（排在当天的除权除息之后），不动现金，差出来的市值计入收益。
        """
        from quant.data.symbols import Symbol
        from quant.paper import ledger

        if not reason.strip():
            _fail("持仓修正必须写明原因")
        day = _trading_day(day_text)
        key = f"{day:%Y-%m-%d}"
        try:
            config = ledger.load_config(name)
            account = ledger.load_account(name, config)
            inputs = ledger.read_inputs(name, key)
            universe = config.build_universe()
            # 差额是对着账面现在的份额算的，所以只能登记在账户下一个要处理的交易日
            try:
                expected = _next_day(config.start, account.last_day)
            except RuntimeError as exc:
                _fail(str(exc))
            if day != expected:
                _fail(f"持仓修正只能登记在账户下一个要处理的交易日 {expected:%Y-%m-%d}，不是 {key}")
            lines = []
            for item in position:
                code, _, quantity = item.partition("=")
                try:
                    symbol, actual = str(Symbol.parse(code)), int(quantity)
                except ValueError:
                    _fail(f"持仓写成 512100=3619 这种形式：{item!r}")
                if symbol not in universe.instruments:
                    _fail(f"{symbol} 不在这个账户的标的池内")
                if actual < 0:
                    _fail("份额不能为负")
                book = account.shares(symbol)
                inputs.positions[symbol] = actual - book
                lines.append(f"{symbol}：账面 {book:,} → 实际 {actual:,}（{actual - book:+,}）")
            inputs.positions = {s: d for s, d in inputs.positions.items() if d}
            inputs.note = "；".join(x for x in (inputs.note, f"持仓修正：{reason.strip()}") if x)
            ledger.write_inputs(name, key, inputs)
        except ledger.LedgerError as exc:
            _fail(str(exc))
        for line in lines:
            console.print(line, highlight=False)
        console.print(
            f"已登记，{key} 开盘前生效。差额按账面现在的份额算；"
            "如果这一天有份额折算，等折算记完账的第二天再修正。",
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
            if value is None:
                return "-"
            spec = ("+" if signed else "") + (",.2f" if isinstance(value, float) else ",")
            return format(value, spec)

        for column in ("项目", "账面", "券商", "差额", "结论", "说明"):
            table.add_column(column, justify="right")
        for row in rows:
            table.add_row(
                row["item"], fmt(row["book"]), fmt(row["broker"]), fmt(row["diff"], True),
                "[green]一致[/green]" if row["ok"] else "[red]不一致[/red]", row["note"],
            )  # fmt: skip
        console.print(table)
        if not all(row["ok"] for row in rows):
            console.print(
                "现金差额如果来自利息或费用与估算不同，可以用 quant cash-flow --adjust 修正；"
                "分红提前到账不要修正。持仓不一致要先查明原因，查明后用 quant position-adjust 改成实际的数。",
                highlight=False,
            )
            raise typer.Exit(code=1)

    @app.command("risk")
    def risk_report(name: str = typer.Argument(..., help="账户名")) -> None:
        """当前持仓的风险：波动、VaR/ES、集中度、相关性、回撤规则的状态。只用截至最后记账日的数据。"""
        import pandas as pd

        from quant.ops import report
        from quant.paper import daily, ledger
        from quant.risk import metrics as risk_metrics

        try:
            config = ledger.load_config(name)
            entries = ledger.read_journal(name)
        except ledger.LedgerError as exc:
            _fail(str(exc))
        if not entries:
            console.print("账户还没有处理过任何交易日。")
            return
        last = entries[-1]
        day = pd.Timestamp(last["date"])
        market = daily.load_market(name, day)
        snapshot = risk_metrics.snapshot(
            last["record"]["positions"], last["record"]["equity"], last["record"]["nav"],
            last["state"].get("risk_state"), market, config.build_universe(), day,
            config.build_overlay(),
        )  # fmt: skip
        table = Table(title=f"{name} 的风险（截至 {last['date']} 收盘）")
        table.add_column("项目")
        table.add_column("当前")
        for key, value in report.risk_lines(snapshot, daily.names_lookup()):
            table.add_row(key, value)
        console.print(table)

    @app.command("execution-stats")
    def execution_stats(name: str = typer.Argument(..., help="账户名")) -> None:
        """汇总历史成交的质量：成交率、相对开盘价的滑点、费率，并与成本假设对照。"""
        import pandas as pd

        from quant.execution import fills as fills_module
        from quant.paper import ledger

        entries = ledger.read_journal(name)
        costs = ledger.load_config(name).build_costs()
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


def _log_run(entry: dict) -> None:
    """每次执行每日流程都在 logs/runs.jsonl 留一行：哪天、各账户怎样、退出码。"""
    import json
    from datetime import datetime

    from quant import paths

    target = paths.logs_dir() / "runs.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    line = {"time": datetime.now().isoformat(timespec="seconds"), **entry}
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")
