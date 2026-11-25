"""BaoStock：免费、无需注册的历史数据服务。

覆盖股票、ETF、指数的日线（不含可转债日线），以及交易日历、复权因子、证券基础信息
（含退市日期）、沪深300/中证500 的历史时点成分、行业分类、带公告日的季频财务。

实测情况：同一个查询有时 0.3 秒有时 30 秒以上，偶尔报网络接收错误，所以每次查询都带重试。
它的复权因子表缺少基金份额拆分日的记录，不要用来还原除权事件；日线里的前收盘价是可靠的。
"""

from __future__ import annotations

import contextlib
import io
import time
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import pandas as pd

from quant.data.schema import finalize_daily
from quant.data.symbols import Symbol

NAME = "baostock"
_FIELDS = "date,open,high,low,close,preclose,volume,amount,tradestatus,isST"
_RETRIES = 3


@contextlib.contextmanager
def session() -> Iterator[Any]:
    import baostock as bs

    last_msg = ""
    for attempt in range(_RETRIES):
        with contextlib.redirect_stdout(io.StringIO()):  # 库会往标准输出打印登录信息
            result = bs.login()
        if result.error_code == "0":
            break
        last_msg = result.error_msg
        time.sleep(2.0 * (attempt + 1))
    else:
        raise ConnectionError(f"BaoStock 登录失败（重试 {_RETRIES} 次后）：{last_msg}")
    try:
        yield bs
    finally:
        with contextlib.redirect_stdout(io.StringIO()):
            bs.logout()


def read_all(result: Any) -> pd.DataFrame:
    if result.error_code != "0":
        raise RuntimeError(f"BaoStock 查询失败：{result.error_code} {result.error_msg}")
    rows = []
    while result.next():
        rows.append(result.get_row_data())
    if result.error_code != "0":  # 翻页过程中也可能出错，这时已取到的行不完整
        raise RuntimeError(f"BaoStock 取数中断：{result.error_code} {result.error_msg}")
    return pd.DataFrame(rows, columns=result.fields)


def query(call: Callable[[], Any], retries: int = _RETRIES, pause: float = 2.0) -> pd.DataFrame:
    last: Exception | None = None
    for attempt in range(retries):
        try:
            return read_all(call())
        except RuntimeError as exc:
            last = exc
            time.sleep(pause * (attempt + 1))
    raise RuntimeError(f"重试 {retries} 次后仍失败：{last}")


def _history_all(bs: Any, symbol: Symbol, start: date | None, end: date | None) -> pd.DataFrame:
    return query(
        lambda: bs.query_history_k_data_plus(
            symbol.baostock,
            _FIELDS,
            start_date=(start or date(1990, 1, 1)).isoformat(),
            end_date=(end or date.today()).isoformat(),
            frequency="d",
            adjustflag="3",  # 不复权
        )
    )


def _history(bs: Any, symbol: Symbol, start: date | None, end: date | None) -> pd.DataFrame:
    # 停牌日也有一行（价格沿用前收、无成交），其他来源没有这一行，这里去掉以便对齐
    frame = _history_all(bs, symbol, start, end)
    return frame[frame["tradestatus"] == "1"]


def fetch_daily(
    symbol: Symbol,
    kind: str,
    start: date | None = None,
    end: date | None = None,
    bs: Any = None,
) -> pd.DataFrame:
    if kind == "cbond":
        raise LookupError("BaoStock 不提供可转债日线")
    if bs is None:
        with session() as handle:
            frame = _history(handle, symbol, start, end)
    else:
        frame = _history(bs, symbol, start, end)
    if frame.empty:
        raise LookupError(f"BaoStock 没有返回 {symbol} 的数据")
    return finalize_daily(frame, str(symbol), NAME, start, end)


def fetch_daily_and_preclose(
    symbol: Symbol, kind: str, bs: Any
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """一次查询同时得到日线、前收盘价序列和停牌日。

    除权除息日的前收盘价是调整后的参考价，与上一交易日收盘价不相等就说明当天有事件。
    停牌日用来区分「当天没有行情是因为停牌」和「数据没取到」。
    """
    if kind == "cbond":
        raise LookupError("BaoStock 不提供可转债日线")
    everything = _history_all(bs, symbol, None, None)
    frame = everything[everything["tradestatus"] == "1"]
    if frame.empty:
        raise LookupError(f"BaoStock 没有返回 {symbol} 的数据")
    preclose = pd.DataFrame(
        {
            "date": pd.to_datetime(frame["date"]),
            "close": pd.to_numeric(frame["close"], errors="coerce"),
            "preclose": pd.to_numeric(frame["preclose"], errors="coerce"),
        }
    )
    suspended = pd.DataFrame(
        {"date": pd.to_datetime(everything.loc[everything["tradestatus"] == "0", "date"])}
    ).reset_index(drop=True)
    return (
        finalize_daily(frame, str(symbol), NAME),
        preclose.dropna().reset_index(drop=True),
        suspended,
    )


def fetch_basic(symbols: list[Symbol], bs: Any) -> pd.DataFrame:
    """名称、上市日期、退市日期。"""
    rows = []
    for symbol in symbols:
        frame = query(lambda s=symbol: bs.query_stock_basic(code=s.baostock))
        if frame.empty:
            continue
        row = frame.iloc[0]
        rows.append(
            {
                "symbol": str(symbol),
                "name": row["code_name"],
                "list_date": pd.to_datetime(row["ipoDate"], errors="coerce"),
                "delist_date": pd.to_datetime(row["outDate"] or None, errors="coerce"),
            }
        )
    return pd.DataFrame(rows, columns=["symbol", "name", "list_date", "delist_date"])


def fetch_calendar(start: date, end: date, bs: Any) -> pd.DatetimeIndex:
    frame = query(
        lambda: bs.query_trade_dates(start_date=start.isoformat(), end_date=end.isoformat())
    )
    opened = frame[frame["is_trading_day"] == "1"]["calendar_date"]
    return pd.DatetimeIndex(pd.to_datetime(opened)).sort_values()
