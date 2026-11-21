"""研究与回测相关的命令。"""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from quant.ops.commands_data import parse_day

console = Console()


def register(app: typer.Typer) -> None:
    @app.command("study")
    def study(
        unseal_holdout: bool = typer.Option(
            False, "--unseal-holdout", help="解除封存期。只应在策略定稿后做一次，会记入试验日志"
        ),
        note: str = typer.Option("", help="记入试验日志的说明"),
    ) -> None:
        """跑完整的研究流程（设计期选参、验证期检验、敏感性分析）并生成 HTML 报告。"""
        from quant.research.study import run_study

        if unseal_holdout and not note:
            raise typer.BadParameter("解除封存期时请用 --note 写明原因")
        folder = run_study(unseal_holdout, note)
        console.print(f"研究报告：{folder / 'report.html'}", highlight=False)

    @app.command("backtest")
    def backtest(
        lookback: int = typer.Option(..., help="动量回看的交易日数"),
        top_k: int = typer.Option(1, help="持有只数"),
        start: str = typer.Option(None, help="起始日期，默认设计期起点"),
        end: str = typer.Option(None, help="结束日期，默认验证期终点"),
        frequency: str = typer.Option("weekly", help="weekly 或 monthly"),
        cash: float = typer.Option(None, help="初始资金，默认取研究规程里的值"),
        unseal: bool = typer.Option(False, "--unseal", help="允许结束日期落在封存期内"),
        note: str = typer.Option("", help="记入试验日志的说明"),
    ) -> None:
        """单独跑一次回测。每次运行都会记入试验日志。"""
        import pandas as pd

        from quant.config import load_costs, load_universe
        from quant.market import MarketData
        from quant.research import protocol as rp

        universe, costs, protocol = load_universe(), load_costs(), rp.load_protocol()
        first = pd.Timestamp(parse_day(start) or protocol.period("design")[0])
        last = pd.Timestamp(parse_day(end) or protocol.period("validation")[1])
        try:
            protocol.check_sealed(last, unseal)
        except rp.HoldoutSealed as exc:
            console.print(f"[red]{exc}[/red]", highlight=False)
            raise typer.Exit(code=1) from None
        market = MarketData.load(universe, until=last)
        params = {"lookback": lookback, "top_k": top_k, "frequency": frequency}
        result, summary = rp.run_trial(
            market, universe, costs, protocol, params, first, last,
            label="单次回测", cash=cash, unseal=unseal, note=note,
        )  # fmt: skip
        table = Table(
            title=f"{first:%Y-%m-%d} 至 {last:%Y-%m-%d}，回看 {lookback} 日，持有 {top_k} 只"
        )
        table.add_column("指标")
        table.add_column("数值", justify="right")
        rows = [
            ("年化收益", f"{summary['annual_return']:.2%}"),
            ("年化波动", f"{summary['annual_volatility']:.2%}"),
            ("夏普比率（未扣无风险利率）", f"{summary['sharpe']:.2f}"),
            ("最大回撤", f"{summary['max_drawdown']:.2%}"),
            ("年换手", f"{summary['annual_turnover']:.1f} 倍"),
            ("每年费用占资产", f"{summary['fees_per_year_pct']:.2%}"),
            ("成交笔数", str(summary["trades"])),
            ("期末总资产", f"{summary['final_equity']:,.2f}"),
        ]
        for name, value in rows:
            table.add_row(name, value)
        console.print(table)
