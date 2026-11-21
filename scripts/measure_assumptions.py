"""量一量撮合假设对结果的影响。只用研究期（设计期 + 验证期）的数据，不碰封存期。

用法：.venv/Scripts/python.exe scripts/measure_assumptions.py
每次回测都记入试验日志（research/trials.jsonl），结果另存到 runs/measure_<时间>.json。
"""

from __future__ import annotations

import json
from datetime import datetime

import pandas as pd

from quant import paths
from quant.backtest.simulator import SimConfig
from quant.config import load_costs, load_universe
from quant.data import curate, store
from quant.market import MarketData
from quant.research import protocol as rp

PARAMS = {"lookback": 20, "top_k": 2}


def _category(reason: str) -> str:
    for key in ("高于限价", "低于限价", "涨停", "跌停", "没有行情", "不足一手", "信号日没有行情"):
        if key in reason:
            return key
    if "放弃" in reason:
        return "放弃：" + reason.split("；")[-1]
    if "只成交了一部分" in reason:
        return "部分成交后顺延"
    return reason


def _fill_quality(result, market: MarketData) -> dict:
    """成交价与当天其他价格的比较：正数表示按开盘价成交比按那个价格成交更占便宜。"""
    rows = []
    for fill in result.fills.itertuples():
        bar = market.bar(fill.symbol, pd.Timestamp(fill.date))
        sign = 1 if fill.side == "buy" else -1
        typical = (bar.high + bar.low + bar.close) / 3
        rows.append(
            {
                "amount": fill.amount,
                "vs_typical": sign * (typical / fill.price - 1),
                "vs_close": sign * (bar.close / fill.price - 1),
                "gap": sign * (bar.open / fill.reference_price - 1) if fill.reference_price else 0,
            }
        )
    frame = pd.DataFrame(rows)
    weight = frame["amount"] / frame["amount"].sum()
    return {
        "fills": len(frame),
        "open_vs_typical_weighted": float((frame["vs_typical"] * weight).sum()),
        "open_vs_close_weighted": float((frame["vs_close"] * weight).sum()),
        "adverse_gap_over_1pct": int((frame["gap"] > 0.01).sum()),
    }


def _index_facts() -> dict:
    """基准指数的清洗情况：R03、R04、R10。"""
    frame = curate.read_curated("000300.SH", only_ok=False)
    since = frame[frame["date"] >= "2014-01-01"]
    raw = store.read_daily("000300.SH").pivot(index="date", columns="source", values="close")
    both = raw[["tdx", "baostock"]].dropna()
    # 通达信的指数只有 2 位小数。与 BaoStock 的 3 位小数比较时，四舍五入（恰好一半时进位）
    # 或截断后相等都算一致，和清洗层用的是同一条规则
    scaled = both["baostock"] * 100
    rounded = (both["tdx"] - (scaled + 0.5 + 1e-6).floordiv(1) / 100).abs() > 1e-6
    truncated = (both["tdx"] - (scaled + 1e-6).floordiv(1) / 100).abs() > 1e-6
    odd = both.index[rounded & truncated]
    resolved = frame.set_index("date").loc[odd, "status"]
    return {
        "rows": len(frame),
        "pending_by_status": frame.loc[frame["status"] != "ok", "status"].value_counts().to_dict(),
        "pending_before_2005": int(
            ((frame["status"] != "ok") & (frame["date"] < "2005-01-01")).sum()
        ),
        "since_2014_rows": len(since),
        "since_2014_pending": int((since["status"] != "ok").sum()),
        "since_2014_confirmed_by_only_2": int(
            ((since["status"] == "ok") & (since["n_agree"] == 2)).sum()
        ),
        "tdx_vs_baostock_days": len(both),
        "tdx_differs_only_by_rounding_or_truncation": int((rounded ^ truncated).sum()),
        "tdx_differs_beyond_rounding": len(odd),
        "of_which_still_confirmed_by_other_sources": int((resolved == "ok").sum()),
    }


def main() -> None:
    universe, costs, protocol = load_universe(), load_costs(), rp.load_protocol()
    start, end = protocol.period("design")[0], protocol.period("validation")[1]
    market = MarketData.load(universe, until=end)
    variants = {
        "基准（买入限价 2%，卖出不设限价）": SimConfig(),
        "买卖都设 2% 限价": SimConfig(sell_band=0.02),
        "买卖都不设限价": SimConfig(price_band=1.0),
        "分红次日到账": SimConfig(dividend_lag=1),
        "买单一律顺延（不放弃小额尾单）": SimConfig(min_carry_fraction=0.0),
    }
    out: dict = {
        "period": [f"{start:%Y-%m-%d}", f"{end:%Y-%m-%d}"],
        "params": PARAMS,
        "variants": {},
    }
    for name, config in variants.items():
        result, summary = rp.run_trial(
            market, universe, costs, protocol, PARAMS, start, end,
            label="撮合假设的敏感性", config=config, note=name,
        )  # fmt: skip
        rejected = result.rejected
        item = {k: summary.get(k) for k in rp.KEY_METRICS}
        item["final_equity"] = summary["final_equity"]
        item["dividends"] = summary["dividends"]
        item["rejected"] = rejected["reason"].map(_category).value_counts().to_dict()
        if name.startswith("基准"):
            item["fill_quality"] = _fill_quality(result, market)
            events = result.events
            item["dividend_events"] = int((events["type"] == "dividend").sum())
            item["split_events"] = int((events["type"] == "split").sum())
        out["variants"][name] = item
        print(
            f"{name}：年化 {item['annual_return']:.2%}，夏普 {item['sharpe']:.2f}，"
            f"最大回撤 {item['max_drawdown']:.2%}，成交 {item['trades']} 笔，"
            f"期末 {item['final_equity']:,.2f}"
        )
        print("   未成交或有出入：", item["rejected"])
    print("成交价比较：", next(iter(out["variants"].values()))["fill_quality"])
    out["index"] = _index_facts()
    print("基准指数：", out["index"])
    target = paths.runs_dir() / f"measure_{datetime.now():%Y%m%d_%H%M%S}.json"
    target.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"已保存：{target}")


if __name__ == "__main__":
    main()
