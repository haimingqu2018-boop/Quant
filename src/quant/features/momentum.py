"""动量类因子。

动量因子衡量资产过去一段时间的涨跌幅，假设趋势会延续。
所有因子输入：收盘价序列 (pd.Series)，输出：因子值序列 (pd.Series)。
"""

from __future__ import annotations

import pandas as pd


def mom_5(close: pd.Series) -> pd.Series:
    """5 日动量。

    公式: close / close.shift(5) - 1

    Args:
        close: 收盘价序列

    Returns:
        5 日动量序列
    """
    return close / close.shift(5) - 1


def mom_10(close: pd.Series) -> pd.Series:
    """10 日动量。

    公式: close / close.shift(10) - 1

    Args:
        close: 收盘价序列

    Returns:
        10 日动量序列
    """
    return close / close.shift(10) - 1


def mom_20(close: pd.Series) -> pd.Series:
    """20 日动量。

    公式: close / close.shift(20) - 1

    Args:
        close: 收盘价序列

    Returns:
        20 日动量序列
    """
    return close / close.shift(20) - 1


def mom_60(close: pd.Series) -> pd.Series:
    """60 日动量。

    公式: close / close.shift(60) - 1

    Args:
        close: 收盘价序列

    Returns:
        60 日动量序列
    """
    return close / close.shift(60) - 1
