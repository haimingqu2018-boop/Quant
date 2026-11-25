"""波动类因子。

波动因子衡量价格变化的剧烈程度，高波动通常意味着高风险。
所有因子输入：收盘价序列 (pd.Series)，输出：因子值序列 (pd.Series)。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def volatility_5(close: pd.Series) -> pd.Series:
    """5 日波动率。

    公式: std(log(close / close.shift(1)), window=5)

    计算对数收益率的滚动标准差。

    Args:
        close: 收盘价序列

    Returns:
        5 日波动率序列
    """
    log_returns = np.log(close / close.shift(1))
    return log_returns.rolling(window=5).std()


def volatility_20(close: pd.Series) -> pd.Series:
    """20 日波动率。

    公式: std(log(close / close.shift(1)), window=20)

    Args:
        close: 收盘价序列

    Returns:
        20 日波动率序列
    """
    log_returns = np.log(close / close.shift(1))
    return log_returns.rolling(window=20).std()


def volatility_60(close: pd.Series) -> pd.Series:
    """60 日波动率。

    公式: std(log(close / close.shift(1)), window=60)

    Args:
        close: 收盘价序列

    Returns:
        60 日波动率序列
    """
    log_returns = np.log(close / close.shift(1))
    return log_returns.rolling(window=60).std()
