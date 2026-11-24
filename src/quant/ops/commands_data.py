"""数据相关的命令：更新、校验。"""

from __future__ import annotations

from datetime import date, datetime

import typer
from rich.console import Console
from rich.table import Table

console = Console()


def _fail(message: str) -> None:
    console.print(f"[red]{message}[/red]", highlight=False)
    raise typer.Exit(code=1)


def parse_day(text: str | None) -> date | None:
    if text is None:
        return None
    try:
        return datetime.strptime(text.replace("-", ""), "%Y%m%d").date()
    except ValueError:
        raise typer.BadParameter(f"日期写成 2026-11-20 或 20261120：{text!r}") from None


def print_update_report(report) -> None:
    if isinstance(report.calendar, dict):
        c = report.calendar
        console.print(f"交易日历：{c['days']} 天，{c['first']} 至 {c['last']}", highlight=False)
    if report.package:
        console.print(f"通达信日线包：{report.package}", highlight=False)
    table = Table(title="清洗层")
    for column in ("证券", "来源数", "行数", "起止", "已确认", "待查", "除权除息 确认/待查"):
        table.add_column(column)
    for symbol, item in report.curated.items():
        acts = report.actions.get(symbol)
        table.add_row(
            symbol, str(len(item.sources)), str(item.rows), f"{item.first} ~ {item.last}",
            str(item.status_counts.get("ok", 0)), str(item.pending),
            f"{acts['ok']}/{acts['pending']}" if acts else "-",
        )  # fmt: skip
    console.print(table)
    for key, count in report.revisions.items():
        console.print(
            f"[yellow]来源改写了历史数据[/yellow] {key}：{count} 行，旧记录已另存", highlight=False
        )
    for line in report.failures:
        console.print(f"[yellow]未取到[/yellow] {line}", highlight=False)


def _warn_if_already_booked(symbol: str, day: date, extra: str = "") -> None:
    """改历史数据（≤ 某个账户已处理到的最后一天）会让回放核对对不上，显著警告。

    仍然允许写入：现场就是要用它解卡住的账户。规格要求「默认不接受『当天生效』以外的快捷方式」，
    这一条就是那个代价的显式提示。
    """
    from quant.paper import ledger

    stamp = f"{day:%Y-%m-%d}"
    try:
        names = ledger.list_accounts()
    except Exception:  # noqa: BLE001 - 读不到账户不该拦住裁决本身
        return
    booked = []
    for name in names:
        try:
            entries = ledger.read_journal(name)
        except Exception:  # noqa: BLE001 - 日志损坏由 account-verify 去报
            continue
        last = entries[-1]["date"] if entries else None
        if last is not None and stamp <= last:
            booked.append((name, last))
    if not booked:
        return
    who = "、".join(f"{name}（已记到 {last}）" for name, last in booked)
    console.print(
        f"[bold red]警告：{stamp} 已经在账户 {who} 的账本里记过账了。[/bold red]", highlight=False
    )
    console.print(
        "[bold red]这条改动会让这些账户的回放核对（quant account-verify）逐日对不上，"
        '需要逐个执行 quant account-rebase <账户> --reason "…" 重新定基才能继续。[/bold red]',
        highlight=False,
    )


def print_problems(problems, day: date) -> None:
    errors = [p for p in problems if p.level == "error"]
    for problem in problems:
        color = "red" if problem.level == "error" else "yellow"
        console.print(f"[{color}]{problem}[/{color}]", highlight=False)
    if errors:
        console.print(f"[red]{day} 的数据校验未通过，有 {len(errors)} 个错误。[/red]")
    else:
        console.print(f"[green]{day} 的数据校验通过[/green]（{len(problems)} 条提醒）")


def register(app: typer.Typer) -> None:
    @app.command("update-data")
    def update_data(
        no_fetch: bool = typer.Option(
            False, "--no-fetch", help="不联网，只用已有的原始数据重建清洗层"
        ),
        asof: str = typer.Option(None, "--date", help="按哪一天校验，默认今天"),
    ) -> None:
        """更新标的池的全部数据：交易日历、各来源日线、清洗层、除权除息表，然后校验。"""
        from quant.config import load_universe
        from quant.data import update, validate

        universe = load_universe()
        report = update.update_all(universe, fetch=not no_fetch)
        print_update_report(report)
        day = parse_day(asof) or date.today()
        problems = validate.validate(universe, day, None if no_fetch else report.references)
        print_problems(problems, day)
        if validate.has_errors(problems):
            raise typer.Exit(code=1)

    @app.command("validate-data")
    def validate_data(
        asof: str = typer.Option(None, "--date", help="按哪一天校验，默认今天"),
    ) -> None:
        """只校验，不更新。有错误时退出码为 1。"""
        from quant.config import load_universe
        from quant.data import validate

        day = parse_day(asof) or date.today()
        problems = validate.validate(load_universe(), day)
        print_problems(problems, day)
        if validate.has_errors(problems):
            raise typer.Exit(code=1)

    @app.command("data-health")
    def data_health(
        source: str = typer.Option(None, "--source", help="只检查指定数据源"),
    ) -> None:
        """检查数据源健康度：完整度、新鲜度、偏离度。"""
        from quant.config import load_universe
        from quant.data import health

        universe = load_universe()
        symbols = [*universe.symbols, universe.benchmark]
        asof = date.today()
        if source:
            h = health.check_source_health(source, symbols, asof)
            console.print(f"数据源 {source}：")
            console.print(f"  完整度：{h.completeness:.1%}")
            console.print(f"  新鲜度：{h.staleness_days} 天未更新")
            dev_str = f"{h.deviation:.4%}" if h.deviation is not None else "无参考源"
            console.print(f"  偏离度：{dev_str}")
        else:
            report = health.check_all_sources(symbols, asof)
            table = Table(title="数据源健康度")
            for column in ("数据源", "完整度", "新鲜度（天）", "偏离度"):
                table.add_column(column)
            for name, h in report.items():
                color = (
                    "green"
                    if h.completeness >= 0.95
                    else "yellow"
                    if h.completeness >= 0.9
                    else "red"
                )
                dev_str = f"{h.deviation:.4%}" if h.deviation is not None else "—"
                table.add_row(
                    name,
                    f"[{color}]{h.completeness:.1%}[/{color}]",
                    str(h.staleness_days),
                    dev_str,
                )  # fmt: skip
            console.print(table)

    @app.command("data-override")
    def data_override(
        symbol: str = typer.Argument(None, help="证券代码；不带参数时列出当前生效的裁决"),
        day_text: str = typer.Option(
            None, "--date", help="哪天（YYYY-MM-DD 或 YYYYMMDD）；--factor 时是除权日"
        ),
        set_field: list[str] = typer.Option(
            None,
            "--set",
            help="覆盖某天的字段值，写成 close=1.234；字段限 open/high/low/close/volume/amount",
        ),
        as_suspended: bool = typer.Option(
            False, "--as-suspended", help="把这天标记为停牌，不产生 bar"
        ),
        factor: float = typer.Option(
            None, "--factor", help="改这个除权日的折算因子（拆分比例），只影响复权价那条链路"
        ),
        reason: str = typer.Option("", "--reason", help="裁决理由（必填，会写进留痕）"),
        revoke: bool = typer.Option(
            False, "--revoke", help="撤销这条裁决（标记 superseded，不删行）"
        ),
        field: str = typer.Option(
            None, "--field", help="撤销 --set 类裁决时指明是哪个字段；省略时按 --set/--factor 推断"
        ),
    ) -> None:
        """行情/除权数据的人工裁决入口：写入、撤销、列出。改动真正参与计算（读时应用，不动磁盘）。

        \b
        写入：quant data-override 510300.SH --date 2026-11-20 (--factor 0.5 | --as-suspended | --set close=1.234) --reason "…"
        撤销：quant data-override 510300.SH --revoke --date 2026-11-20 [--field close] --reason "…"
        列出：quant data-override（只显示当前生效的）
        """
        from quant.data import overrides

        if symbol is None:
            if revoke:
                _fail("--revoke 要写明证券代码")
            try:
                records = overrides.active_overrides()
            except overrides.OverrideError as exc:
                # 第 9 轮 §8：裁决文件半行/被改坏时，说清"哪个文件第几行、能怎么修"就停住
                _fail(str(exc))
            if not records:
                console.print("没有生效的人工裁决（overrides）")
                return
            table = Table(title="当前生效的人工裁决")
            for column in ("Key", "内容", "理由", "裁决时间"):
                table.add_column(column)
            for record in records:
                table.add_row(
                    record.key, overrides.describe(record), record.reason, record.decided_at
                )
            console.print(table)
            return

        day = parse_day(day_text)
        if day is None:
            _fail("--date 必填（YYYY-MM-DD 或 YYYYMMDD）")
        stamp = f"{day:%Y-%m-%d}"

        def kinds_of_choice() -> list[tuple[str, str | None]]:
            out: list[tuple[str, str | None]] = []
            if as_suspended:
                out.append((overrides.KIND_SUSPENDED, None))
            if factor is not None:
                out.append((overrides.KIND_FACTOR, None))
            for item in set_field or []:
                name = item.split("=", 1)[0].strip()
                out.append((overrides.KIND_FIELD, name))
            return out

        chosen = kinds_of_choice()
        if revoke:
            if reason.strip() == "":
                _fail("--revoke 也要写明 --reason")
            if not chosen and field is not None:
                chosen = [(overrides.KIND_FIELD, field)]
            if not chosen:
                # 没指定 --field/--set 时，把那天这个证券所有生效裁决都撤掉
                try:
                    current = overrides.active_overrides(symbol)
                except overrides.OverrideError as exc:
                    _fail(str(exc))
                chosen = [(r.kind, r.field) for r in current if r.date == stamp]
            if not chosen:
                _fail(f"没有找到生效的裁决：{symbol} {stamp}")
            gone = 0
            for kind, name in chosen:
                try:
                    victim = overrides.revoke_override(day, symbol, kind, reason, field=name)
                except OSError as exc:
                    _fail(
                        f"撤销写不下去：{type(exc).__name__}: {exc}；"
                        f"已有裁决一个字没变（{overrides.overrides_path()}）"
                    )
                if victim is None:
                    console.print(
                        f"[yellow]没有找到生效的裁决：{symbol} {stamp} {name or kind}[/yellow]"
                    )
                    continue
                gone += 1
                console.print(f"[green]已撤销裁决[/green]：{victim.key}")
            if not gone:
                raise typer.Exit(code=1)
            return

        if len(chosen) != 1:
            _fail("--factor / --as-suspended / --set 三者必须且只能给一个")
        kind, name = chosen[0]
        value = None
        if kind == overrides.KIND_FIELD:
            # 字段名不在允许范围时，这里先报错：不能让它走到「已记账」的警告那一步
            if name not in overrides.OVERRIDE_FIELDS:
                _fail(f"--set 只能覆盖 {'、'.join(overrides.OVERRIDE_FIELDS)}，收到 {name!r}")
            if "=" not in set_field[0]:
                _fail(f"--set 写成 字段=数值：{set_field[0]!r}")
            raw = set_field[0].split("=", 1)[1].strip()
            try:
                value = float(raw)
            except ValueError:
                _fail(f"--set 的值不是数字：{raw!r}")
        elif kind == overrides.KIND_FACTOR:
            value = factor
        if reason.strip() == "":
            _fail("--reason 必填：裁决要写明理由，留痕之后人才看得懂")

        _warn_if_already_booked(symbol, day)
        try:
            record = overrides.override(
                day, symbol, kind=kind, field=name, value=value, reason=reason
            )
        except overrides.OverrideError as exc:
            _fail(str(exc))
        except OSError as exc:
            # 第 9 轮 §8：取代旧裁决与写入新裁决是同一次原子替换，写不下去时文件一个字没变，
            # 不会出现"旧的被标成已撤销、新的没进去"那种等于把裁决删掉的半截状态
            _fail(
                f"裁决写不下去：{type(exc).__name__}: {exc}；"
                f"已有裁决一个字没变（{overrides.overrides_path()}）"
            )
        console.print(f"[green]已记录裁决[/green]：{record.key}｜{overrides.describe(record)}")
        console.print(
            "作用点：停牌与 --set 改的是行情帧（撮合、估值、信号都用它）；"
            "--factor 改的是除权事件的折算因子，只进复权价（策略信号），不改未复权价和现金分红入账。",
            highlight=False,
        )
        if kind == overrides.KIND_FIELD:
            # 第 9 轮：--set 改得值、造不出行。清洗层那天整行没有记录时（一个来源都没返回），
            # 裁决写进去也不会有 bar——与其让现场以为"已经改好了"，当场把话说清楚。
            import pandas as pd

            from quant.data import curate

            cleaned = curate.read_curated(symbol, only_ok=False)
            has_row = not cleaned.empty and (cleaned["date"] == pd.Timestamp(day)).any()
            if not has_row:
                console.print(
                    f"[yellow]清洗层里 {record.date} 没有 {symbol} 那一行：--set 只能改已有那一行的字段，"
                    "救不出整行缺失的一天。要么等来源补齐，要么把那天裁决成停牌（--as-suspended）。"
                    "[/yellow]",
                    highlight=False,
                )

    @app.command("data-adjudicate")
    def data_adjudicate(
        symbol: str = typer.Argument(..., help="证券代码"),
        date_str: str = typer.Argument(..., help="日期（YYYY-MM-DD）"),
        field: str = typer.Argument(..., help="字段名（open/high/low/close/volume）"),
        value: float = typer.Argument(..., help="裁决值"),
        reason: str = typer.Option(..., "--reason", help="裁决理由"),
        revoke: bool = typer.Option(False, "--revoke", help="撤销之前的裁决"),
    ) -> None:
        """人工裁决数据：对存疑的数据行给出人工确认值。"""
        from quant.data import adjudicate

        try:
            day = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            raise typer.BadParameter(f"日期写成 YYYY-MM-DD：{date_str!r}") from None

        if revoke:
            try:
                ok = adjudicate.revoke(day, symbol, field, reason=reason)
            except adjudicate.AdjudicationError as exc:
                _fail(str(exc))
            except OSError as exc:
                _fail(
                    f"裁决写不下去：{type(exc).__name__}: {exc}；"
                    f"已有裁决一个字没变（{adjudicate.adjudications_path()}）"
                )
            if ok:
                console.print(f"[green]已撤销裁决[/green]：{symbol} {day} {field}")
            else:
                console.print(f"[yellow]没有找到生效的裁决：{symbol} {day} {field}[/yellow]")
        else:
            try:
                adj = adjudicate.adjudicate(day, symbol, field, value, reason=reason)
            except adjudicate.AdjudicationError as exc:
                _fail(str(exc))
            except OSError as exc:
                # 第 9 轮 §8：取代旧行与写入新行是一次原子替换，失败等于什么都没发生
                _fail(
                    f"裁决写不下去：{type(exc).__name__}: {exc}；"
                    f"已有裁决一个字没变（{adjudicate.adjudications_path()}）"
                )
            console.print(f"[green]已记录裁决[/green]：{adj.key} → {adj.value}（{adj.reason}）")

    @app.command("data-adjudications")
    def data_adjudications(
        all_records: bool = typer.Option(False, "--all", help="显示全部（包括已撤销的）"),
    ) -> None:
        """列出人工裁决记录（默认只显示生效的）。"""
        from quant.data import adjudicate

        try:
            records = adjudicate.read_adjudications()
        except adjudicate.AdjudicationError as exc:
            _fail(str(exc))
        if not all_records:
            records = [r for r in records if r.superseded is None]
        if not records:
            console.print("没有裁决记录")
            return
        table = Table(title="人工裁决记录")
        for column in ("Key", "值", "理由", "裁决时间", "状态"):
            table.add_column(column)
        for a in records:
            status = "生效" if a.superseded is None else f"已撤销（{a.superseded}）"
            table.add_row(a.key, f"{a.value:.4f}", a.reason, a.adjudicated_at, status)
        console.print(table)

    @app.command("data-versions")
    def data_versions(
        run_id: str = typer.Option(None, "--run", help="查看指定运行的数据版本"),
    ) -> None:
        """查看数据版本记录。"""
        from quant.data import versions

        summary = versions.versions_summary(run_id)
        console.print(summary)

    @app.command("etf-nav")
    def etf_nav_info(
        symbol: str = typer.Argument(..., help="ETF 代码"),
    ) -> None:
        """查看 ETF 净值与溢价率信息。"""
        import pandas as pd

        from quant.data import etf_nav

        nav_data = etf_nav.load_nav(symbol)
        if nav_data is None or nav_data.frame.empty:
            console.print(f"[yellow]没有找到 {symbol} 的净值数据[/yellow]")
            return
        latest = nav_data.frame.iloc[-1]
        console.print(f"ETF {symbol} 最新净值信息：")
        console.print(f"  日期：{latest['date']:%Y-%m-%d}")
        if pd.notna(latest["iopv"]):
            console.print(f"  IOPV：{latest['iopv']:.4f}")
        if pd.notna(latest["nav"]):
            console.print(f"  NAV：{latest['nav']:.4f}")
        if pd.notna(latest.get("premium_rate")):
            console.print(f"  溢价率：{latest['premium_rate']:.2%}")
