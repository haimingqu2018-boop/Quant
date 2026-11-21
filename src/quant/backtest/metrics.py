"""业绩指标。输入是按交易日排列的净值序列。

年化统一按每年 244 个交易日（A 股近年的平均数）。夏普比率不扣无风险利率，这一点在报告里注明。
"""

from __future__ import annotations

import math

import pandas as pd

TRADING_DAYS_PER_YEAR = 244


def drawdown(nav: pd.Series) -> pd.Series:
    return nav / nav.cummax() - 1


def max_drawdown_info(nav: pd.Series) -> dict:
    """最大回撤的幅度、峰值日、谷底日、回到前高的日期（没回到则为 None），以及最长的水下天数。"""
    if len(nav) < 2:
        return {"max_drawdown": 0.0, "peak": None, "trough": None, "recovered": None,
                "longest_underwater_days": 0}  # fmt: skip
    dd = drawdown(nav)
    trough = dd.idxmin()
    peak = nav.loc[:trough].idxmax()
    after = nav.loc[trough:]
    recovered = after[after >= nav.loc[peak]].index
    underwater = dd < -1e-12
    longest = run = 0
    for flag in underwater:
        run = run + 1 if flag else 0
        longest = max(longest, run)
    return {
        "max_drawdown": float(dd.min()),
        "peak": f"{peak:%Y-%m-%d}",
        "trough": f"{trough:%Y-%m-%d}",
        "recovered": f"{recovered[0]:%Y-%m-%d}" if len(recovered) else None,
        "longest_underwater_days": int(longest),
    }


def summarize(nav: pd.Series) -> dict:
    """nav 的第一个值是起点（通常为 1），之后每个交易日一个值。"""
    nav = nav.dropna()
    if len(nav) < 2:
        return {"days": max(len(nav) - 1, 0)}
    returns = nav.pct_change().dropna()
    days = len(returns)
    total = float(nav.iloc[-1] / nav.iloc[0] - 1)
    annual = (1 + total) ** (TRADING_DAYS_PER_YEAR / days) - 1 if total > -1 else -1.0
    volatility = float(returns.std(ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR)) if days > 1 else 0.0
    info = max_drawdown_info(nav)
    return {
        "start": f"{nav.index[0]:%Y-%m-%d}",
        "end": f"{nav.index[-1]:%Y-%m-%d}",
        "days": days,
        "total_return": total,
        "annual_return": float(annual),
        "annual_volatility": volatility,
        # 标准差用一个很小的阈值判断是否为 0：每天收益完全相同时浮点误差会留下 1e-17 量级的数
        "sharpe": float(returns.mean() / returns.std(ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR))
        if days > 1 and returns.std(ddof=1) > 1e-12
        else 0.0,
        "calmar": float(annual / -info["max_drawdown"]) if info["max_drawdown"] < 0 else 0.0,
        **info,
    }


def yearly_returns(nav: pd.Series) -> pd.Series:
    """每个自然年的收益率。第一年从序列起点算起。"""
    nav = nav.dropna()
    year_end = nav.groupby(nav.index.year).last()
    previous = year_end.shift(1)
    previous.iloc[0] = nav.iloc[0]
    return year_end / previous - 1


def relative(nav: pd.Series, benchmark: pd.Series) -> dict:
    """相对基准：年化超额（两者年化收益之差）、跟踪误差、信息比率、日收益相关系数。"""
    joined = pd.concat([nav, benchmark], axis=1, keys=["nav", "bench"]).dropna()
    if len(joined) < 3:
        return {}
    returns = joined.pct_change().dropna()
    active = returns["nav"] - returns["bench"]
    days = len(returns)

    def annual(series: pd.Series) -> float:
        return float((series.iloc[-1] / series.iloc[0]) ** (TRADING_DAYS_PER_YEAR / days) - 1)

    tracking = float(active.std(ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR))
    excess = annual(joined["nav"]) - annual(joined["bench"])
    return {
        "benchmark_annual_return": annual(joined["bench"]),
        "excess_annual_return": excess,
        "tracking_error": tracking,
        "information_ratio": excess / tracking if tracking > 0 else 0.0,
        "correlation": float(returns["nav"].corr(returns["bench"])),
    }


def trading_stats(fills: pd.DataFrame, equity: pd.Series, years: float) -> dict:
    """换手与成本。年换手率 = 买卖成交金额合计 ÷ 2 ÷ 平均总资产 ÷ 年数。"""
    if fills.empty or years <= 0:
        return {"trades": 0, "annual_turnover": 0.0, "total_fees": 0.0, "fees_per_year_pct": 0.0,
                "slippage_cost": 0.0}  # fmt: skip
    average_equity = float(equity.mean())
    fees = float(fills[["commission", "stamp_duty", "transfer_fee"]].sum().sum())
    sign = fills["side"].map({"buy": 1.0, "sell": -1.0})
    slippage = float(((fills["price"] - fills["open_price"]) * fills["quantity"] * sign).sum())
    return {
        "trades": int(len(fills)),
        "annual_turnover": float(fills["amount"].sum() / 2 / average_equity / years),
        "total_fees": fees,
        "fees_per_year_pct": fees / average_equity / years,
        "slippage_cost": slippage,
        "slippage_per_year_pct": slippage / average_equity / years,
    }
