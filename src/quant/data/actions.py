"""除权除息事件表：现金分红与份额拆分、合并。

三个来源互相核对：

- 通达信除权除息记录：给出精确的分红金额和拆分比例，作为事件内容的来源。
- BaoStock 日线里的前收盘价：除权除息日的前收盘价是调整后的参考价，
  与前一交易日收盘价不相等就说明当天有事件，可以发现任何漏掉的事件。
- 新浪的基金分红记录：只能核对现金分红。

一个事件至少要有两个来源相符才算确认。BaoStock 的复权因子表缺少份额拆分日的记录，没有采用。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from quant import paths

COLUMNS = ["symbol", "ex_date", "cash_per_share", "split_ratio", "sources", "status", "note"]
OK, PENDING = "ok", "pending"

_DETECT = 5e-4  # 前收盘价与上一日收盘价相差超过这个数就认为当天有事件
_CASH_TOL = 5e-4
_SUSPENDED_SPLIT_TOL = 0.03


def actions_path(symbol: str) -> Path:
    return paths.curated_dir() / "actions" / f"{symbol}.parquet"


def _reference_tolerance(price: float) -> float:
    """除权参考价四舍五入到最小报价单位，再留一点相对余量。"""
    return 0.0011 + 2e-4 * abs(price)


def implied_events(preclose: pd.DataFrame) -> pd.DataFrame:
    """从前收盘价序列找出有事件的日子。返回 date、prev_date、prev_close、preclose。"""
    frame = preclose.sort_values("date").reset_index(drop=True)
    frame["prev_close"] = frame["close"].shift(1)
    frame["prev_date"] = frame["date"].shift(1)
    hit = (frame["prev_close"] - frame["preclose"]).abs() > _DETECT
    return frame.loc[hit, ["date", "prev_date", "prev_close", "preclose"]].reset_index(drop=True)


def _suspended_between(
    prev_date: pd.Timestamp,
    day: pd.Timestamp,
    trading_days: pd.DatetimeIndex | None,
    bar_days: pd.DatetimeIndex | None,
) -> bool:
    """两根行情之间是否真的停牌：中间有交易日，并且这些交易日在任何来源里都没有行情。

    只凭一个来源缺一行不算停牌（那可能只是它漏了数据）。bar_days 是各来源合起来出现过行情的日期。
    """
    if trading_days is None or bar_days is None:
        return False
    between = trading_days[(trading_days > prev_date) & (trading_days < day)]
    return bool(len(between)) and not len(between.intersection(bar_days))


def build_actions(
    symbol: str,
    first_bar: pd.Timestamp,
    xdxr: pd.DataFrame | None,
    preclose: pd.DataFrame | None,
    sina_dividend: pd.DataFrame | None,
    trading_days: pd.DatetimeIndex | None = None,
    bar_days: pd.DatetimeIndex | None = None,
) -> pd.DataFrame:
    """三个输入里 None 表示该来源不可用，空表表示该来源说没有事件。"""
    implied = implied_events(preclose) if preclose is not None else None
    if implied is not None:
        implied = implied[implied["date"] > first_bar]
    sina = (
        sina_dividend[sina_dividend["ex_date"] > first_bar] if sina_dividend is not None else None
    )
    used_implied: set[pd.Timestamp] = set()
    used_sina: set[pd.Timestamp] = set()
    rows: list[dict] = []

    def sina_cash(day: pd.Timestamp) -> float | None:
        if sina is None:
            return None
        match = sina[sina["ex_date"] == day]
        return float(match["cash_per_share"].iloc[0]) if len(match) else None

    if xdxr is not None:
        for event in xdxr[xdxr["ex_date"] > first_bar].itertuples():
            day = event.ex_date
            cash = float(event.cash_per_share)
            ratio = float(event.split_ratio) * (1.0 + float(event.bonus_ratio))
            sources, notes = ["tdx_xdxr"], []
            if float(event.rights_ratio) > 0:
                notes.append("含配股，暂不支持")
            if implied is not None:
                # 只和「除权日当天或之后的第一根行情」配对。除权日当天有行情却没有跳变，
                # 说明通达信记的日期不对，不能拿更晚的跳变来凑（评审 B 的 F4）
                later = preclose[preclose["date"] >= day]["date"]
                first = later.min() if len(later) else None
                match = implied[implied["date"] == first] if first is not None else implied.head(0)
                if len(match) and match["date"].iloc[0] not in used_implied:
                    prev, ref = float(match["prev_close"].iloc[0]), float(match["preclose"].iloc[0])
                    expected = (prev - cash) / ratio
                    # 份额拆分、合并前基金常停牌一两天，复牌日的参考价按停牌期间的净值定，
                    # 与「停牌前收盘价 ÷ 比例」会差出停牌期间的涨跌。这时前收盘价只能证明
                    # 当天确有拆分、比例大致相符，精确比例以通达信为准。
                    loose = (
                        ratio != 1.0
                        and cash == 0
                        and abs(expected / ref - 1) <= _SUSPENDED_SPLIT_TOL
                        and _suspended_between(
                            match["prev_date"].iloc[0],
                            match["date"].iloc[0],
                            trading_days,
                            bar_days,
                        )
                    )
                    if abs(expected - ref) <= _reference_tolerance(ref):
                        sources.append("baostock_preclose")
                        used_implied.add(match["date"].iloc[0])
                    elif loose:
                        sources.append("baostock_preclose")
                        used_implied.add(match["date"].iloc[0])
                        notes.append(
                            f"拆分前停牌，前收盘价 {ref} 与按比例推算的 {expected:.4f} "
                            f"相差 {expected / ref - 1:+.2%}，比例取通达信的记录"
                        )
                    else:
                        notes.append(f"按事件推算的参考价 {expected:.4f} 与前收盘价 {ref} 不符")
                else:
                    notes.append("前收盘价序列里找不到对应的跳变")
            if cash > 0:
                other = sina_cash(day)
                if other is not None and abs(other - cash) <= _CASH_TOL:
                    sources.append("sina_dividend")
                    used_sina.add(day)
                elif other is not None:
                    notes.append(f"新浪记录的分红为 {other}")
            ok = len(sources) >= 2 and float(event.rights_ratio) == 0
            rows.append(_row(symbol, day, cash, ratio, sources, ok, notes))

    # 前收盘价显示有事件、但通达信没有对应记录的日子
    if implied is not None:
        for event in implied.itertuples():
            if event.date in used_implied:
                continue
            cash = sina_cash(event.date)
            prev, ref = float(event.prev_close), float(event.preclose)
            if cash is not None and abs(prev - cash - ref) <= _reference_tolerance(ref):
                used_sina.add(event.date)
                rows.append(
                    _row(symbol, event.date, cash, 1.0, ["baostock_preclose", "sina_dividend"],
                         True, [])
                )  # fmt: skip
            else:
                rows.append(
                    _row(symbol, event.date, 0.0, prev / ref, ["baostock_preclose"], False,
                         ["只有前收盘价显示当天有事件，比例是估算的"])
                )  # fmt: skip

    if sina is not None:
        for event in sina.itertuples():
            if event.ex_date not in used_sina:
                rows.append(
                    _row(symbol, event.ex_date, float(event.cash_per_share), 1.0,
                         ["sina_dividend"], False, ["只有新浪有这条分红记录"])
                )  # fmt: skip

    frame = pd.DataFrame(rows, columns=COLUMNS)
    if frame.empty:
        return frame
    frame = frame.sort_values("ex_date").reset_index(drop=True)
    duplicated = frame["ex_date"].duplicated(keep=False)
    frame.loc[duplicated, "status"] = PENDING
    frame.loc[duplicated, "note"] = frame.loc[duplicated, "note"] + "；同一天有多条记录"
    return frame


def _row(
    symbol: str, day: pd.Timestamp, cash: float, ratio: float, sources: list[str], ok: bool,
    notes: list[str],
) -> dict:  # fmt: skip
    return {
        "symbol": symbol,
        "ex_date": pd.Timestamp(day),
        "cash_per_share": round(cash, 6),
        "split_ratio": ratio,
        "sources": ",".join(sources),
        "status": OK if ok else PENDING,
        "note": "；".join(notes),
    }


def read_actions(symbol: str) -> pd.DataFrame:
    target = actions_path(symbol)
    if not target.exists():
        return pd.DataFrame(columns=COLUMNS)
    return pd.read_parquet(target)


def total_return_factor(close: pd.Series, actions: pd.DataFrame) -> pd.Series:
    """累计的后复权因子：复权价 = 未复权收盘价 × 因子，其日收益率即总收益率。

    约定现金分红在除权日按除权参考价再投资：因子在除权日乘上
    拆分比例 × 上一日收盘价 /（上一日收盘价 − 现金分红）。
    同一根行情上有多个事件生效时（除权日停牌，复牌日一起生效），按除权日先后逐个递推，
    每处理一个事件就把基准价换成它之后的参考价。
    这只用于计算信号和画基准，账户里的分红按实际现金入账，不用这个因子。
    """
    factor = pd.Series(1.0, index=close.index)
    if actions.empty:
        return factor
    previous = close.shift(1)
    step = pd.Series(1.0, index=close.index)
    bases: dict[pd.Timestamp, float] = {}
    for event in actions.sort_values("ex_date").itertuples():
        later = close.index[close.index >= event.ex_date]
        if not len(later) or later[0] == close.index[0]:
            continue
        day = later[0]
        base = bases.get(day, previous.loc[day])
        if not np.isfinite(base) or base <= event.cash_per_share:
            continue
        step.loc[day] *= event.split_ratio * base / (base - event.cash_per_share)
        bases[day] = (base - event.cash_per_share) / event.split_ratio
    return step.cumprod()
