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
        protocol: str = typer.Option(
            None, "--protocol", help="研究规程路径，默认 config/research.toml（ETF 规程）"
        ),
    ) -> None:
        """跑完整的研究流程（设计期选参、验证期检验、敏感性分析）并生成 HTML 报告。"""
        from pathlib import Path

        from quant.research.study import run_study

        if unseal_holdout and not (note or "").strip():
            raise typer.BadParameter("解除封存期时请用 --note 写明原因")
        protocol_path = Path(protocol) if protocol else None
        folder = run_study(unseal_holdout, note, protocol_path=protocol_path)
        console.print(f"研究报告：{folder / 'report.html'}", highlight=False)

    @app.command("backtest")
    def backtest(
        lookback: int = typer.Option(None, help="动量回看的交易日数（rotation 策略）"),
        top_k: int = typer.Option(None, help="持有只数（rotation 策略，默认 1）"),
        start: str = typer.Option(None, help="起始日期，默认设计期起点"),
        end: str = typer.Option(None, help="结束日期，默认验证期终点"),
        frequency: str = typer.Option(None, help="调仓频率，写法见 quant schedule --help"),
        strategy: str = typer.Option("rotation", help="策略类型，见 quant strategies"),
        param: list[str] = typer.Option(
            None, "--param", "-P", help="策略的其他参数，键=值，可重复"
        ),
        risk: list[str] = typer.Option(
            None,
            "--risk",
            "-R",
            help="风险覆盖层的规则，例如 vol_target=0.12，可重复；不写则不启用",
        ),
        cash: float = typer.Option(None, help="初始资金，默认取研究规程里的值"),
        unseal: bool = typer.Option(False, "--unseal", help="允许结束日期落在封存期内"),
        note: str = typer.Option("", help="记入试验日志的说明"),
        protocol: str = typer.Option(
            None, "--protocol", help="研究规程路径，默认 config/research.toml（ETF 规程）"
        ),
    ) -> None:
        """单独跑一次回测。每次运行都会记入试验日志。"""
        from pathlib import Path

        import pandas as pd

        from quant.config import load_costs, load_universe
        from quant.market import MarketData
        from quant.ops import params as params_module
        from quant.research import protocol as rp
        from quant.risk import overlay as risk_overlay
        from quant.strategy import etf_rotation as strategies

        universe, costs = load_universe(), load_costs()
        protocol_path = Path(protocol) if protocol else None
        protocol = rp.load_protocol(protocol_path)
        first = pd.Timestamp(parse_day(start) or protocol.period("design")[0])
        last = pd.Timestamp(parse_day(end) or protocol.period("validation")[1])
        try:
            protocol.check_sealed(last, unseal, note)
        except (rp.HoldoutSealed, ValueError) as exc:
            console.print(f"[red]{exc}[/red]", highlight=False)
            raise typer.Exit(code=1) from None
        market = MarketData.load(universe, until=last)
        try:
            params = params_module.strategy_spec(strategy, lookback, top_k, frequency, param)
            missing = strategies.required(params)
            if missing:
                raise ValueError(
                    f"{strategy} 策略要写明 {'、'.join(missing)}（例如 -P {missing[0]}=…）"
                )
            # 记进试验日志的是整理之后的参数：写法不同、意思相同的试验看得出是同一个
            params = strategies.normalise(universe.symbols, params)
            described = strategies.build(universe.symbols, params).summary()
            rules: dict = {}
            for path, raw in params_module.pairs(risk):
                params_module.assign(rules, path, raw)
            overlay = risk_overlay.from_dict(rules)
        except (ValueError, TypeError) as exc:
            console.print(f"[red]{exc}[/red]", highlight=False)
            raise typer.Exit(code=1) from None
        result, summary = rp.run_trial(
            market, universe, costs, protocol, params, first, last,
            label="单次回测", cash=cash, unseal=unseal, note=note, overlay=overlay,
        )  # fmt: skip
        if overlay.active:
            described += "；风控：" + "；".join(overlay.describe())
        table = Table(title=f"{first:%Y-%m-%d} 至 {last:%Y-%m-%d}，{described}")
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

    @app.command("strategies")
    def list_strategies() -> None:
        """列出可用的策略类型、参数和默认值。"""
        from quant.strategy import etf_rotation as strategies

        for kind, cls in strategies.TYPES.items():
            table = Table(title=f"{kind}：{cls.title}")
            for column in ("参数", "默认值", "说明"):
                table.add_column(column)
            for name, (default, text) in cls.PARAMS.items():
                table.add_row(name, "（必填）" if name == "weights" else str(default), text)
            console.print(table)
        console.print(
            "用法：quant account-create NAME --strategy rotation --lookback 20 --top-k 2 "
            "-P weighting=inverse_vol -P trend_ma=60",
            highlight=False,
        )

    @app.command("schedule")
    def show_schedule(
        frequency: str = typer.Option(..., help="调仓频率"),
        start: str = typer.Option(None, "--from", help="起始日期，默认今天"),
        end: str = typer.Option(None, "--to", help="结束日期，默认起始日之后 60 天"),
    ) -> None:
        """列出一段时间里的信号日和对应的执行日，改频率之前先看一眼。

        频率的写法：daily；weekly；weekly:1 到 weekly:5（每周不晚于星期几的最后一个交易日）；
        biweekly；monthly；monthly:N（每月第 N 个交易日）；quarterly；every:N（每 N 个交易日）。
        交易日历只排到交易所已经公布的那一年年底，超出的部分不列，并且会说明。
        """
        from datetime import date, timedelta

        import pandas as pd

        from quant.data import calendar
        from quant.strategy import schedule

        first = parse_day(start) or date.today()
        last = parse_day(end) or first + timedelta(days=60)
        try:
            parsed = schedule.parse(frequency)
            found = schedule.preview(frequency, pd.Timestamp(first), pd.Timestamp(last))
        except (ValueError, calendar.CalendarError) as exc:
            console.print(f"[red]{exc}[/red]", highlight=False)
            raise typer.Exit(code=1) from None
        days = found.days
        table = Table(
            title=f"{frequency}（{parsed.describe()}），{first} 至 {last}，共 {len(days)} 个信号日"
        )
        for column in ("信号日（收盘后出信号）", "星期", "执行日（开盘执行）"):
            table.add_column(column)
        for day in days:
            try:
                trade = f"{calendar.next_trading_day(day.date()):%Y-%m-%d}"
            except calendar.CalendarError:
                trade = "超出交易日历"
            table.add_row(f"{day:%Y-%m-%d}", "一二三四五六日"[day.weekday()], trade)
        console.print(table)
        for day in found.undecided:
            console.print(
                f"[yellow]{day:%Y-%m-%d} 是不是信号日现在定不了：要等之后的开市安排公布（更新交易日历）[/yellow]",
                highlight=False,
            )
        if found.cut:
            console.print(
                f"[yellow]交易日历只排到 {found.known_until:%Y-%m-%d}，这之后的没有列出，"
                "不代表没有信号日[/yellow]",
                highlight=False,
            )

    @app.command("factor-ic")
    def factor_ic(
        factor_name: str = typer.Argument(..., help="因子名称（目前支持示例因子 demo）"),
        period: int = typer.Option(5, help="持有期（交易日数）"),
        quantiles: int = typer.Option(5, help="分层数"),
    ) -> None:
        """计算因子的 IC / ICIR / 分层收益。

        时序约束：T 日因子，T+1 到 T+N 收益（避免未来函数）。

        输出落在 reports/factor_ic_<因子名>.html。
        """
        import pandas as pd

        from quant.research import factors

        # 目前只提供示例因子用于演示
        if factor_name != "demo":
            console.print(
                "[red]目前只支持 demo 因子，用于演示。接入真实因子请等待后续开发。[/red]",
                highlight=False,
            )
            raise typer.Exit(code=1)

        # 生成示例数据
        console.print("[dim]使用示例因子运行...[/dim]")
        import numpy as np

        np.random.seed(42)
        dates = pd.bdate_range("2024-01-01", periods=60)
        symbols = [f"S{i:02d}" for i in range(20)]

        # 构造随机价格
        base_prices = np.linspace(10, 100, 20)
        returns = np.random.randn(60, 20) * 0.02
        prices_array = base_prices * np.cumprod(1 + returns, axis=0)
        prices = pd.DataFrame(prices_array, index=dates, columns=symbols)

        # 构造示例因子（与未来收益有一定相关性）
        factor_values = []
        for i, _date in enumerate(dates):
            if i + period + 1 < len(dates):
                future_ret = prices.iloc[i + period + 1] / prices.iloc[i + 1] - 1
                # 因子值 = 未来收益 + 噪声
                f = future_ret.values + np.random.randn(20) * 0.05
            else:
                f = np.random.randn(20)
            factor_values.append(f)

        index = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])
        factor = pd.Series(np.array(factor_values).flatten(), index=index)

        # 计算 IC / ICIR / 分层收益
        ic_series = factors.calculate_ic(factor, prices, period=period)
        icir = factors.calculate_icir(ic_series)
        quantile_returns = factors.calculate_quantile_returns(
            factor, prices, quantiles=quantiles, period=period
        )

        # 输出结果
        table = Table(title=f"因子检验：{factor_name}（持有期={period}，分层数={quantiles}）")
        table.add_column("指标")
        table.add_column("数值", justify="right")

        ic_valid = ic_series.dropna()
        rows = [
            ("有效 IC 天数", str(len(ic_valid))),
            ("IC 均值", f"{ic_valid.mean():.4f}" if len(ic_valid) > 0 else "N/A"),
            ("IC 标准差", f"{ic_valid.std():.4f}" if len(ic_valid) > 0 else "N/A"),
            ("ICIR", f"{icir:.4f}" if not pd.isna(icir) else "N/A"),
            ("IC > 0 比例", f"{(ic_valid > 0).mean():.1%}" if len(ic_valid) > 0 else "N/A"),
        ]
        for name, value in rows:
            table.add_row(name, value)
        console.print(table)

        # 分层收益
        if len(quantile_returns) > 0:
            qr_table = Table(title="分层平均收益")
            qr_table.add_column("分层")
            qr_table.add_column("平均收益", justify="right")
            for col in quantile_returns.columns:
                if col != "long_short":
                    avg = quantile_returns[col].mean()
                    qr_table.add_row(col, f"{avg:.4f}" if not pd.isna(avg) else "N/A")
            ls_avg = quantile_returns["long_short"].mean()
            qr_table.add_row("多空 (Top-Bottom)", f"{ls_avg:.4f}" if not pd.isna(ls_avg) else "N/A")
            console.print(qr_table)

        # 保存报告
        from quant import paths

        report_dir = paths.project_root() / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = report_dir / f"factor_ic_{factor_name}.html"

        html_content = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>因子检验：{factor_name}</title>
    <style>
        body {{ font-family: sans-serif; margin: 2em; }}
        table {{ border-collapse: collapse; margin: 1em 0; }}
        th, td {{ border: 1px solid #ccc; padding: 0.5em 1em; text-align: left; }}
        th {{ background: #f0f0f0; }}
    </style>
</head>
<body>
    <h1>因子检验报告：{factor_name}</h1>
    <p>持有期：{period} 交易日，分层数：{quantiles}</p>
    <h2>IC 统计</h2>
    <ul>
        <li>有效 IC 天数：{len(ic_valid)}</li>
        <li>IC 均值：{ic_valid.mean():.4f}</li>
        <li>IC 标准差：{ic_valid.std():.4f}</li>
        <li>ICIR：{icir:.4f}</li>
        <li>IC > 0 比例：{(ic_valid > 0).mean():.1%}</li>
    </ul>
    <h2>分层平均收益</h2>
    <table>
        <tr><th>分层</th><th>平均收益</th></tr>
"""
        for col in quantile_returns.columns:
            avg = quantile_returns[col].mean()
            html_content += f"        <tr><td>{col}</td><td>{avg:.4f}</td></tr>\n"
        html_content += """    </table>
    <p><em>注意：这是示例因子的结果，仅供演示。真实因子检验需要接入实际因子数据。</em></p>
</body>
</html>
"""
        report_path.write_text(html_content, encoding="utf-8")
        console.print(f"报告已保存：{report_path}", highlight=False)
