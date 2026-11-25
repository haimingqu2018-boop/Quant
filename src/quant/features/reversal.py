"""反转类因子。

反转因子假设价格会向相反方向运动，短期涨跌后可能回调。
所有因子输入：收盘价序列 (pd.Series)，输出：因子值序列 (pd.Series)。
"""

from __future__ import annotations

import pandas as pd


def rev_5(close: pd.Series) -> pd.Series:
    """5 日反转。

    公式: -1 * (close / close.shift(5) - 1)

    反转因子取动量的相反数，预期过去 5 日涨幅大的股票未来会回调。

    Args:
        close: 收盘价序列

    Returns:
        5 日反转因子序列
    """
    return -1 * (close / close.shift(5) - 1)


def rev_10(close: pd.Series) -> pd.Series:
    """10 日反转。

    公式: -1 * (close / close.shift(10) - 1)

    Args:
        close: 收盘价序列

    Returns:
        10 日反转因子序列
    """
    return -1 * (close / close.shift(10) - 1)
