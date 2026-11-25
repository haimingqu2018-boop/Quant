"""ETF 轮动的完整研究流程：设计期选参 → 验证期检验 → 敏感性分析 →（可选）封存期，一次跑完并生成报告。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from quant import paths
from quant.backtest import metrics
from quant.backtest.runner import BacktestResult
from quant.config import CostModel, Universe, load_costs, load_universe
from quant.market import MarketData
from quant.ops import html as h
from quant.research import protocol as rp

METRIC_HEADERS = [
    "年化收益",
    "年化波动",
    "夏普",
    "最大回撤",
    "卡玛",
    "年换手",
    "年费用占比",
    "成交笔数",
]


def _metric_cells(s: dict) -> list:
    return [
        (h.pct(s.get("annual_return")), s.get("annual_return")),
        h.pct(s.get("annual_volatility")),
        h.num(s.get("sharpe")),
        h.pct(s.get("max_drawdown")),
        h.num(s.get("calmar")),
        h.num(s.get("annual_turnover"), 1) + " 倍",
        h.pct(s.get("fees_per_year_pct")),
        str(s.get("trades", "-")),
    ]


def _series_cells(nav: pd.Series) -> list:
    s = metrics.summarize(nav)
    return [
        (h.pct(s.get("annual_return")), s.get("annual_return")),
        h.pct(s.get("annual_volatility")),
        h.num(s.get("sharpe")),
        h.pct(s.get("max_drawdown")),
        h.num(s.get("calmar")),
        "-", "-", "-",
    ]  # fmt: skip


def _grid_table(market, universe, costs, protocol, span, label, unseal=False, dump=None):
    """跑一遍参数网格。给了 `dump` 就把逐列的每期收益存成 T×N 矩阵，供后面多重推断使用。

    返回 (表格, 列名 → 规范化参数)。列名用的是整理之后的参数，写法不同、意思相同的配置不会分成两列。
    """
    from quant.research import grid_store
    from quant.strategy import etf_rotation as strategies

    rows, columns, params_by_key = [], {}, {}
    for raw in rp.grid(protocol):
        params = strategies.normalise(universe.symbols, raw)
        result, summary = rp.run_trial(
            market, universe, costs, protocol, params, *span, label=label, unseal=unseal
        )
        rows.append({**params, **{k: summary.get(k) for k in rp.KEY_METRICS}})
        if dump:
            key = grid_store.key_of(params)
            columns[key] = grid_store.daily_returns(result.nav)
            params_by_key[key] = params
    if dump:
        grid_store.save(dump, columns, params=params_by_key, span=span, note=label)
    return pd.DataFrame(rows), params_by_key  # fmt: skip


def _grid_only(*args, **kwargs) -> pd.DataFrame:
    return _grid_table(*args, **kwargs)[0]


def _grid_html(table: pd.DataFrame, chosen: dict | None) -> str:
    rows = []
    for row in table.sort_values(["top_k", "lookback"]).to_dict("records"):
        mark = " ← 选定" if chosen and (row["lookback"], row["top_k"]) == (
            chosen["lookback"], chosen["top_k"]) else ""  # fmt: skip
        rows.append(
            [f"持有 {row['top_k']} 只，回看 {row['lookback']} 日{mark}", *_metric_cells(row)]
        )
    return h.table(["参数", *METRIC_HEADERS], rows, color_columns=(1,))


def _yearly_html(navs: dict[str, pd.Series]) -> str:
    yearly = pd.DataFrame({name: metrics.yearly_returns(nav) for name, nav in navs.items()})
    rows = [
        [str(year), *[(h.pct(v), v) for v in values]]
        for year, values in zip(yearly.index, yearly.to_numpy().tolist(), strict=True)
    ]
    return h.table(["年份", *navs], rows, color_columns=tuple(range(1, len(navs) + 1)))


def _holdings_html(result: BacktestResult, universe: Universe, names: dict[str, str]) -> str:
    """各标的被选中的信号次数占比，以及空仓（全部现金）的占比。"""
    weights = result.weights()
    signals = len([r for r in result.records if r.signal is not None])
    if not signals:
        return ""
    rows = []
    for symbol in universe.symbols:
        count = int((weights[symbol] > 0).sum()) if symbol in weights.columns else 0
        rows.append([f"{symbol} {names.get(symbol, '')}", universe.instruments[symbol].asset_class,
                     str(count), h.pct(count / signals, 1)])  # fmt: skip
    empty = int((weights.sum(axis=1) == 0).sum()) if len(weights.columns) else signals
    rows.append(["空仓（全部现金）", "-", str(empty), h.pct(empty / signals, 1)])
    return h.table(["标的", "资产类别", "被选中的信号数", "占比"], rows)


def _confidence_section(market, universe, protocol, chosen, design_row, span) -> dict:
    """报告里「这个结论有多可信」那一节。

    与 `quant inference` 走同一个 `inference_report.analyse`、同一份 `[inference]` 设定、同一张设计期
    网格矩阵，所以两边给出的数字必须逐位相同（tests/test_r4_integration.py 里钉着这条）。
    任何一项准备不齐（没有设定、没有矩阵、日期对不上），这一节仍然出现，内容写「数据不足：原因」。
    """

    from quant.research import grid_store
    from quant.research import inference_report as ir

    settings = protocol.inference
    if settings is None:
        result = ir.unavailable(
            "config/research.toml 里没有 [inference] 段：基准、PBO 切法、滚动窗长都要在看结果之前写定"
        )
        return {"html": ir.render_html(result), "json": ir.to_json(result), "status": "no settings"}
    try:
        matrix = grid_store.load("design")
        key = grid_store.match(list(matrix.columns), chosen)
        bench = settings.benchmark_returns(market, universe, span[0], span[1])
        # 通过标准里的「设计期夏普的一半」是年化值，公式里要的是每期值
        sr_floor = ir.compute_sr_floor(
            float(design_row.get("sharpe") or 0.0), protocol.min_sharpe_ratio_vs_design
        )
        result = ir.analyse(
            matrix[(matrix.index >= span[0]) & (matrix.index <= span[1])], chosen=key, bench=bench,
            n_trials_total=len(rp.read_trials()), sr_floor=sr_floor,
            pbo_splits=list(settings.pbo_S), walk_W=settings.walk_W, walk_H=settings.walk_H,
            bootstrap_B=settings.bootstrap_B, seed=settings.seed, grid_label="design",
        )  # fmt: skip
        return {
            "html": ir.render_html(result),
            "json": ir.to_json(result),
            "status": "ok",
            "summary": result["summary"],
        }
    except (grid_store.GridError, KeyError, ValueError) as exc:
        result = ir.unavailable(str(exc))
        return {"html": ir.render_html(result), "json": ir.to_json(result), "status": str(exc)}


def run_study(unseal_holdout: bool = False, note: str = "", protocol_path: Path | None = None) -> Path:
    universe, costs = load_universe(), load_costs()
    protocol = rp.load_protocol(protocol_path)
    design, validation, holdout = (protocol.period(n) for n in ("design", "validation", "holdout"))
    # 没有解除封存时，连数据都不读进来，任何代码路径都碰不到封存期
    market = MarketData.load(universe, until=holdout[1] if unseal_holdout else validation[1])
    research_span = (design[0], validation[1])
    from quant.data.update import securities

    names = dict(zip(securities()["symbol"], securities()["name"], strict=False))

    # 1. 设计期选参
    design_table, design_keys = _grid_table(
        market, universe, costs, protocol, design, "设计期网格", dump="design"
    )  # fmt: skip
    choice = rp.smoothed_choice(design_table)
    chosen = choice["params"]
    fragile = rp.fragility(design_table, chosen)
    fragile_html = "".join(f'<p class="warn">{h.esc(w)}</p>' for w in fragile)
    design_row = design_table[
        (design_table["lookback"] == chosen["lookback"]) & (design_table["top_k"] == chosen["top_k"])
    ].iloc[0].to_dict()  # fmt: skip

    # 2. 验证期
    validation_result, validation_summary = rp.run_trial(
        market, universe, costs, protocol, chosen, *validation, label="验证期：选定参数"
    )
    validation_refs = rp.benchmarks(market, universe, *validation)
    checks = rp.acceptance(protocol, design_row, validation_summary, validation_refs)
    passed = all(c["passed"] for c in checks)
    validation_table = _grid_only(
        market, universe, costs, protocol, validation,
        "验证期网格（只作对照，不用于选参）", dump="validation",
    )  # fmt: skip
    equal_validation = metrics.summarize(next(iter(validation_refs.values())))["annual_return"]
    beat = int((validation_table["annual_return"] > equal_validation).sum())
    positive = int((validation_table["annual_return"] > 0).sum())
    robust_html = (
        f'<p class="warn">同一组网格的 {len(validation_table)} 组参数在验证期里，年化收益高于等权基准的有 '
        f"{beat} 组，为正的有 {positive} 组。选定的参数通过了检验，但它周围的参数大多没有通过，"
        "这说明结论依赖于具体的回看天数，而不是「动量轮动」这个思路普遍有效。</p>"
        if beat < len(validation_table) * 0.6
        else ""
    )

    # 3. 研究期（设计期 + 验证期）连续运行，用来画图和做敏感性分析
    full_result, full_summary = rp.run_trial(
        market, universe, costs, protocol, chosen, *research_span, label="研究期：选定参数"
    )
    full_refs = rp.benchmarks(market, universe, *research_span)

    def sensitivity(label: str, variants: list[tuple[str, dict, CostModel, float]]) -> str:
        rows = []
        for name, params, cost_model, cash in variants:
            _, s = rp.run_trial(market, universe, cost_model, protocol, params, *research_span,
                                label=f"敏感性：{label}", cash=cash, note=name)  # fmt: skip
            rows.append([name, *_metric_cells(s)])
        return h.table([label, *METRIC_HEADERS], rows, color_columns=(1,))

    cash = protocol.initial_cash
    cost_html = sensitivity("成本假设", [
        ("当前假设（最低 5 元，滑点万 5）", chosen, costs, cash),
        ("没有最低佣金", chosen, costs.with_changes(**{"fund.commission_min": 0.0}), cash),
        ("滑点为 0", chosen, costs.with_changes(slippage_rate=0.0), cash),
        ("滑点万 10", chosen, costs.with_changes(slippage_rate=0.001), cash),
        ("滑点万 20", chosen, costs.with_changes(slippage_rate=0.002), cash),
        ("佣金万 1、最低 5 元", chosen, costs.with_changes(**{"fund.commission_rate": 0.0001}), cash),
    ])  # fmt: skip
    cash_html = sensitivity("资金量", [
        (f"{int(c):,} 元", chosen, costs, c) for c in (10000.0, 20000.0, 50000.0, 200000.0)
    ])  # fmt: skip
    freq_html = sensitivity("调仓频率与换仓规则", [
        ("每周（选定）", chosen, costs, cash),
        ("每月", {**chosen, "frequency": "monthly"}, costs, cash),
        ("每周，已持有的只要还在前 3 名就不换", {**chosen, "hold_rank": 3}, costs, cash),
        ("每周，不要求动量为正", {**chosen, "min_momentum": -1.0}, costs, cash),
    ])  # fmt: skip

    # 4. 封存期。判断标准与验证期是同一套三条，在解除封存之前就写定（config/research.toml）
    holdout_html, holdout_summary, holdout_checks = "", None, None
    if unseal_holdout:
        holdout_result, holdout_summary = rp.run_trial(
            market, universe, costs, protocol, chosen, *holdout,
            label="封存期：选定参数", unseal=True, note=note,
        )  # fmt: skip
        refs = rp.benchmarks(market, universe, *holdout)
        holdout_checks = rp.acceptance(protocol, design_row, holdout_summary, refs, "封存期")
        rows = [["轮动策略（含全部费用）", *_metric_cells(holdout_summary)]]
        rows += [[name, *_series_cells(nav)] for name, nav in refs.items()]
        navs = {"轮动策略": holdout_result.nav, **refs}
        mark = {True: '<span class="pass">通过</span>', False: '<span class="fail">未通过</span>'}
        holdout_html = (
            "<h2>五、封存期</h2>"
            f'<p class="muted">{holdout[0]:%Y-%m-%d} 至 {holdout[1]:%Y-%m-%d}。'
            "这段数据在参数选定之前没有被任何回测用过。判断标准与验证期相同，在解除封存之前写定。</p>"
            + h.table(
                ["封存期标准", "结论", "依据"],
                [[c["rule"], (mark[bool(c["passed"])], None), c["detail"]] for c in holdout_checks],
                css="text",
            )
            + h.table(["", *METRIC_HEADERS], rows, color_columns=(1,))
            + h.line_chart(navs, title="封存期净值")
            + _yearly_html(navs)
        )
    # 5. 「这个结论有多可信」：设计期整张网格 + 事先写定的推断设定
    confidence = _confidence_section(market, universe, protocol, chosen, design_row, design)

    holdout_runs = sum(1 for t in rp.read_trials() if t.get("holdout"))

    # ---- 报告
    navs = {"轮动策略（含全部费用）": full_result.nav, **full_refs}
    dd = {name: metrics.drawdown(nav) for name, nav in navs.items()}
    summary_rows = [["轮动策略（含全部费用）", *_metric_cells(full_summary)]]
    summary_rows += [[name, *_series_cells(nav)] for name, nav in full_refs.items()]
    validation_rows = [["轮动策略（含全部费用）", *_metric_cells(validation_summary)]]
    validation_rows += [[n, *_series_cells(nav)] for n, nav in validation_refs.items()]
    check_rows = [
        [c["rule"], ('<span class="pass">通过</span>' if c["passed"] else '<span class="fail">未通过</span>', None),
         c["detail"]]
        for c in checks
    ]  # fmt: skip
    verdict = (
        '<span class="pass">三条标准全部通过</span>' if passed
        else '<span class="fail">没有全部通过事先写定的标准</span>'
    )  # fmt: skip
    info = full_summary
    body = "".join([
        "<h1>ETF 动量轮动：研究报告</h1>",
        f'<p class="muted">生成于 {datetime.now():%Y-%m-%d %H:%M}，代码版本 {h.esc(rp.code_version())}。'
        f"初始资金 {cash:,.0f} 元。本报告是对历史数据的回测，不代表未来表现，不构成投资建议。</p>",
        '<section class="card"><h3>结论</h3>',
        f"<p>按事先写定的规则，在设计期选出的参数是：每周调仓，持有动量最高的 {chosen['top_k']} 只，"
        f"动量取过去 {chosen['lookback']} 个交易日的复权涨幅。验证期检验结果：{verdict}。</p>",
        h.table(["验证期标准", "结论", "依据"], check_rows, css="text"),
        "</section>",
        fragile_html,
        robust_html,
        "<h2>一、研究规程</h2>",
        "<ul>",
        f"<li>设计期 {design[0]:%Y-%m-%d} 至 {design[1]:%Y-%m-%d}：在 {len(design_table)} 组参数里选参。</li>",
        f"<li>验证期 {validation[0]:%Y-%m-%d} 至 {validation[1]:%Y-%m-%d}：参数选定后才看。</li>",
        f"<li>封存期 {holdout[0]:%Y-%m-%d} 至 {holdout[1]:%Y-%m-%d}："
        f"{'本次已解除封存' if unseal_holdout else '本次没有读取'}。试验日志里涉及封存期的回测共 {holdout_runs} 次。</li>",
        "<li>选参规则：每个持有只数内，把每个回看天数与左右相邻两个的夏普比率取平均，取平均值最高的组合。"
        "网格两端的回看天数只作参照，不会被选中。</li>",
        "<li>夏普比率没有扣除无风险利率；年化按每年 244 个交易日。</li>",
        "</ul>",
        "<h3>规程修订记录</h3>",
        h.table(
            ["日期", "改了什么", "原因", "改之前已经看到过什么"],
            [[r.get("date", ""), r.get("change", ""), r.get("reason", "-"), r.get("seen_before", "-")]
             for r in protocol.revisions],
            css="text",
        ),
        "<h2>二、设计期：参数网格</h2>",
        _grid_html(design_table, chosen),
        "<h2>三、验证期</h2>",
        h.table(["", *METRIC_HEADERS], validation_rows, color_columns=(1,)),
        "<h3>同一组参数网格在验证期的表现（只作对照）</h3>",
        '<p class="muted">如果选定的参数在验证期明显好于或差于邻近参数，说明结果对参数敏感，要打折看。</p>',
        _grid_html(validation_table, chosen),
        "<h2>四、研究期整体表现与敏感性</h2>",
        f'<p class="muted">{research_span[0]:%Y-%m-%d} 至 {research_span[1]:%Y-%m-%d} 连续运行，选定参数。</p>',
        h.kpis([
            ("年化收益", h.pct(info["annual_return"])), ("最大回撤", h.pct(info["max_drawdown"])),
            ("夏普比率", h.num(info["sharpe"])), ("年换手", h.num(info["annual_turnover"], 1) + " 倍"),
            ("每年费用占资产", h.pct(info["fees_per_year_pct"])),
            ("最长水下时间", f"{info['longest_underwater_days']} 个交易日"),
        ]),  # fmt: skip
        h.table(["", *METRIC_HEADERS], summary_rows, color_columns=(1,)),
        f'<p class="muted">最大回撤发生在 {info["peak"]} 至 {info["trough"]}，'
        f"{'于 ' + info['recovered'] + ' 回到前高' if info['recovered'] else '到研究期结束时尚未回到前高'}。"
        f"期间收到现金分红 {info['dividends']:,.2f} 元；没有按计划数量完全成交的委托 {info["rejected_orders"]} 笔次（涨跌停、现金不足少买等）。</p>",
        h.line_chart(navs, log=True, title="净值（对数坐标）"),
        h.line_chart(dd, percent=True, height=240, title="回撤"),
        "<h3>分年度收益</h3>",
        _yearly_html(navs),
        "<h3>各标的被选中的次数</h3>",
        _holdings_html(full_result, universe, names),
        "<h3>成本假设的影响</h3>",
        '<p class="muted">成本假设不是你账户的实际费率。拿到实际费率后改 <code>config/costs.toml</code> 重跑。</p>',
        cost_html,
        "<h3>资金量的影响</h3>",
        cash_html,
        "<h3>调仓频率与换仓规则</h3>",
        '<p class="muted">这几项不参与选参，只用来看结论对这些设定是否敏感。</p>',
        freq_html,
        confidence["html"],
        holdout_html,
        "<h2>局限</h2><ul>",
        "<li>标的池是今天回头选的，每个资产类别取了一只规模大、上市早的 ETF。哪些类别值得放进来，本身带有后见之明。</li>",
        "<li>成交假设为信号日的下一个交易日开盘价加滑点；买入时开盘价高出参考价 2% 就不追。人工下单未必能在开盘成交，盘中再下单预期会更差一些，量过的数字见 docs/严谨性核查.md 的 R12。</li>",
        "<li>现金分红记为应收、除息后第 7 个交易日到账（实际是 3 至 7 个交易日）。一手的金额超过分到这只证券上的资金时买不了，那部分资金留作现金（2 万元、持有 2 只时的国债 ETF 就是这样）。</li>",
        "<li>费率是假设值。跨境 ETF 的溢价、折价没有单独建模，它们已经体现在成交价里。</li>",
        "<li>等权基准每日再平衡且没有任何费用，现实中无法复制，它偏乐观。</li>",
        "<li>数据来自免费来源，经四个来源逐日互相核对；除权除息经三个来源核对。</li>",
        "</ul>",
    ])  # fmt: skip

    folder = paths.runs_dir() / f"study_{datetime.now():%Y%m%d_%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.html").write_text(h.page("ETF 动量轮动：研究报告", body), encoding="utf-8")
    (folder / "inference.json").write_text(confidence["json"], encoding="utf-8")
    full_result.fills.to_csv(
        folder / "fills_research_period.csv", index=False, encoding="utf-8-sig"
    )
    full_result.nav.rename("nav").to_csv(folder / "nav_research_period.csv", encoding="utf-8-sig")
    (folder / "summary.json").write_text(
        json.dumps(
            {
                "chosen": chosen,
                "smoothed_sharpe_design": choice["smoothed"],
                "design": {k: design_row.get(k) for k in rp.KEY_METRICS},
                "validation": {k: validation_summary.get(k) for k in rp.KEY_METRICS},
                "acceptance": checks,
                "passed": passed,
                "fragility": fragile,
                "research_period": {k: full_summary.get(k) for k in rp.KEY_METRICS},
                "holdout": {k: holdout_summary.get(k) for k in rp.KEY_METRICS}
                if holdout_summary else None,
                "holdout_acceptance": holdout_checks,
                "code": rp.code_version(),
            },
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )  # fmt: skip
    return folder
