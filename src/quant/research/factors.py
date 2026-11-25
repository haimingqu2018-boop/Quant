"""因子检验：IC / ICIR / 分层收益。

口径参考 alphalens，但不引入 alphalens 依赖。

时序约束（避免未来函数）：
- 因子在 T 日收盘算出
- 收益用 T+1 开盘买入持有到 T+N（不用 T 日收益）

IC (Information Coefficient):
- 逐日计算 spearman(因子值, 未来 N 日收益)
- 返回 IC 时间序列

ICIR (Information Coefficient Information Ratio):
- ICIR = mean(IC) / std(IC)

分层收益:
- 按因子分位数分 N 层（默认 5 层）
- 计算每层等权收益
- 输出每层净值和多空差（Top - Bottom）
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def _spearmanr(x: np.ndarray, y: np.ndarray) -> float:
    """计算 Spearman 秩相关系数。

    等价于 scipy.stats.spearmanr，但只用 numpy/pandas 实现。
    Spearman 相关 = 对 x, y 分别取秩后的 Pearson 相关。
    """
    if len(x) != len(y) or len(x) < 2:
        return np.nan

    # 转换为秩（处理结值：取平均秩）
    x_rank = pd.Series(x).rank(method="average").values
    y_rank = pd.Series(y).rank(method="average").values

    # 计算 Pearson 相关系数
    x_centered = x_rank - x_rank.mean()
    y_centered = y_rank - y_rank.mean()

    numerator = np.sum(x_centered * y_centered)
    denominator = np.sqrt(np.sum(x_centered**2) * np.sum(y_centered**2))

    if denominator == 0:
        return np.nan

    return float(numerator / denominator)


def calculate_ic(
    factor: pd.Series,
    prices: pd.DataFrame,
    period: int = 5,
) -> pd.Series:
    """计算 IC 序列（spearman 相关系数）。

    Args:
        factor: MultiIndex Series，index 为 (date, symbol)，values 为因子值
        prices: DataFrame，index 为 date，columns 为 symbol
        period: 未来 N 日收益的持有期

    Returns:
        Series，index 为 date，values 为 IC（spearman 相关系数）
    """
    # 获取因子中的日期和股票
    factor_dates = factor.index.get_level_values("date").unique()
    price_dates = prices.index

    ic_values = []
    ic_dates = []

    for date in factor_dates:
        # 获取 T 日的因子值
        try:
            factor_t = factor.xs(date, level="date")
        except KeyError:
            continue

        # 计算前瞻收益：T+1 到 T+1+period（持有 period 天）
        # 收益 = price[T+1+period] / price[T+1] - 1
        date_idx = price_dates.get_loc(date)

        # 检查索引边界
        if isinstance(date_idx, int):
            t_plus_1_idx = date_idx + 1
            t_end_idx = date_idx + 1 + period  # 持有 period 天后的那天

            if t_end_idx >= len(price_dates):
                continue  # 没有足够的前瞻数据

            price_t1 = prices.iloc[t_plus_1_idx]
            price_tn = prices.iloc[t_end_idx]
            forward_returns = price_tn / price_t1 - 1
        else:
            continue

        # 对齐因子和收益
        common_symbols = factor_t.index.intersection(forward_returns.index)
        if len(common_symbols) < 3:
            # 样本太少，无法计算有意义的相关系数
            ic_values.append(np.nan)
            ic_dates.append(date)
            continue

        factor_aligned = factor_t.loc[common_symbols].dropna()
        returns_aligned = forward_returns.loc[factor_aligned.index]

        # 移除双方任一为 NaN 的样本
        valid_mask = returns_aligned.notna()
        factor_valid = factor_aligned[valid_mask]
        returns_valid = returns_aligned[valid_mask]

        if len(factor_valid) < 3:
            ic_values.append(np.nan)
            ic_dates.append(date)
            continue

        # 计算 spearman 相关系数（基于秩的 Pearson 相关）
        ic = _spearmanr(factor_valid.values, returns_valid.values)
        ic_values.append(ic)
        ic_dates.append(date)

    # 返回 IC 序列
    result = pd.Series(ic_values, index=pd.DatetimeIndex(ic_dates, name="date"), name="IC")
    return result


def calculate_icir(ic_series: pd.Series) -> float:
    """计算 ICIR（IC 的均值 / 标准差）。

    Args:
        ic_series: IC 时间序列

    Returns:
        ICIR 值。如果标准差为 0 或序列为空，返回 NaN。
    """
    # 移除 NaN
    ic_valid = ic_series.dropna()

    if len(ic_valid) == 0:
        return np.nan

    if len(ic_valid) == 1:
        return np.nan

    mean_ic = ic_valid.mean()
    std_ic = ic_valid.std()

    if std_ic == 0 or pd.isna(std_ic):
        return 0.0 if mean_ic == 0 else np.nan

    return float(mean_ic / std_ic)


def calculate_quantile_returns(
    factor: pd.Series,
    prices: pd.DataFrame,
    quantiles: int = 5,
    period: int = 5,
) -> pd.DataFrame:
    """计算分层收益。

    Args:
        factor: MultiIndex Series，index 为 (date, symbol)，values 为因子值
        prices: DataFrame，index 为 date，columns 为 symbol
        quantiles: 分层数（默认 5）
        period: 未来 N 日收益的持有期

    Returns:
        DataFrame，columns 为 quantile_1, quantile_2, ..., quantile_N, long_short
        index 为 date
        quantile_1 是因子值最低的组，quantile_N 是因子值最高的组
        long_short = quantile_N - quantile_1
    """
    # 获取因子中的日期和价格中的日期
    factor_dates = factor.index.get_level_values("date").unique()
    price_dates = prices.index

    results = []
    result_dates = []

    for date in factor_dates:
        # 获取 T 日的因子值
        try:
            factor_t = factor.xs(date, level="date")
        except KeyError:
            continue

        # 计算前瞻收益
        date_idx = price_dates.get_loc(date)

        if isinstance(date_idx, int):
            t_plus_1_idx = date_idx + 1
            t_end_idx = date_idx + 1 + period

            if t_end_idx >= len(price_dates) or t_plus_1_idx >= len(price_dates):
                continue

            price_t1 = prices.iloc[t_plus_1_idx]
            price_tn = prices.iloc[t_end_idx]
            forward_returns = price_tn / price_t1 - 1
        else:
            continue

        # 对齐因子和收益
        common_symbols = factor_t.index.intersection(forward_returns.index)
        if len(common_symbols) < quantiles:
            continue

        factor_aligned = factor_t.loc[common_symbols].dropna()
        returns_aligned = forward_returns.loc[factor_aligned.index]

        # 移除收益为 NaN 的样本
        valid_mask = returns_aligned.notna()
        factor_valid = factor_aligned[valid_mask]
        returns_valid = returns_aligned[valid_mask]

        if len(factor_valid) < quantiles:
            continue

        # 按因子分位数分层
        # pd.qcut 会把数据分成 quantiles 组，每组的样本数尽量相等
        try:
            # 使用 labels=False 返回分层编号（0 到 quantiles-1）
            # 分层编号 0 是因子值最低的组
            quantile_labels = pd.qcut(
                factor_valid, q=quantiles, labels=False, duplicates="drop"
            )
        except ValueError:
            # 分位数计算失败（例如数据太少或值太集中）
            continue

        # 计算每层的等权平均收益
        layer_returns = {}
        for q in range(quantiles):
            mask = quantile_labels == q
            if mask.sum() > 0:
                layer_returns[f"quantile_{q + 1}"] = returns_valid[mask].mean()
            else:
                layer_returns[f"quantile_{q + 1}"] = np.nan

        # 计算多空收益（最高层 - 最低层）
        top_col = f"quantile_{quantiles}"
        bottom_col = "quantile_1"
        if pd.notna(layer_returns.get(top_col)) and pd.notna(layer_returns.get(bottom_col)):
            layer_returns["long_short"] = layer_returns[top_col] - layer_returns[bottom_col]
        else:
            layer_returns["long_short"] = np.nan

        results.append(layer_returns)
        result_dates.append(date)

    # 构建 DataFrame
    if not results:
        # 没有有效数据
        columns = [f"quantile_{i + 1}" for i in range(quantiles)] + ["long_short"]
        return pd.DataFrame(columns=columns, index=pd.DatetimeIndex([], name="date"))

    df = pd.DataFrame(results, index=pd.DatetimeIndex(result_dates, name="date"))

    # 确保列的顺序正确
    columns = [f"quantile_{i + 1}" for i in range(quantiles)] + ["long_short"]
    df = df.reindex(columns=columns)

    return df
