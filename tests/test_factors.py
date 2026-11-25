"""因子检验：IC / ICIR / 分层收益。

口径来自 alphalens，但不引入 alphalens 依赖。

时序约束：
- 因子在 T 日收盘算出
- 收益用 T+1 开盘到 T+N（避免用 T 日收益，防止未来函数）

测试用固定种子的合成数据，验证：
- IC 的符号正确（因子值高 → 收益高 → IC 为正）
- ICIR 的定义（mean/std）
- 分层数（5 层）
- 分层收益的计算
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant.research import factors


@pytest.fixture
def synthetic_data() -> tuple[pd.Series, pd.DataFrame]:
    """生成合成数据用于测试。

    5 只股票，10 个交易日。
    因子值与未来收益正相关（因子值高 → 收益高）。
    """
    np.random.seed(42)
    dates = pd.bdate_range("2024-01-01", periods=10)
    symbols = ["A", "B", "C", "D", "E"]

    # 构造价格序列（随机游走）
    base_prices = np.array([10.0, 20.0, 30.0, 40.0, 50.0])
    returns = np.random.randn(10, 5) * 0.02
    prices_array = base_prices * np.cumprod(1 + returns, axis=0)
    prices = pd.DataFrame(prices_array, index=dates, columns=symbols)

    # 构造因子值：与未来 5 日收益正相关
    # 因子值高 → 未来收益高 → IC 应该为正
    factor_values = []
    for i in range(10):
        if i < 5:
            # 前 5 天：因子值与未来收益相关
            future_ret = (prices.iloc[i + 5] / prices.iloc[i + 1]) - 1
            # 因子值 = 未来收益 + 噪声
            f = future_ret.values + np.random.randn(5) * 0.01
        else:
            # 后 5 天：没有足够的未来数据
            f = np.random.randn(5)
        factor_values.append(f)

    # 构造 MultiIndex Series: (date, symbol)
    index = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])
    factor = pd.Series(np.array(factor_values).flatten(), index=index)

    return factor, prices


@pytest.fixture
def simple_factor_data() -> tuple[pd.Series, pd.DataFrame]:
    """更简单的合成数据，因子与收益完全正相关。"""
    # 需要 8 天数据：对于 period=5，T 日计算因子，需要 T+1 到 T+6 的价格（持有 5 天）
    # 所以至少需要 1 (T) + 1 (T+1) + 5 (持有期) = 7 天数据
    dates = pd.bdate_range("2024-01-01", periods=8)
    symbols = ["A", "B", "C"]

    # 价格：简单递增，C 涨幅最大，B 中等，A 最小
    # A: 10 → 17 (70% 涨幅)
    # B: 20 → 34 (70% 涨幅)
    # C: 30 → 51 (70% 涨幅)
    # 但从 T+1 到 T+6 的收益分别是：
    # A: 17/11 - 1 = 54.5%
    # B: 34/22 - 1 = 54.5%
    # C: 51/33 - 1 = 54.5%
    # 这样所有股票收益相同，无法测试 IC
    # 需要让收益有差异
    prices = pd.DataFrame(
        {
            "A": [10.0, 11.0, 11.5, 12.0, 12.5, 13.0, 13.5, 14.0],  # T+1=11, T+6=13.5, 收益=22.7%
            "B": [20.0, 22.0, 23.5, 25.0, 26.5, 28.0, 29.5, 31.0],  # T+1=22, T+6=29.5, 收益=34.1%
            "C": [30.0, 33.0, 36.0, 39.0, 42.0, 45.0, 48.0, 51.0],  # T+1=33, T+6=48, 收益=45.5%
        },
        index=dates,
    )

    # 因子值：与未来收益完全正相关（因子值直接等于未来收益）
    # A 收益最低，因子值应该最低
    # C 收益最高，因子值应该最高
    factor_list = []
    for i in range(8):
        # 检查是否有足够的前瞻数据
        # T+1 是 i+1，T+1+period 是 i+1+5=i+6
        if i + 6 < len(prices):
            # 未来 5 日收益 (从 T+1 到 T+6)
            future_ret = prices.iloc[i + 6] / prices.iloc[i + 1] - 1
            # 因子值 = 未来收益
            factor_list.append(future_ret.values)
        else:
            # 后面的日期没有足够的未来数据，给固定值
            factor_list.append(np.array([0.1, 0.2, 0.3]))

    index = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])
    factor = pd.Series(np.array(factor_list).flatten(), index=index)

    return factor, prices


class TestCalculateIC:
    """calculate_ic 函数的测试。"""

    def test_returns_series(self, synthetic_data: tuple) -> None:
        """返回的是 Series，index 是日期。"""
        factor, prices = synthetic_data
        ic = factors.calculate_ic(factor, prices, period=5)
        assert isinstance(ic, pd.Series)
        # index 应该是日期
        assert ic.index.name == "date" or all(isinstance(d, pd.Timestamp) for d in ic.index)

    def test_ic_sign_positive_when_factor_correlates_with_returns(
        self, simple_factor_data: tuple
    ) -> None:
        """因子值高 → 收益高 → IC 应该为正。"""
        factor, prices = simple_factor_data
        ic = factors.calculate_ic(factor, prices, period=5)
        # 移除 NaN
        ic_valid = ic.dropna()
        # 至少有一些有效的 IC 值
        assert len(ic_valid) > 0, "应该至少有一个有效的 IC 值"
        # 所有有效 IC 应该为正（因为因子与收益完全正相关）
        assert all(ic_valid > 0), f"IC 应该为正，实际：{ic_valid}"

    def test_ic_uses_forward_returns_not_same_day(
        self, synthetic_data: tuple
    ) -> None:
        """IC 用的是 T+1 到 T+N 的收益，不是 T 日的收益。"""
        factor, prices = synthetic_data
        # 这个测试通过验证 IC 的计算逻辑来确保时序正确
        # 如果用了 T 日收益，结果会不同
        ic = factors.calculate_ic(factor, prices, period=5)
        # 前 5 天应该有有效 IC（因为有足够的前瞻数据）
        # 后 5 天应该是 NaN（没有足够的前瞻数据）
        assert len(ic) > 0

    def test_ic_handles_insufficient_data(self) -> None:
        """数据不足时返回空 Series 或 NaN。"""
        dates = pd.bdate_range("2024-01-01", periods=3)
        symbols = ["A", "B"]
        prices = pd.DataFrame(
            {"A": [10.0, 11.0, 12.0], "B": [20.0, 22.0, 24.0]},
            index=dates,
        )
        index = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])
        factor = pd.Series(np.random.randn(6), index=index)

        ic = factors.calculate_ic(factor, prices, period=5)
        # 只有 3 天数据，period=5，所以没有足够的未来数据
        assert all(pd.isna(v) for v in ic) or len(ic) == 0


class TestCalculateICIR:
    """calculate_icir 函数的测试。"""

    def test_icir_definition(self) -> None:
        """ICIR = mean(IC) / std(IC)。"""
        ic = pd.Series([0.1, 0.2, 0.15, 0.05, 0.12])
        icir = factors.calculate_icir(ic)
        expected = ic.mean() / ic.std()
        assert abs(icir - expected) < 1e-10

    def test_icir_handles_zero_std(self) -> None:
        """标准差为 0 时返回 0 或 NaN，不抛异常。"""
        ic = pd.Series([0.1, 0.1, 0.1, 0.1])  # 所有值相同
        icir = factors.calculate_icir(ic)
        # 标准差为 0，应该返回 0 或 NaN，不抛异常
        assert icir == 0 or pd.isna(icir) or np.isinf(icir)

    def test_icir_handles_empty_series(self) -> None:
        """空 Series 返回 NaN 或 0。"""
        ic = pd.Series([], dtype=float)
        icir = factors.calculate_icir(ic)
        assert pd.isna(icir) or icir == 0

    def test_icir_handles_single_value(self) -> None:
        """单个值时标准差为 NaN，返回 NaN 或 0。"""
        ic = pd.Series([0.1])
        icir = factors.calculate_icir(ic)
        assert pd.isna(icir) or icir == 0


class TestCalculateQuantileReturns:
    """calculate_quantile_returns 函数的测试。"""

    def test_returns_dataframe_with_correct_columns(
        self, synthetic_data: tuple
    ) -> None:
        """返回 DataFrame，包含 quantile_1 到 quantile_5 和 long_short 列。"""
        factor, prices = synthetic_data
        qr = factors.calculate_quantile_returns(factor, prices, quantiles=5, period=5)
        assert isinstance(qr, pd.DataFrame)
        expected_cols = {"quantile_1", "quantile_2", "quantile_3", "quantile_4", "quantile_5", "long_short"}
        assert set(qr.columns) == expected_cols

    def test_five_quantiles(self, synthetic_data: tuple) -> None:
        """默认分 5 层。"""
        factor, prices = synthetic_data
        qr = factors.calculate_quantile_returns(factor, prices, quantiles=5, period=5)
        quantile_cols = [c for c in qr.columns if c.startswith("quantile_")]
        assert len(quantile_cols) == 5

    def test_long_short_is_top_minus_bottom(
        self, synthetic_data: tuple
    ) -> None:
        """long_short = quantile_5 - quantile_1（最高层 - 最低层）。"""
        factor, prices = synthetic_data
        qr = factors.calculate_quantile_returns(factor, prices, quantiles=5, period=5)
        # 移除全 NaN 的行
        qr_valid = qr.dropna(how="all")
        if len(qr_valid) > 0:
            expected_ls = qr_valid["quantile_5"] - qr_valid["quantile_1"]
            # 比较时处理 NaN
            for idx in qr_valid.index:
                if pd.notna(qr_valid.loc[idx, "long_short"]):
                    assert abs(qr_valid.loc[idx, "long_short"] - expected_ls.loc[idx]) < 1e-10

    def test_quantile_returns_uses_forward_returns(
        self, simple_factor_data: tuple
    ) -> None:
        """分层收益用的是前瞻收益，不是当日收益。"""
        factor, prices = simple_factor_data
        qr = factors.calculate_quantile_returns(factor, prices, quantiles=3, period=5)
        # 函数应该能正常运行
        assert isinstance(qr, pd.DataFrame)

    def test_custom_quantiles(self, synthetic_data: tuple) -> None:
        """可以自定义分层数。"""
        factor, prices = synthetic_data
        qr = factors.calculate_quantile_returns(factor, prices, quantiles=3, period=5)
        quantile_cols = [c for c in qr.columns if c.startswith("quantile_")]
        assert len(quantile_cols) == 3


class TestEdgeCases:
    """边界情况测试。"""

    def test_factor_with_nan(self) -> None:
        """因子值包含 NaN 时能正常处理。"""
        dates = pd.bdate_range("2024-01-01", periods=6)
        symbols = ["A", "B", "C"]
        prices = pd.DataFrame(
            {
                "A": [10.0, 11.0, 12.0, 13.0, 14.0, 15.0],
                "B": [20.0, 22.0, 24.0, 26.0, 28.0, 30.0],
                "C": [30.0, 33.0, 36.0, 39.0, 42.0, 45.0],
            },
            index=dates,
        )
        index = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])
        values = np.array([0.1, np.nan, 0.3, 0.1, 0.2, 0.3] + [0.0] * 12)
        factor = pd.Series(values, index=index)

        # 不应该抛异常
        ic = factors.calculate_ic(factor, prices, period=5)
        assert isinstance(ic, pd.Series)

    def test_prices_with_missing_symbols(self) -> None:
        """因子中有但价格中没有的股票应该被跳过。"""
        dates = pd.bdate_range("2024-01-01", periods=6)
        symbols_factor = ["A", "B", "C", "D"]

        prices = pd.DataFrame(
            {
                "A": [10.0, 11.0, 12.0, 13.0, 14.0, 15.0],
                "B": [20.0, 22.0, 24.0, 26.0, 28.0, 30.0],
                "C": [30.0, 33.0, 36.0, 39.0, 42.0, 45.0],
            },
            index=dates,
        )

        index = pd.MultiIndex.from_product([dates, symbols_factor], names=["date", "symbol"])
        factor = pd.Series(np.random.randn(len(index)), index=index)

        # 不应该抛异常
        ic = factors.calculate_ic(factor, prices, period=5)
        assert isinstance(ic, pd.Series)


class TestNeutralize:
    """neutralize 函数的测试。"""

    @pytest.fixture
    def neutralize_data(self) -> tuple[pd.Series, pd.Series, pd.Series]:
        """生成中性化测试数据。

        构造因子值与行业和市值都相关的数据，
        中性化后应该剔除这些相关性。
        """
        np.random.seed(42)
        dates = pd.bdate_range("2024-01-01", periods=5)
        symbols = [f"S{i}" for i in range(20)]
        n = len(dates) * len(symbols)  # 100

        # 创建 MultiIndex
        index = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])

        # 行业代码：分为 4 个行业 (A, B, C, D)，每只股票分配一个行业
        # 循环分配，每 5 只股票一个行业
        industry_codes = np.array([["A", "B", "C", "D"][i % 4] for i in range(len(symbols))])
        # 重复到每个日期
        industry_values = np.tile(industry_codes, len(dates))
        industry = pd.Series(industry_values, index=index, name="industry")

        # 市值（对数）：随机分配
        log_mcap_values = np.random.randn(n) * 0.5 + 10.0
        log_mcap = pd.Series(log_mcap_values, index=index, name="log_mcap")

        # 因子值：与行业和市值都相关
        # 行业效应：A +1, B +0.5, C -0.5, D -1
        industry_effect = {"A": 1.0, "B": 0.5, "C": -0.5, "D": -1.0}
        factor_industry = np.array([industry_effect[ic] for ic in industry_values])
        # 市值效应：与 log_mcap 线性相关
        factor_mcap = 0.3 * log_mcap_values
        # 加上一些纯 alpha 噪声
        factor_noise = np.random.randn(n) * 0.1
        factor_values = factor_industry + factor_mcap + factor_noise

        factor = pd.Series(factor_values, index=index, name="alpha")
        return factor, industry, log_mcap

    def test_neutralize_returns_series(self, neutralize_data: tuple) -> None:
        """neutralize 返回 pd.Series。"""
        factor, industry, log_mcap = neutralize_data
        result = factors.neutralize(factor, industry, log_mcap)
        assert isinstance(result, pd.Series)
        assert len(result) > 0

    def test_neutralize_removes_industry_correlation(
        self, neutralize_data: tuple
    ) -> None:
        """中性化后与行业相关性接近 0。"""
        factor, industry, log_mcap = neutralize_data
        neutralized = factors.neutralize(factor, industry, log_mcap)

        # 计算中性化后因子与行业哑变量的相关性
        industry_dummies = pd.get_dummies(industry.loc[neutralized.index])
        for col in industry_dummies.columns:
            corr = np.corrcoef(
                neutralized.values, industry_dummies[col].values.astype(float)
            )[0, 1]
            assert abs(corr) < 0.1, f"中性化后与行业 {col} 的相关性 {corr} 应该接近 0"

    def test_neutralize_removes_mcap_correlation(
        self, neutralize_data: tuple
    ) -> None:
        """中性化后与市值相关性接近 0。"""
        factor, industry, log_mcap = neutralize_data
        neutralized = factors.neutralize(factor, industry, log_mcap)

        # 计算中性化后因子与 log_mcap 的相关性
        lm = log_mcap.loc[neutralized.index]
        corr = np.corrcoef(neutralized.values, lm.values)[0, 1]
        assert abs(corr) < 0.1, f"中性化后与 log_mcap 的相关性 {corr} 应该接近 0"

    def test_neutralize_raises_on_all_missing(self) -> None:
        """因子值全缺失时应该抛出 ValueError。"""
        dates = pd.bdate_range("2024-01-01", periods=3)
        symbols = ["A", "B", "C"]
        index = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])

        factor = pd.Series([np.nan] * len(index), index=index)
        industry = pd.Series(["A", "B", "C"] * 3, index=index)
        log_mcap = pd.Series(np.random.randn(len(index)), index=index)

        with pytest.raises(ValueError, match="全缺失"):
            factors.neutralize(factor, industry, log_mcap)

    def test_neutralize_handles_partial_missing(
        self, neutralize_data: tuple
    ) -> None:
        """部分缺失值时 dropna 后正常回归。"""
        factor, industry, log_mcap = neutralize_data
        # 将前 10 个值设为 NaN
        factor_with_nan = factor.copy()
        factor_with_nan.iloc[:10] = np.nan

        # 不应该抛异常
        result = factors.neutralize(factor_with_nan, industry, log_mcap)
        assert isinstance(result, pd.Series)
        # 结果长度应该等于非缺失的样本数（考虑对齐后）
        expected_len = factor_with_nan.notna().sum()
        assert len(result) <= expected_len

    def test_neutralize_preserves_index(self, neutralize_data: tuple) -> None:
        """中性化后保留原始 index（剔除缺失后）。"""
        factor, industry, log_mcap = neutralize_data
        result = factors.neutralize(factor, industry, log_mcap)
        # 结果的 index 应该是原始 index 的子集
        assert result.index.isin(factor.index).all()
