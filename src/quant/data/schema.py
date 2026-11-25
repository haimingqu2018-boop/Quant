"""日线数据的统一口径，各数据源的结果都整理成这个形状再落盘。

价格为未复权价，单位元；成交量单位是 股（股票、指数）、份（基金）、张（可转债）；
成交额单位元，数据源不提供时为空。

校验分两级：
- 结构性问题（没有数据、日期无法解析、日期重复）说明这次取数本身不可用，直接报错、不落盘。
- 存疑行（价格为空或非正、最高最低价与开收盘价矛盾、成交量为负）是数据源自身的质量问题，
  原始层照实保存并计数，留给后续多来源比对时裁决。实测各来源在早年数据里都有这类行，
  例如上证指数 1991 至 1995 年有十几天的最高价低于收盘价。
"""

from __future__ import annotations

from datetime import date

import pandas as pd

DAILY_COLUMNS = ["symbol", "date", "open", "high", "low", "close", "volume", "amount", "source", "is_st"]
PRICE_COLUMNS = ["open", "high", "low", "close"]
KINDS = ("stock", "fund", "cbond", "index")


def finalize_daily(
    frame: pd.DataFrame,
    symbol: str,
    source: str,
    start: date | None = None,
    end: date | None = None,
) -> pd.DataFrame:
    """补齐列、统一类型、按日期排序并截取区间；有结构性问题时报错。"""
    out = frame.copy()
    out["date"] = pd.to_datetime(out["date"], errors="coerce").dt.normalize()
    for column in [*PRICE_COLUMNS, "volume"]:
        out[column] = pd.to_numeric(out[column], errors="coerce").astype("float64")
    if "amount" in out.columns:
        out["amount"] = pd.to_numeric(out["amount"], errors="coerce").astype("float64")
    else:
        out["amount"] = float("nan")
    # isST 归一化为 is_st 布尔列
    if "isST" in out.columns:
        out["is_st"] = pd.to_numeric(out["isST"], errors="coerce").fillna(0).astype(bool)
        out = out.drop(columns=["isST"])
    elif "is_st" in out.columns:
        out["is_st"] = pd.to_numeric(out["is_st"], errors="coerce").fillna(0).astype(bool)
    else:
        out["is_st"] = False
    if start is not None:
        out = out[out["date"].isna() | (out["date"] >= pd.Timestamp(start))]
    if end is not None:
        out = out[out["date"].isna() | (out["date"] <= pd.Timestamp(end))]
    out["symbol"] = symbol
    out["source"] = source
    out = out.sort_values("date").reset_index(drop=True)[DAILY_COLUMNS]
    problems = structural_problems(out)
    if problems:
        raise ValueError(f"{source} {symbol} 数据不可用：" + "；".join(problems))
    return out


def structural_problems(frame: pd.DataFrame) -> list[str]:
    """返回使整份数据不可用的问题；空列表表示可以落盘。"""
    if frame.empty:
        return ["没有数据"]
    problems: list[str] = []
    unparsed = int(frame["date"].isna().sum())
    if unparsed:
        problems.append(f"{unparsed} 行日期无法解析")
    duplicated = int(frame["date"].duplicated().sum())
    if duplicated:
        problems.append(f"{duplicated} 个重复日期")
    return problems


def suspect_rows(frame: pd.DataFrame) -> pd.Series:
    """逐行标出存疑的记录（True 表示存疑）。"""
    prices = frame[PRICE_COLUMNS]
    eps = 1e-9
    return (
        prices.isna().any(axis=1)
        | (prices <= 0).any(axis=1)
        | (frame["high"] + eps < prices.max(axis=1))
        | (frame["low"] - eps > prices.min(axis=1))
        | (frame["volume"] < 0)
    )


def quality_summary(frame: pd.DataFrame) -> dict[str, int]:
    """存疑行的分类计数；全为 0 表示没有发现问题。"""
    prices = frame[PRICE_COLUMNS]
    eps = 1e-9
    contradiction = (frame["high"] + eps < prices.max(axis=1)) | (
        frame["low"] - eps > prices.min(axis=1)
    )
    return {
        "价格为空": int(prices.isna().any(axis=1).sum()),
        "价格非正": int((prices <= 0).any(axis=1).sum()),
        "高低价矛盾": int(contradiction.sum()),
        "成交量为负": int((frame["volume"] < 0).sum()),
    }
