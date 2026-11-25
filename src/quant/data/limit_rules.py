"""历史涨跌停价规则表。

根据证券代码、日期、是否 ST、上市天数查询涨跌停比例。
规则按生效日期写成表，具体日期来源：
- config/universe_etf.toml 的验证数据（创业板 2020-08-24 起 20%）
- 科创板 2019-07-22 开板日起 20%
- docs/方案.md:211 所指的交易所《交易规则》

规则优先级：
1. 新股上市前 5 日：不限（返回 None）
2. ST 股票：5%
3. 按板块和日期查询
"""

from __future__ import annotations

from datetime import date

import pandas as pd

# 涨跌停规则表
# 格式：(生效日期, 板块前缀, 涨跌幅比例)
# 按板块前缀匹配，同板块内按日期升序排列
_LIMIT_RULES: list[tuple[date, str, float]] = [
    # 主板（上海 60xxxx）：10%
    (date(1990, 1, 1), "60", 0.10),
    # 主板（深圳 00xxxx）：10%
    (date(1990, 1, 1), "00", 0.10),
    # 创业板（深圳 300xxx）：先 10%，2020-08-24 起 20%
    (date(1990, 1, 1), "300", 0.10),
    (date(2020, 8, 24), "300", 0.20),
    # 科创板（上海 688xxx）：20%，2019-07-22 开板
    (date(2019, 7, 22), "688", 0.20),
]

# ST 股票的涨跌幅限制
_ST_LIMIT_PCT = 0.05

# 新股上市前 N 日不限涨跌停
_NEW_STOCK_UNLIMITED_DAYS = 5


def _extract_board_prefix(symbol: str) -> str:
    """从证券代码提取板块前缀。

    例如：
    - "600519.SH" -> "60"
    - "000001.SZ" -> "00"
    - "300001.SZ" -> "300"
    - "688001.SH" -> "688"
    """
    # 去掉后缀（如 .SH, .SZ）
    code = symbol.split(".")[0]
    # 按前缀长度从长到短匹配
    if code.startswith("688"):
        return "688"
    if code.startswith("300"):
        return "300"
    if code.startswith("60"):
        return "60"
    if code.startswith("00"):
        return "00"
    # 默认返回空字符串，表示未识别的板块
    return ""


def limit_pct(
    symbol: str, day: pd.Timestamp, is_st: bool, listing_days: int
) -> float | None:
    """查询某证券某日的涨跌停比例。

    Args:
        symbol: 证券代码，如 "600519.SH"
        day: 交易日期
        is_st: 是否 ST
        listing_days: 上市天数（从 1 开始）

    Returns:
        涨跌停比例（如 0.10 表示 10%），None 表示当日不限

    Examples:
        >>> limit_pct("600519.SH", pd.Timestamp("2024-06-15"), False, 100)
        0.10
        >>> limit_pct("300001.SZ", pd.Timestamp("2020-08-24"), False, 100)
        0.20
        >>> limit_pct("600519.SH", pd.Timestamp("2024-06-15"), False, 3)
        None
    """
    # 新股上市前 5 日不限
    if listing_days <= _NEW_STOCK_UNLIMITED_DAYS:
        return None

    # ST 股票 5%
    if is_st:
        return _ST_LIMIT_PCT

    # 按板块和日期查询
    board = _extract_board_prefix(symbol)
    day_date = day.date() if hasattr(day, "date") else day

    # 找到匹配的规则：同板块内，生效日期 <= 当前日期的最后一条
    current_pct = None
    for rule_date, rule_board, rule_pct in _LIMIT_RULES:
        if rule_board == board and rule_date <= day_date:
            current_pct = rule_pct

    return current_pct
