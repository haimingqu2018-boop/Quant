"""数据相关的命令：更新、校验。"""

from __future__ import annotations

from datetime import date, datetime

import typer
from rich.console import Console
from rich.table import Table

console = Console()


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
            ok = adjudicate.revoke(day, symbol, field, reason=reason)
            if ok:
                console.print(f"[green]已撤销裁决[/green]：{symbol} {day} {field}")
            else:
                console.print(f"[yellow]没有找到生效的裁决：{symbol} {day} {field}[/yellow]")
        else:
            adj = adjudicate.adjudicate(day, symbol, field, value, reason=reason)
            console.print(
                f"[green]已记录裁决[/green]：{adj.key} → {adj.value}（{adj.reason}）"
            )

    @app.command("data-adjudications")
    def data_adjudications(
        all_records: bool = typer.Option(False, "--all", help="显示全部（包括已撤销的）"),
    ) -> None:
        """列出人工裁决记录（默认只显示生效的）。"""
        from quant.data import adjudicate

        records = adjudicate.read_adjudications()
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
