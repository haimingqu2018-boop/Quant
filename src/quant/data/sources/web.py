"""新浪、腾讯的日线接口（直接请求，不经第三方库）。

两者都是公开网页背后的接口，没有服务承诺，可能限流或改版，所以只当作互为备份的来源。
两者都保留已退市股票和已摘牌可转债的历史，都不提供成交额。
"""

from __future__ import annotations

import time
from datetime import date

import pandas as pd
import requests

from quant.data.schema import finalize_daily
from quant.data.symbols import Symbol

_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
_TIMEOUT = 20

SINA = "sina"
TENCENT = "tencent"

_SINA_URL = (
    "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"
)
_TENCENT_URL = "https://web.ifzq.gtimg.cn/appstock/app/kline/kline"

# 腾讯的成交量单位是“手”，乘以多少得到 股 / 份 / 张
_TENCENT_LOT = {"stock": 100, "fund": 100, "cbond": 10, "index": 100}
_TENCENT_MAX_BARS = 2000
_TENCENT_WINDOW_YEARS = 6  # 6 年约 1460 个交易日，低于单次上限


def parse_sina(payload: list[dict] | None) -> pd.DataFrame:
    if not payload:
        raise LookupError("新浪没有返回数据")
    frame = pd.DataFrame(payload).rename(columns={"day": "date"})
    return frame[["date", "open", "high", "low", "close", "volume"]]


def fetch_daily_sina(
    symbol: Symbol, kind: str, start: date | None = None, end: date | None = None
) -> pd.DataFrame:
    """新浪只支持“最近 N 根”，一次取足全部历史再按区间截取。成交量单位已是 股/份/张。"""
    params = {"symbol": symbol.prefixed, "scale": 240, "ma": "no", "datalen": 20000}
    response = requests.get(_SINA_URL, params=params, headers=_HEADERS, timeout=_TIMEOUT)
    response.raise_for_status()
    return finalize_daily(parse_sina(response.json()), str(symbol), SINA, start, end)


def parse_fund_dividend(frame: pd.DataFrame) -> pd.DataFrame:
    """新浪给的是「累计分红」，相邻两行之差才是单次分红。累计值不变的行不是现金分红，去掉。"""
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["ex_date", "cash_per_share"])
    out = pd.DataFrame(
        {
            "ex_date": pd.to_datetime(frame["日期"]),
            "cumulative": pd.to_numeric(frame["累计分红"], errors="coerce"),
        }
    ).sort_values("ex_date")
    out["cash_per_share"] = out["cumulative"].diff().fillna(out["cumulative"]).round(6)
    out = out[out["cash_per_share"] > 1e-9]
    return out[["ex_date", "cash_per_share"]].reset_index(drop=True)


def fetch_fund_dividend_sina(symbol: Symbol) -> pd.DataFrame:
    import akshare as ak

    return parse_fund_dividend(ak.fund_etf_dividend_sina(symbol=symbol.prefixed))


def fetch_calendar_sina() -> pd.DatetimeIndex:
    """新浪的交易日历，从 1990 年到当年年底。"""
    import akshare as ak

    frame = ak.calendar_trade_date_hist_sina()
    return pd.DatetimeIndex(pd.to_datetime(frame["trade_date"])).sort_values()


def parse_tencent(payload: dict, key: str, kind: str) -> pd.DataFrame:
    data = payload.get("data")
    node = data.get(key) if isinstance(data, dict) else None
    if not isinstance(node, dict):
        raise LookupError(f"腾讯没有返回 {key} 的数据：{str(payload)[:120]}")
    rows = node.get("day") or []
    frame = pd.DataFrame(
        [row[:6] for row in rows], columns=["date", "open", "close", "high", "low", "volume"]
    )
    frame["volume"] = pd.to_numeric(frame["volume"], errors="coerce") * _TENCENT_LOT[kind]
    return frame


def fetch_daily_tencent(
    symbol: Symbol, kind: str, start: date | None = None, end: date | None = None
) -> pd.DataFrame:
    """腾讯单次最多 2000 根，按 6 年一段向后翻。"""
    first = start or date(1990, 1, 1)
    last = end or date.today()
    parts: list[pd.DataFrame] = []
    cursor = first
    while cursor <= last:
        stop = min(date(cursor.year + _TENCENT_WINDOW_YEARS, 1, 1), last)
        params = {"param": f"{symbol.prefixed},day,{cursor},{stop},{_TENCENT_MAX_BARS}"}
        response = requests.get(_TENCENT_URL, params=params, headers=_HEADERS, timeout=_TIMEOUT)
        response.raise_for_status()
        part = parse_tencent(response.json(), symbol.prefixed, kind)
        if len(part) >= _TENCENT_MAX_BARS:
            raise RuntimeError("腾讯单段返回达到上限，可能被截断，需要缩短分段")
        parts.append(part)
        if stop >= last:
            break
        cursor = stop
        time.sleep(0.2)
    frame = pd.concat(parts, ignore_index=True).drop_duplicates("date")
    if frame.empty:
        raise LookupError(f"腾讯没有返回 {symbol} 的数据")
    return finalize_daily(frame, str(symbol), TENCENT, start, end)
