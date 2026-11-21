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
