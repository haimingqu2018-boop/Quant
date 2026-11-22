"""差分测试：默认参数的 rotation 与升级前（标签 baseline-before-upgrade）的 EtfRotation 是否完全等价。

这一份是「应当通过」的检查（升级计划第 2 轮完成标准第 2 条；仓库自己的测试里没有与旧实现的对比，
test_default_rotation_is_unchanged_by_the_builder 比的是新类与新类）。
旧实现原样抄自 `git show baseline-before-upgrade:src/quant/strategy/etf_rotation.py`，
旧的两个日历函数原样抄自 `git diff HEAD~1 HEAD -- src/quant/data/calendar.py` 被删掉的部分。

已知不等价、因而没有放进比较范围的两种情形（见报告 S1、X1）：
- 日历覆盖不到的日子：旧实现抛 CalendarError，新实现回答 False。
- 日历里有周六、周日的交易日：旧实现看到周日，新实现只看到周五。
"""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest
from conftest import make_actions, make_costs, make_market, make_universe

from quant.backtest.runner import run_backtest
from quant.data import calendar
from quant.strategy import etf_rotation as strategies

# ---------------------------------------------------------------- 旧实现（原样）


def old_is_last_trading_day_of_week(day):
    stamp = calendar._stamp(day)
    days = calendar._covered(day)
    if stamp not in days:
        return False
    sunday = stamp + timedelta(days=6 - stamp.weekday())
    if len(days[(days > stamp) & (days <= sunday)]):
        return False
    beyond = pd.date_range(max(days.max(), stamp) + timedelta(days=1), sunday)
    unknown = [d for d in beyond if d.weekday() < 5 and (d.month, d.day) != (1, 1)]
    if unknown:
        raise calendar.CalendarError("无法判断")
    return True


def old_is_last_trading_day_of_month(day):
    stamp = calendar._stamp(day)
    days = calendar._covered(day)
    if stamp not in days:
        return False
    month_end = stamp + pd.offsets.MonthEnd(0)
    if len(days[(days > stamp) & (days <= month_end)]):
        return False
    beyond = pd.date_range(max(days.max(), stamp) + timedelta(days=1), month_end)
    unknown = [d for d in beyond if d.weekday() < 5 and (d.month, d.day) != (1, 1)]
    if unknown:
        raise calendar.CalendarError("无法判断")
    return True


OLD_FREQUENCIES = ("daily", "weekly", "monthly")


def old_is_signal_day(day: pd.Timestamp, frequency: str) -> bool:
    if frequency == "daily":
        return calendar.is_trading_day(day.date())
    if frequency == "weekly":
        return old_is_last_trading_day_of_week(day.date())
    if frequency == "monthly":
        return old_is_last_trading_day_of_month(day.date())
    raise ValueError(f"未知的信号频率：{frequency}")


class OldEtfRotation:
    name = "etf_rotation"

    def __init__(self, symbols, lookback=60, top_k=1, min_momentum=0.0, frequency="weekly",
                 hold_rank=None) -> None:  # fmt: skip
        if lookback < 1 or top_k < 1:
            raise ValueError("lookback 和 top_k 必须是正整数")
        if frequency not in OLD_FREQUENCIES:
            raise ValueError(f"frequency 只能是 {OLD_FREQUENCIES}")
        if hold_rank is not None and hold_rank < top_k:
            raise ValueError("hold_rank 不能小于 top_k")
        self.symbols = list(symbols)
        self.lookback = lookback
        self.top_k = top_k
        self.min_momentum = min_momentum
        self.frequency = frequency
        self.hold_rank = hold_rank

    def params(self) -> dict:
        return {
            "strategy": self.name,
            "symbols": self.symbols,
            "lookback": self.lookback,
            "top_k": self.top_k,
            "min_momentum": self.min_momentum,
            "frequency": self.frequency,
            "hold_rank": self.hold_rank,
        }

    def is_signal_day(self, day: pd.Timestamp) -> bool:
        return old_is_signal_day(day, self.frequency)

    def scores(self, view) -> pd.Series:
        prices = view.adjusted_close(self.symbols)
        if len(prices) <= self.lookback:
            return pd.Series(dtype="float64")
        today = prices.iloc[-1]
        start = prices.ffill().iloc[-1 - self.lookback]
        scores = {}
        for symbol in self.symbols:
            if pd.isna(today[symbol]) or pd.isna(start[symbol]):
                continue
            if view.bars_available(symbol) < self.lookback + 1:
                continue
            scores[symbol] = float(today[symbol] / start[symbol] - 1)
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return pd.Series(dict(ranked), dtype="float64")

    def select(self, scores: pd.Series, held, slots=None):
        slots = self.top_k if slots is None else slots
        qualified = scores[scores > self.min_momentum]
        if slots <= 0:
            return []
        if self.hold_rank is None:
            return list(qualified.index[:slots])
        keep_zone = set(qualified.index[: self.hold_rank])
        chosen = [s for s in held if s in keep_zone][:slots]
        for symbol in qualified.index:
            if len(chosen) >= slots:
                break
            if symbol not in chosen:
                chosen.append(symbol)
        return chosen

    def target_weights(self, view, held):
        close = view.close(held) if held else pd.Series(dtype="float64")
        frozen = [s for s in held if pd.isna(close[s])]
        chosen = self.select(self.scores(view), held, self.top_k - len(frozen))
        return {symbol: 1.0 / self.top_k for symbol in chosen}


# ---------------------------------------------------------------- 随机行情

SYMBOLS = ("A", "B", "C", "D", "E", "F")


def random_market(seed: int, n: int = 140):
    """六只证券：后三只上市较晚；每只随机停牌若干天；F 的价格与 E 完全相同（并列）；一半带分红或折算。"""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2026-01-05", periods=n)
    bars, actions, closes = {}, {}, {}
    for k, symbol in enumerate(SYMBOLS):
        close = np.round(2.0 * np.exp(np.cumsum(rng.normal(0.0004, 0.012, n))), 3)
        if symbol == "F":
            close = closes["E"]
        closes[symbol] = close
        open_ = np.round(np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.003, n)), 3)
        frame = pd.DataFrame(
            {"open": open_, "high": np.maximum(open_, close), "low": np.minimum(open_, close),
             "close": close, "volume": 1e9}, index=days,
        )  # fmt: skip
        keep = rng.random(n) > 0.05
        keep[: int(rng.integers(0, 50)) if k >= 3 else 0] = False
        bars[symbol] = frame[keep]
        if rng.random() < 0.5:
            ex = days[int(rng.integers(20, n - 5))]
            ratio = 1.0 if rng.random() < 0.7 else 2.0
            actions[symbol] = make_actions(
                symbol, [(ex, round(float(rng.uniform(0.01, 0.1)), 3), ratio)]
            )
    return make_market(bars, actions, days), days


def random_params(rng) -> dict:
    top_k = int(rng.choice([1, 2, 3]))
    return {
        "lookback": int(rng.choice([1, 5, 20, 60])),
        "top_k": top_k,
        "min_momentum": float(rng.choice([0.0, -0.02, 0.01])),
        "frequency": str(rng.choice(["daily", "weekly", "monthly"])),
        "hold_rank": [None, top_k, top_k + 1][int(rng.integers(0, 3))],
    }


def test_default_rotation_matches_the_old_class_on_random_markets():
    compared = 0
    for seed in range(60):
        market, days = random_market(seed)
        rng = np.random.default_rng(1000 + seed)
        for _ in range(4):
            params = random_params(rng)
            old = OldEtfRotation(list(SYMBOLS), **params)
            new = strategies.build(list(SYMBOLS), dict(params))
            assert {k: new.params()[k] for k in old.params()} == old.params()
            for position in rng.integers(1, len(days), 9):
                view = market.view(days[int(position)])
                held = sorted(rng.choice(SYMBOLS, int(rng.integers(0, 4)), replace=False).tolist())
                a, b = old.scores(view), new.scores(view)
                assert list(a.index) == list(b.index) and a.tolist() == b.tolist()
                wa, wb = old.target_weights(view, held), new.target_weights(view, held)
                assert list(wa.items()) == list(wb.items()), (
                    seed,
                    params,
                    days[int(position)],
                    held,
                )
                compared += 1
    assert compared >= 2000


@pytest.mark.parametrize("frequency", ["weekly", "monthly", "daily"])
def test_default_rotation_backtests_identically(quant_home, frequency):
    universe, costs = make_universe(*SYMBOLS), make_costs(slippage_rate=0.0005)
    for seed in (3, 11, 29, 47):
        market, days = random_market(seed)
        params = {"lookback": 20, "top_k": 2, "frequency": frequency, "hold_rank": 3}
        old = run_backtest(market, universe, costs, OldEtfRotation(list(SYMBOLS), **params),
                           days[30], days[-1])  # fmt: skip
        new = run_backtest(market, universe, costs, strategies.build(list(SYMBOLS), params),
                           days[30], days[-1])  # fmt: skip
        assert [r.to_dict() for r in new.records] == [r.to_dict() for r in old.records]
        assert sum(len(r.fills) for r in new.records) >= 5


def _outcome(function, *args):
    try:
        return function(*args)
    except calendar.CalendarError:
        return "CalendarError"


@pytest.mark.parametrize("last_year", [2024, 2025, 2026, 2027, 2028, 2029, 2030])
def test_signal_days_match_the_old_functions_on_calendars_with_holidays(write_calendar, last_year):
    """每一年的年末形态不同（12 月 31 日从周一到周日都有）；随机去掉 30 天当作假期，再随机截短年末。"""
    rng = np.random.default_rng(last_year)
    days = pd.bdate_range(f"{last_year - 1}-01-01", f"{last_year}-12-31")
    days = days.difference(pd.DatetimeIndex(rng.choice(days, 30, replace=False)))
    for cut in (0, 1, 2):  # 日历在年底、年底前一两个交易日结束
        trimmed = write_calendar(days[: len(days) - cut])
        probe = pd.date_range(trimmed.min(), trimmed.max())  # 含周末和假期
        new = {f: strategies.EtfRotation(["A"], frequency=f) for f in OLD_FREQUENCIES}
        for day in probe:
            for frequency in OLD_FREQUENCIES:
                assert _outcome(new[frequency].is_signal_day, day) == _outcome(
                    old_is_signal_day, day, frequency
                ), (day, frequency, cut)
