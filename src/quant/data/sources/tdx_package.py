"""通达信官网的日线完整包（hsjday.zip）。

一个约 550 MB 的压缩包，包含沪深京全部股票、基金、可转债、指数自上市以来的未复权日线，
已退市、已摘牌的证券也在内。适合做历史回填和定期全量核对，不适合每天下载。

包内每只证券一个 .day 文件，每条记录 32 字节：日期、开、高、低、收（整数）、
成交额（float32）、成交量、标记字段。成交额是 float32，只有约 7 位有效数字。

单位（用新浪、腾讯、BaoStock 的全历史数据逐日核对得出）：

- 价格：股票、指数除以 100；基金除以 1000；可转债除以 10000。
- 成交量：指数的单位是手（100 股）；可转债是手（10 张）；股票和基金平时是 股 / 份，
  但成交量字段只有 32 位，当日成交超过约 42.9 亿时放不下，这时包里改存“手”，
  并把标记字段写成一个约等于 -228 的浮点数（高 16 位为 0xC364，平时是 65536）。
  沪深300ETF 在 3520 个交易日里有 19 天属于这种情况。只看最近一天很容易把单位判断错。
"""

from __future__ import annotations

import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from quant import paths
from quant.data.schema import finalize_daily
from quant.data.symbols import Symbol

NAME = "tdx"
URL = "https://data.tdx.com.cn/vipdoc/hsjday.zip"

_RECORD = np.dtype(
    [
        ("date", "<u4"),
        ("open", "<u4"),
        ("high", "<u4"),
        ("low", "<u4"),
        ("close", "<u4"),
        ("amount", "<f4"),
        ("volume", "<u4"),
        ("flag", "<u4"),
    ]
)
# 包内整数价格除以多少得到元
_PRICE_DIVISOR = {"stock": 100, "fund": 1000, "cbond": 10000, "index": 100}
# 包内成交量乘以多少得到 股 / 份 / 张（股票和基金的大成交量日另有处理，见 parse_day）
_VOLUME_MULTIPLIER = {"stock": 1, "fund": 1, "cbond": 10, "index": 100}
_VOLUME_IN_LOTS_FLAG = 0xC364


def package_dir() -> Path:
    return paths.raw_dir() / "tdx" / "package"


def latest_package() -> Path:
    files = sorted(package_dir().glob("hsjday_*.zip"))
    if not files:
        raise FileNotFoundError(
            f"{package_dir()} 下没有日线包，请先执行 quant fetch-tdx-package 下载"
        )
    return files[-1]


def download(timeout: float = 60.0) -> Path:
    """下载完整包，文件名带服务器上的更新日期；同一日期已下载过则直接返回。"""
    headers = {"User-Agent": "Mozilla/5.0"}
    with requests.get(URL, headers=headers, stream=True, timeout=timeout) as response:
        response.raise_for_status()
        modified = pd.to_datetime(response.headers.get("Last-Modified"), utc=True)
        stamp = (
            modified.tz_convert("Asia/Shanghai") if modified is not pd.NaT else pd.Timestamp.now()
        )
        target = package_dir() / f"hsjday_{stamp:%Y%m%d}.zip"
        if target.exists():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".zip.part")
        with open(partial, "wb") as handle:
            for chunk in response.iter_content(chunk_size=1 << 20):
                handle.write(chunk)
    with zipfile.ZipFile(partial) as archive:  # 损坏的包在这里就会报错，不会留下成品文件
        if archive.testzip() is not None:
            raise OSError("下载的日线包校验失败")
    partial.replace(target)
    return target


def parse_day(data: bytes, kind: str) -> pd.DataFrame:
    """把一个 .day 文件的内容解析成表格，价格和成交量已换算成统一单位。"""
    usable = len(data) - len(data) % _RECORD.itemsize
    records = np.frombuffer(data[:usable], dtype=_RECORD)
    divisor = _PRICE_DIVISOR[kind]
    volume = records["volume"].astype("float64") * _VOLUME_MULTIPLIER[kind]
    if kind in ("stock", "fund"):
        in_lots = (records["flag"] >> 16) == _VOLUME_IN_LOTS_FLAG
        volume = np.where(in_lots, volume * 100, volume)
    frame = pd.DataFrame(
        {
            "date": pd.to_datetime(records["date"].astype(str), format="%Y%m%d", errors="coerce"),
            "open": records["open"] / divisor,
            "high": records["high"] / divisor,
            "low": records["low"] / divisor,
            "close": records["close"] / divisor,
            "volume": volume,
            "amount": records["amount"].astype("float64"),
        }
    )
    return frame


def fetch_daily(
    symbol: Symbol, kind: str, start: date | None = None, end: date | None = None
) -> pd.DataFrame:
    member = f"{symbol.exchange.lower()}/lday/{symbol.prefixed}.day"
    with zipfile.ZipFile(latest_package()) as archive:
        try:
            data = archive.read(member)
        except KeyError:
            raise LookupError(f"日线包里没有 {symbol}") from None
    frame = parse_day(data, kind)
    if kind != "index":
        # 停牌日包里有一条占位记录（成交量为 0，开高低收都等于前收盘价），其他来源没有这一行
        flat = (frame["open"] == frame["close"]) & (frame["high"] == frame["low"])
        frame = frame[~((frame["volume"] == 0) & flat)]
    return finalize_daily(frame, str(symbol), NAME, start, end)
