"""ETF 净值与折溢价数据。

ETF 有两层价格：
- IOPV（参考净值）：盘中每 15 秒计算一次的基金净值估计值
- 市场价格：交易所的实时成交价

折溢价 = (市场价格 - IOPV) / IOPV

数据表 etf_nav 存储每日 IOPV 和净值（盘后公布）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from quant import paths


ETF_NAV_COLUMNS = ["symbol", "date", "iopv", "nav", "premium_rate"]


@dataclass
class EtfNavData:
    """某只 ETF 的净值序列。"""

    symbol: str
    frame: pd.DataFrame  # columns: date, iopv, nav, premium_rate

    @property
    def dates(self) -> pd.DatetimeIndex:
        return pd.DatetimeIndex(self.frame["date"])

    def on(self, day: date) -> dict | None:
        """某一天的净值数据；没有则返回 None。"""
        row = self.frame[self.frame["date"] == pd.Timestamp(day)]
        if row.empty:
            return None
        return {
            "symbol": self.symbol,
            "date": day,
            "iopv": float(row.iloc[0]["iopv"]) if pd.notna(row.iloc[0]["iopv"]) else None,
            "nav": float(row.iloc[0]["nav"]) if pd.notna(row.iloc[0]["nav"]) else None,
            "premium_rate": (
                float(row.iloc[0]["premium_rate"])
                if pd.notna(row.iloc[0]["premium_rate"])
                else None
            ),
        }


def nav_path(symbol: str) -> Path:
    """某只 ETF 的净值数据文件路径。"""
    return paths.data_dir() / "etf_nav" / f"{symbol}.parquet"


def load_nav(symbol: str) -> EtfNavData | None:
    """读取某只 ETF 的净值数据；文件不存在则返回 None。"""
    target = nav_path(symbol)
    if not target.exists():
        return None
    frame = pd.read_parquet(target)
    return EtfNavData(symbol=symbol, frame=frame)


def save_nav(symbol: str, frame: pd.DataFrame) -> Path:
    """保存 ETF 净值数据。"""
    target = nav_path(symbol)
    target.parent.mkdir(parents=True, exist_ok=True)
    frame = frame[ETF_NAV_COLUMNS].copy()
    frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
    for col in ["iopv", "nav", "premium_rate"]:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.sort_values("date").drop_duplicates(subset=["date"]).reset_index(drop=True)
    frame.to_parquet(target, index=False)
    return target


def compute_premium_rate(market_price: float, iopv: float) -> float | None:
    """计算折溢价率。IOPV 为空或为零时返回 None。"""
    if pd.isna(iopv) or iopv <= 0 or pd.isna(market_price):
        return None
    return (market_price - iopv) / iopv


def check_buy_protection(
    symbol: str,
    market_price: float,
    nav_data: EtfNavData | None,
    protection: dict | None,
    trade_date: date,
) -> tuple[bool, str]:
    """检查买入保护：折溢价是否超出范围。

    返回 (可以买入, 原因)。
    """
    if not protection:
        return True, ""

    if nav_data is None:
        if protection.get("require_nav", False):
            return False, f"{symbol} 没有净值数据，买入保护要求必须有 IOPV"
        return True, ""

    day_data = nav_data.on(trade_date)
    if day_data is None or day_data["iopv"] is None:
        if protection.get("require_nav", False):
            return False, f"{symbol} 在 {trade_date} 没有 IOPV 数据"
        return True, ""

    iopv = day_data["iopv"]
    premium = compute_premium_rate(market_price, iopv)
    if premium is None:
        return True, ""

    max_premium = protection.get("max_premium_rate", float("inf"))
    max_discount = protection.get("max_discount_rate", float("inf"))

    if premium > max_premium:
        return (
            False,
            f"{symbol} 溢价 {premium:.2%} 超过上限 {max_premium:.2%}，不买",
        )
    if premium < -max_discount:
        return (
            False,
            f"{symbol} 折价 {abs(premium):.2%} 超过上限 {max_discount:.2%}，不买",
        )

    return True, ""
