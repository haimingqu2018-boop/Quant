"""成交量类因子。

成交量因子反映市场活跃度和资金流向。
所有因子输入：成交量序列 (pd.Series)，输出：因子值序列 (pd.Series)。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def volume_ratio(volume: pd.Series) -> pd.Series:
    """成交量比率。

    公式: volume / volume.rolling(20).mean()

    当前成交量与过去 20 日平均成交量的比值，衡量相对活跃度。

    Args:
        volume: 成交量序列

    Returns:
        成交量比率序列
    """
    return volume / volume.rolling(window=20).mean()


def volume_std_20(volume: pd.Series) -> pd.Series:
    """20 日成交量变异系数。

    公式: std(volume, window=20) / mean(volume, window=20)

    衡量成交量的稳定性，值越大表示成交量波动越剧烈。

    Args:
        volume: 成交量序列

    Returns:
        成交量变异系数序列
    """
    rolling_mean = volume.rolling(window=20).mean()
    rolling_std = volume.rolling(window=20).std()
    return rolling_std / rolling_mean


def obv_slope(close: pd.Series, volume: pd.Series) -> pd.Series:
    """OBV 斜率。

    OBV (On-Balance Volume) 公式:
        如果 close > close.shift(1), OBV += volume
        如果 close < close.shift(1), OBV -= volume
        否则 OBV 不变

    OBV 斜率: OBV 的 20 日线性回归斜率

    Args:
        close: 收盘价序列
        volume: 成交量序列

    Returns:
        OBV 斜率序列
    """
    # 计算 OBV
    price_change = close.diff()
    direction = np.sign(price_change)
    obv = (direction * volume).cumsum()

    # 计算 20 日线性回归斜率
    def linear_slope(x: pd.Series) -> float:
        """计算序列的线性回归斜率。"""
        n = len(x)
        if n < 2:
            return np.nan
        x_vals = np.arange(n)
        x_mean = x_vals.mean()
        y_mean = x.mean()
        numerator = np.sum((x_vals - x_mean) * (x.values - y_mean))
        denominator = np.sum((x_vals - x_mean) ** 2)
        if denominator == 0:
            return np.nan
        return float(numerator / denominator)

    return obv.rolling(window=20).apply(linear_slope, raw=False)
