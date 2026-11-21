"""跑一次回测并把结果整理成表。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date

import pandas as pd

from quant.backtest import metrics
from quant.backtest.account import Account
from quant.backtest.simulator import DayRecord, SimConfig, Simulator, Strategy
from quant.config import CostModel, Universe
from quant.market import MarketData


@dataclass
class BacktestResult:
    records: list[DayRecord]
    initial_cash: float
    start: pd.Timestamp

    @property
    def nav(self) -> pd.Series:
        """净值序列，起点（首个交易日的前一日）为 1。"""
        index = [self.start - pd.Timedelta(days=1), *[pd.Timestamp(r.date) for r in self.records]]
        return pd.Series([1.0, *[r.nav for r in self.records]], index=pd.DatetimeIndex(index))

    @property
    def equity(self) -> pd.Series:
        return pd.Series(
            [r.equity for r in self.records], index=pd.DatetimeIndex([r.date for r in self.records])
        )

    @property
    def fills(self) -> pd.DataFrame:
        rows = [asdict(f) for r in self.records for f in r.fills]
        columns = ["date", "symbol", "side", "quantity", "price", "amount", "commission",
                   "stamp_duty", "transfer_fee", "reference_price", "open_price", "source"]  # fmt: skip
        return pd.DataFrame(rows, columns=columns)

    @property
    def rejected(self) -> pd.DataFrame:
        rows = [{"date": r.date, **x} for r in self.records for x in r.rejected]
        return pd.DataFrame(rows, columns=["date", "symbol", "side", "quantity", "reason"])

    @property
    def events(self) -> pd.DataFrame:
        return pd.DataFrame([{"date": r.date, **x} for r in self.records for x in r.events])

    def weights(self) -> pd.DataFrame:
        """每日收盘后的持仓市值占比不好从记录直接得到，这里给出信号日的目标权重。"""
        rows = {r.date: r.signal for r in self.records if r.signal is not None}
        return pd.DataFrame.from_dict(rows, orient="index").fillna(0.0)

    def summary(self, benchmark: pd.Series | None = None) -> dict:
        nav = self.nav
        out = metrics.summarize(nav)
        years = out.get("days", 0) / metrics.TRADING_DAYS_PER_YEAR
        out.update(metrics.trading_stats(self.fills, self.equity, years))
        out["dividends"] = float(
            sum(x["amount"] for r in self.records for x in r.events if x["type"] == "dividend")
        )
        out["rejected_orders"] = int(len(self.rejected))
        out["final_equity"] = float(self.records[-1].equity) if self.records else self.initial_cash
        if benchmark is not None:
            out.update(metrics.relative(nav, benchmark))
        return out


def run_backtest(
    market: MarketData,
    universe: Universe,
    costs: CostModel,
    strategy: Strategy,
    start: date | pd.Timestamp,
    end: date | pd.Timestamp,
    initial_cash: float = 20000.0,
    config: SimConfig | None = None,
) -> BacktestResult:
    start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    days = market.trading_days[(market.trading_days >= start) & (market.trading_days <= end)]
    if market.until is not None:
        days = days[days <= market.until]
    if not len(days):
        raise ValueError(f"{start:%Y-%m-%d} 至 {end:%Y-%m-%d} 之间没有交易日")
    simulator = Simulator(market, universe, costs, strategy, config)
    account = Account.open(initial_cash)
    records = [simulator.step(account, day) for day in days]
    return BacktestResult(records, initial_cash, days[0])


def total_return_index(
    market: MarketData, symbol: str, start: pd.Timestamp, end: pd.Timestamp
) -> pd.Series:
    """某只证券的复权净值（含分红再投资），作为「买入并持有」的对照。起点归一为 1。"""
    series = (
        market.view(min(end, market.until) if market.until is not None else end)
        .adjusted_close([symbol])[symbol]
        .dropna()
    )
    base = series[series.index < start]
    window = series[(series.index >= start) & (series.index <= end)]
    if not len(window):
        return pd.Series(dtype="float64")
    anchor = base.iloc[-1] if len(base) else window.iloc[0]
    out = window / anchor
    return pd.concat([pd.Series([1.0], index=[start - pd.Timedelta(days=1)]), out])
