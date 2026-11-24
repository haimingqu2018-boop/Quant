"""命令行入口。所有流程都从这里进，便于手动执行和定时调度。"""

from __future__ import annotations

from datetime import date, datetime

import typer
from rich.console import Console
from rich.table import Table

from quant import paths
from quant.data.symbols import Symbol

app = typer.Typer(no_args_is_help=True)
console = Console()


@app.callback()
def main() -> None:
    """A 股中低频量化：研究、回测、模拟盘。"""


@app.command("probe-sources")
def probe_sources(
    group: list[str] = typer.Option(
        None, "--group", "-g", help="只测指定分组：baostock、akshare、http、optional"
    ),
    timeout: float = typer.Option(90.0, help="单项超时秒数"),
) -> None:
    """逐个调用各免费数据源，报告是否可用。结果同时存到 logs/probe/。"""
    from quant.data import probe

    unknown = [g for g in group or [] if g not in probe.GROUPS]
    if unknown:
        raise typer.BadParameter(f"未知分组：{unknown}，可选：{list(probe.GROUPS)}")

    def show(r: probe.ProbeResult) -> None:
        mark = "[green]可用[/green]" if r.ok else "[red]失败[/red]"
        span = f"{r.first}~{r.last}" if r.first else ""
        rows = f"{r.rows}行" if r.rows is not None else ""
        console.print(
            f"{mark} {r.via:<9} {r.source} | {r.dataset} | {r.target} | "
            f"{rows} {span} {r.seconds}s {r.note}",
            highlight=False,
        )

    results = probe.run_all(group or None, timeout=timeout, on_result=show)
    path = probe.save(results, paths.logs_dir() / "probe")

    table = Table(title="按调用途径汇总")
    for column in ("途径", "可用", "总数"):
        table.add_column(column)
    for via in dict.fromkeys(r.via for r in results):
        subset = [r for r in results if r.via == via]
        table.add_row(via, str(sum(r.ok for r in subset)), str(len(subset)))
    console.print(table)
    console.print(f"明细已保存：{path}")


def _parse_day(text: str | None) -> date | None:
    if text is None:
        return None
    try:
        return datetime.strptime(text.replace("-", ""), "%Y%m%d").date()
    except ValueError:
        raise typer.BadParameter(f"日期写成 2026-11-20 或 20261120：{text!r}") from None


def _resolve(code: str, kind: str | None) -> tuple[Symbol, str]:
    from quant.data.schema import KINDS

    try:
        symbol = Symbol.parse(code)
        resolved = kind or symbol.kind
    except ValueError as exc:
        raise typer.BadParameter(f"{exc}；指数请加 --kind index") from None
    if resolved not in KINDS:
        raise typer.BadParameter(f"--kind 只能是 {list(KINDS)}")
    return symbol, resolved


@app.command("fetch-tdx-package")
def fetch_tdx_package() -> None:
    """下载通达信官网的日线完整包（约 550 MB），用于历史回填和全量核对。"""
    from quant.data.sources import tdx_package

    path = tdx_package.download()
    console.print(f"日线包：{path}（{path.stat().st_size / 1e6:.0f} MB）")


@app.command("fetch-daily")
def fetch_daily(
    code: str = typer.Argument(..., help="证券代码，例如 510300.SH"),
    source: list[str] = typer.Option(
        None, "--source", "-s", help="数据源，可重复指定；默认全部：tdx、sina、tencent、baostock"
    ),
    kind: str = typer.Option(None, help="品种：stock、fund、cbond、index；默认按代码段判断"),
    start: str = typer.Option(None, help="起始日期"),
    end: str = typer.Option(None, help="结束日期"),
) -> None:
    """从各数据源拉取未复权日线，写入 Parquet，再用 DuckDB 查出来核对。"""
    from quant.data import compare, store
    from quant.data.schema import quality_summary
    from quant.data.sources import DAILY_SOURCES

    symbol, resolved = _resolve(code, kind)
    names = source or list(DAILY_SOURCES)
    unknown = [n for n in names if n not in DAILY_SOURCES]
    if unknown:
        raise typer.BadParameter(f"未知数据源：{unknown}，可选：{list(DAILY_SOURCES)}")
    first, last = _parse_day(start), _parse_day(end)

    frames = {}
    for name in names:
        try:
            frame = DAILY_SOURCES[name](symbol, resolved, first, last)
            path = store.write_daily(frame, name, str(symbol))
            frames[name] = frame
            console.print(f"[green]已写入[/green] {name:<9} {len(frame)} 行 -> {path}")
        except Exception as exc:  # noqa: BLE001 单个来源失败不影响其余来源
            console.print(
                f"[red]失败[/red]   {name:<9} {type(exc).__name__}: {exc}", highlight=False
            )
    if not frames:
        raise typer.Exit(code=1)

    summary = store.summarize_daily(str(symbol))
    table = Table(title=f"{symbol}（{resolved}）已落盘数据，由 DuckDB 从 Parquet 查出")
    for column in ("来源", "行数", "最早", "最新", "最新收盘", "最新成交量", "存疑行"):
        table.add_column(column)
    for row in summary.itertuples():
        issues = {
            k: v for k, v in quality_summary(store.read_daily(str(symbol), row.source)).items() if v
        }
        table.add_row(
            row.source, str(row.rows), str(row.first_date)[:10], str(row.last_date)[:10],
            f"{row.last_close:g}", f"{row.last_volume:,.0f}",
            "、".join(f"{k} {v}" for k, v in issues.items()) or "0",
        )  # fmt: skip
    console.print(table)

    if len(frames) < 2:
        return
    reference = next(iter(frames))
    table = Table(title=f"交叉核对（基准：{reference}，只比较日期重叠的区间）")
    for column in ("对比来源", "共同交易日", "仅基准有", "仅对方有", "价格不一致", "最大价差",
                   "成交量不一致", "首个不一致日"):  # fmt: skip
        table.add_column(column)
    consistent = True
    for r in compare.compare_all(frames, reference):
        consistent &= r.consistent and r.only_reference == 0 and r.only_other == 0
        table.add_row(
            r.other, str(r.common_days), str(r.only_reference), str(r.only_other),
            str(r.price_mismatch_days), f"{r.max_price_diff:.4f}",
            str(r.volume_mismatch_days), r.first_mismatch or "-",
        )  # fmt: skip
    console.print(table)
    if not consistent:
        console.print(
            "[yellow]各来源之间有差异。原始层照实保存；用于回测前要按多数来源裁决。[/yellow]"
        )


@app.command("web")
def web(
    host: str = typer.Option("127.0.0.1", help="监听地址"),
    port: int = typer.Option(8000, help="监听端口"),
    no_browser: bool = typer.Option(False, "--no-browser", help="不自动打开浏览器"),
) -> None:
    """启动 Web 控制面板。"""
    import uvicorn

    console.print(f"[bold]量化控制面板[/bold] http://{host}:{port}")
    if not no_browser:
        import threading
        import webbrowser

        threading.Timer(1.0, lambda: webbrowser.open(f"http://{host}:{port}")).start()
    uvicorn.run("quant.web.main:create_app", host=host, port=port, factory=True)


def _register_commands() -> None:
    from quant.ops import (
        commands_account,
        commands_control,
        commands_dashboard,
        commands_data,
        commands_inference,
        commands_live,
        commands_observability,
        commands_research,
    )

    commands_data.register(app)
    commands_research.register(app)
    commands_inference.register(app)
    commands_account.register(app)
    commands_control.register(app)
    commands_live.register(app)
    commands_observability.register(app)
    commands_dashboard.register(app)


_register_commands()

if __name__ == "__main__":
    app()
