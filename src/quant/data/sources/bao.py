"""BaoStock：免费、无需注册的历史数据服务。

覆盖股票、ETF、指数的日线（不含可转债日线），以及交易日历、复权因子、证券基础信息
（含退市日期）、沪深300/中证500 的历史时点成分、行业分类、带公告日的季频财务。
连接偶尔很慢；全表查询（证券基础信息、行业分类）一次要 30 到 50 秒。
"""

from __future__ import annotations

import contextlib
import io
from collections.abc import Iterator
from datetime import date

import pandas as pd

from quant.data.schema import finalize_daily
from quant.data.symbols import Symbol

NAME = "baostock"
_FIELDS = "date,open,high,low,close,volume,amount,tradestatus"


@contextlib.contextmanager
def session() -> Iterator[object]:
    import baostock as bs

    with contextlib.redirect_stdout(io.StringIO()):  # 库会往标准输出打印登录信息
        result = bs.login()
    if result.error_code != "0":
        raise ConnectionError(f"BaoStock 登录失败：{result.error_msg}")
    try:
        yield bs
    finally:
        with contextlib.redirect_stdout(io.StringIO()):
            bs.logout()


def read_all(result: object) -> pd.DataFrame:
    if result.error_code != "0":
        raise RuntimeError(f"BaoStock 查询失败：{result.error_code} {result.error_msg}")
    rows = []
    while result.next():
        rows.append(result.get_row_data())
    return pd.DataFrame(rows, columns=result.fields)


def fetch_daily(
    symbol: Symbol, kind: str, start: date | None = None, end: date | None = None
) -> pd.DataFrame:
    if kind == "cbond":
        raise LookupError("BaoStock 不提供可转债日线")
    with session() as bs:
        frame = read_all(
            bs.query_history_k_data_plus(
                symbol.baostock,
                _FIELDS,
                start_date=(start or date(1990, 1, 1)).isoformat(),
                end_date=(end or date.today()).isoformat(),
                frequency="d",
                adjustflag="3",  # 不复权
            )
        )
    if frame.empty:
        raise LookupError(f"BaoStock 没有返回 {symbol} 的数据")
    # 停牌日也有一行（价格沿用前收、无成交），其他来源没有这一行，这里去掉以便对齐
    frame = frame[frame["tradestatus"] == "1"]
    return finalize_daily(frame, str(symbol), NAME, start, end)
