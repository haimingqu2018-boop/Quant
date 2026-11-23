"""多重检验与回测可信度：`quant inference`。

这一条命令把 `quant study` 报告里「这个结论有多可信」那一节单独跑一遍：
输入只有网格收益矩阵（`research/grid_returns_*.parquet`）与事先写定的推断设定，
输出 markdown 报告 + 原始数字 JSON。同一份输入必须给同一串数字，所以报告里不重复实现任何公式。
"""

from __future__ import annotations

import pandas as pd
import typer
from rich.console import Console
from rich.table import Table

from quant.ops.commands_data import parse_day

console = Console()


def register(app: typer.Typer) -> None:
    @app.command("inference")
    def inference(
        grid: str = typer.Option(
            None,
            "--grid",
            "-g",
            help="网格标签或文件路径，例如 design 或 research/grid_returns_design.parquet",
        ),
        chosen: str = typer.Option(
            None,
            "--chosen",
            "-C",
            help="选定配置，例如 lookback=20/top_k=2；不写则跳过单条序列的那两项",
        ),
        start: str = typer.Option(None, "--start", help="起始日期，默认用矩阵自己的起点"),
        end: str = typer.Option(None, "--end", help="结束日期，默认用矩阵自己的终点"),
        list_grids: bool = typer.Option(False, "--list", help="列出已有的网格矩阵"),
        unseal: bool = typer.Option(False, "--unseal", help="允许结束日期落在封存期内"),
        note: str = typer.Option("", help="解除封存期时必填的理由，写进试验日志"),
    ) -> None:
        """对参数网格做全套多重检验：PSR/DSR/PBO/平稳自助/滚动再选参/White RC。"""
        import json
        import math
        from datetime import datetime

        from quant import paths
        from quant.config import load_universe
        from quant.research import grid_store
        from quant.research import inference as inf
        from quant.research import inference_report as ir
        from quant.research import protocol as rp

        try:
            available = grid_store.list_grids()
        except OSError as exc:
            console.print(f"[red]{exc}[/red]", highlight=False)
            raise typer.Exit(code=1) from None
        if list_grids:
            table = Table(title="已有的网格收益矩阵")
            for column in ("标签", "列数", "行数", "时段", "代码版本"):
                table.add_column(column)
            for label in available:
                try:
                    meta = grid_store.read_meta(grid_store.grid_path(label))
                except OSError:
                    meta = {}
                table.add_row(label, str(meta.get("N", "?")), str(meta.get("T", "?")),
                              f"{meta.get('start', '?')} ~ {meta.get('end', '?')}",
                              str(meta.get("code", "?")))  # fmt: skip
            console.print(table)
            if not available:
                console.print(
                    "还没有存过。跑一次 quant study，它会把设计期、验证期的逐日收益落盘。"
                )
            raise typer.Exit(code=0) from None
        if not grid:
            console.print(
                "[red]要用 --grid 指定一份网格矩阵（quant inference --list 看有哪些）[/red]"
            )
            raise typer.Exit(code=1) from None

        try:
            matrix = grid_store.load(grid)
        except (grid_store.GridError, KeyError) as exc:
            console.print(f"[red]{exc}[/red]", highlight=False)
            console.print("已有的网格标签：", ", ".join(grid_store.list_grids()) or "（无）")
            raise typer.Exit(code=1) from None

        label = str(grid)
        first = pd.Timestamp(parse_day(start)) if start else matrix.index.min()
        last = pd.Timestamp(parse_day(end)) if end else matrix.index.max()
        if last < first:
            console.print("[red]结束日期早于起始日期[/red]")
            raise typer.Exit(code=1) from None
        matrix = matrix[(matrix.index >= first) & (matrix.index <= last)]
        if matrix.shape[0] < 60:
            console.print(
                f"[red]矩阵里 {first:%Y-%m-%d} 至 {last:%Y-%m-%d} 只有 {matrix.shape[0]} 天，"
                "不到 60 个交易日，推断做不了（PBO 要对半切、自助法要够长的块）[/red]"
            )
            raise typer.Exit(code=1) from None

        protocol = rp.load_protocol()
        try:
            protocol.check_sealed(last, unseal, note)
        except (rp.HoldoutSealed, ValueError) as exc:
            console.print(f"[red]{exc}[/red]", highlight=False)
            raise typer.Exit(code=1) from None
        if protocol.inference is None:
            console.print(
                "[red]config/research.toml 里没有 [inference] 段：推断的基准、切法、窗长必须由看到结果之前的人写定，"
                "程序不接受临时口头设定[/red]"
            )
            raise typer.Exit(code=1) from None
        settings = protocol.inference

        universe = load_universe()
        # 没有解除封存时连数据都不读进来，基准也就无从碰到封存期
        from quant.market import MarketData

        market = MarketData.load(universe, until=last)
        try:
            bench = settings.benchmark_returns(market, universe, first, last)
        except (ValueError, KeyError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from None

        names = list(matrix.columns)
        key: str | None = None
        if chosen:
            try:
                key = grid_store.match(names, chosen)
            except KeyError as exc:
                console.print(f"[red]{exc}[/red]")
                raise typer.Exit(code=1) from None

        trials = rp.read_trials()
        in_span = [t for t in trials if t.get("start") <= f"{last:%Y-%m-%d}"
                   and (not start or t.get("end") >= f"{first:%Y-%m-%d}")]  # fmt: skip
        if last >= protocol.holdout_start:
            # 到这儿必然同时给了 --unseal 和 --note（check_sealed 拦在前面）。
            # 只在真读到封存数据时记这一条：带着 --unseal 跑设计期不该在日志里冒充「看过封存期」。
            rp.log_trial({"label": "多重检验", "start": f"{first:%Y-%m-%d}", "end": f"{last:%Y-%m-%d}",
                          "holdout": True, "note": note, "grid": label, "chosen": key,
                          "params": None, "metrics": None})  # fmt: skip

        # 计算 sr_floor：选定配置的年化夏普 × min_ratio_vs_design ÷ √244
        # 口径与 quant study 完全一致（inference_report.compute_sr_floor）
        sr_floor = 0.0
        if key is not None:
            # 从矩阵里取出选定配置的年化夏普
            col = matrix[key].to_numpy(float)
            if len(col) > 1:
                mom = inf.moments(col)
                sharpe_annual = mom["SR"] * math.sqrt(244)
                sr_floor = ir.compute_sr_floor(sharpe_annual, protocol.min_sharpe_ratio_vs_design)

        result = ir.analyse(
            matrix, chosen=key, bench=bench, n_trials_total=len(trials), sr_floor=sr_floor,
            pbo_splits=list(settings.pbo_S), walk_W=settings.walk_W, walk_H=settings.walk_H,
            bootstrap_B=settings.bootstrap_B, seed=settings.seed, grid_label=label,
        )  # fmt: skip

        folder = paths.runs_dir() / f"inference_{datetime.now():%Y%m%d_%H%M%S}"
        folder.mkdir(parents=True, exist_ok=True)
        markdown = ir.render_markdown(result)
        header = (
            f"# 回测可信度推断\n\n"
            f"生成于 {datetime.now():%Y-%m-%d %H:%M}，代码版本 {rp.code_version()}。\n\n"
            f"**输入矩阵**：{label}（{matrix.shape[0]} 天 × {matrix.shape[1]} 个配置），"
            f"时段 {first:%Y-%m-%d} ~ {last:%Y-%m-%d}。\n\n"
            f"**基准**：{settings.benchmark}，推断设定来自 config/research.toml 的 [inference]。\n\n"
            f"**试验日志**：`research/trials.jsonl` 共 {len(trials)} 条，"
            f"与本次时段有交集的 {len(in_span)} 条。\n\n"
            f"**口径自检**：\n"
            f"- `n_trials_total` = {len(trials)}（全部试验日志，不按本次时段过滤）\n"
            f"- `sr_floor` = {sr_floor:.6f}（每期；选定配置年化夏普 × {protocol.min_sharpe_ratio_vs_design} ÷ √244）\n"
            f"- 与 `quant study` 给出相同数字的唯一合法原因是：试验日志又长了，或矩阵换了。\n\n"
        )
        (folder / "report.md").write_text(header + markdown, encoding="utf-8")
        (folder / "numbers.json").write_text(
            json.dumps({"header_meta": _matrix_meta(label), "result": json.loads(ir.to_json(result))},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )  # fmt: skip
        (folder / "grid_used.csv").write_text(matrix.to_csv(), encoding="utf-8-sig")

        summary = Table(title="这个结论有多可信：摘要")
        summary.add_column("项目")
        summary.add_column("状态")
        summary.add_column("关键数字")
        for block in result["blocks"]:
            summary.add_row(block.title, block.status, _headline(block))
        console.print(summary)
        console.print(f"推断报告：{folder / 'report.md'}", highlight=False)


def _headline(block) -> str:
    """摘要里给一行最要紧的数字；数据不足的项目直接把原因摊开。"""
    if not block.usable:
        return (block.rows[0][1] if block.rows else "未知")[:80]
    wanted = ("PSR", "DSR", "PBO", "RC 的 p 值", "样本外拼接后")
    for name, value in block.rows:
        if any(name.startswith(w) or w in name for w in wanted):
            return f"{name}：{value}"[:110]
    return (block.rows[0][1] if block.rows else "-")[:110]


def _matrix_meta(label: str) -> dict:
    from quant.research import grid_store

    try:
        return grid_store.read_meta(grid_store.grid_path(label))
    except (OSError, ValueError):
        return {}


def pd_timestamp(day):
    import pandas as pd

    return pd.Timestamp(day)
