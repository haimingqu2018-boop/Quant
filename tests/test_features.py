"""因子库测试。

固定输入 → 固定输出，与手算示例逐位一致。

测试策略:
- 使用小的固定输入数据
- 手算预期输出
- 验证因子计算结果与手算一致
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from quant.features import (
    mom_5,
    mom_10,
    mom_20,
    mom_60,
    obv_slope,
    rev_5,
    rev_10,
    volatility_5,
    volatility_20,
    volatility_60,
    volume_ratio,
    volume_std_20,
)


class TestMomentumFactors:
    """动量因子测试。"""

    def test_mom_5_formula(self) -> None:
        """mom_5 = close / close.shift(5) - 1。"""
        # 构造 10 个数据点
        close = pd.Series([10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0])

        result = mom_5(close)

        # 手算:
        # result[5] = 15 / 10 - 1 = 0.5
        # result[6] = 16 / 11 - 1 = 0.454545...
        # result[7] = 17 / 12 - 1 = 0.416666...
        assert pd.isna(result.iloc[0])
        assert pd.isna(result.iloc[4])
        assert abs(result.iloc[5] - 0.5) < 1e-10
        assert abs(result.iloc[6] - (16 / 11 - 1)) < 1e-10
        assert abs(result.iloc[7] - (17 / 12 - 1)) < 1e-10

    def test_mom_10_formula(self) -> None:
        """mom_10 = close / close.shift(10) - 1。"""
        # 构造 15 个数据点
        close = pd.Series(
            [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0, 20.0, 21.0, 22.0, 23.0, 24.0]
        )

        result = mom_10(close)

        # 手算:
        # result[10] = 20 / 10 - 1 = 1.0
        # result[11] = 21 / 11 - 1 = 0.909090...
        assert pd.isna(result.iloc[0])
        assert pd.isna(result.iloc[9])
        assert abs(result.iloc[10] - 1.0) < 1e-10
        assert abs(result.iloc[11] - (21 / 11 - 1)) < 1e-10

    def test_mom_20_formula(self) -> None:
        """mom_20 = close / close.shift(20) - 1。"""
        # 构造 25 个数据点
        close = pd.Series([10.0 + i for i in range(25)], dtype=float)

        result = mom_20(close)

        # 手算:
        # result[20] = 30 / 10 - 1 = 2.0
        # result[21] = 31 / 11 - 1 = 1.818181...
        assert pd.isna(result.iloc[19])
        assert abs(result.iloc[20] - 2.0) < 1e-10
        assert abs(result.iloc[21] - (31 / 11 - 1)) < 1e-10

    def test_mom_60_needs_60_points(self) -> None:
        """mom_60 需要至少 60 个数据点。"""
        close = pd.Series([10.0 + i for i in range(65)], dtype=float)

        result = mom_60(close)

        # 前 60 个应该是 NaN
        assert all(pd.isna(result.iloc[:60]))
        # result[60] = 70 / 10 - 1 = 6.0
        assert abs(result.iloc[60] - 6.0) < 1e-10


class TestReversalFactors:
    """反转因子测试。"""

    def test_rev_5_formula(self) -> None:
        """rev_5 = -1 * (close / close.shift(5) - 1)。"""
        close = pd.Series([10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0])

        result = rev_5(close)

        # 手算:
        # result[5] = -1 * (15 / 10 - 1) = -0.5
        # result[6] = -1 * (16 / 11 - 1) = -0.454545...
        assert pd.isna(result.iloc[0])
        assert pd.isna(result.iloc[4])
        assert abs(result.iloc[5] - (-0.5)) < 1e-10
        assert abs(result.iloc[6] - (-(16 / 11 - 1))) < 1e-10

    def test_rev_10_formula(self) -> None:
        """rev_10 = -1 * (close / close.shift(10) - 1)。"""
        close = pd.Series(
            [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0, 20.0, 21.0]
        )

        result = rev_10(close)

        # 手算:
        # result[10] = -1 * (20 / 10 - 1) = -1.0
        assert pd.isna(result.iloc[9])
        assert abs(result.iloc[10] - (-1.0)) < 1e-10


class TestVolatilityFactors:
    """波动率因子测试。"""

    def test_volatility_5_formula(self) -> None:
        """volatility_5 = std(log returns, window=5)。"""
        # 构造固定数据
        close = pd.Series([100.0, 101.0, 99.0, 102.0, 98.0, 103.0, 97.0])

        result = volatility_5(close)

        # 手算对数收益率
        log_returns = np.log(close / close.shift(1))
        # log_returns[1] = log(101/100) = 0.00995...
        # log_returns[2] = log(99/101) = -0.02020...
        # log_returns[3] = log(102/99) = 0.02985...
        # log_returns[4] = log(98/102) = -0.04000...
        # log_returns[5] = log(103/98) = 0.04974...
        # log_returns[6] = log(97/103) = -0.06015...

        # volatility_5[5] = std(log_returns[1:6])
        expected_std = log_returns.iloc[1:6].std()
        assert abs(result.iloc[5] - expected_std) < 1e-10

    def test_volatility_20_needs_20_points(self) -> None:
        """volatility_20 需要至少 20 个数据点（加 1 个计算收益率，所以 21 个）。"""
        close = pd.Series([100.0 + i * 0.1 for i in range(25)], dtype=float)

        result = volatility_20(close)

        # 前 20 个应该是 NaN（因为需要 20 个收益率，而第一个收益率是 NaN）
        assert all(pd.isna(result.iloc[:20]))
        # 第 21 个开始有值
        assert not pd.isna(result.iloc[20])

    def test_volatility_60_needs_60_points(self) -> None:
        """volatility_60 需要至少 60 个数据点。"""
        close = pd.Series([100.0 + i * 0.01 for i in range(65)], dtype=float)

        result = volatility_60(close)

        # 前 60 个应该是 NaN
        assert all(pd.isna(result.iloc[:60]))
        # 第 61 个开始有值
        assert not pd.isna(result.iloc[60])


class TestVolumeFactors:
    """成交量因子测试。"""

    def test_volume_ratio_formula(self) -> None:
        """volume_ratio = volume / volume.rolling(20).mean()。"""
        # 构造固定数据：前 19 个是 100，后面是变化的
        volume = pd.Series([100.0] * 19 + [200.0, 50.0, 150.0])

        result = volume_ratio(volume)

        # 手算:
        # rolling_mean[19] = mean([100] * 19 + [200]) = (1900 + 200) / 20 = 105
        # result[19] = 200 / 105 = 1.904761...
        # rolling_mean[20] = mean([100] * 18 + [200, 50]) = (1800 + 200 + 50) / 20 = 102.5
        # result[20] = 50 / 102.5 = 0.487804...
        # rolling_mean[21] = mean([100] * 17 + [200, 50, 150]) = (1700 + 400) / 20 = 105
        # result[21] = 150 / 105 = 1.428571...

        assert pd.isna(result.iloc[0])
        assert pd.isna(result.iloc[18])
        assert abs(result.iloc[19] - (200 / 105)) < 1e-10
        assert abs(result.iloc[20] - (50 / 102.5)) < 1e-10
        assert abs(result.iloc[21] - (150 / 105)) < 1e-10

    def test_volume_std_20_formula(self) -> None:
        """volume_std_20 = std(volume, 20) / mean(volume, 20)。"""
        volume = pd.Series([100.0] * 19 + [200.0, 50.0])

        result = volume_std_20(volume)

        # 手算:
        # 对于 volume[0:20] = [100] * 19 + [200]
        # mean = 105, std = sqrt(sum((x - 105)^2) / 19)
        arr = np.array([100.0] * 19 + [200.0])
        expected_cv = arr.std(ddof=1) / arr.mean()

        assert pd.isna(result.iloc[19 - 1])
        assert abs(result.iloc[19] - expected_cv) < 1e-10

    def test_obv_slope_basic(self) -> None:
        """obv_slope 基本测试。"""
        # 构造简单数据
        close = pd.Series([10.0, 11.0, 12.0, 11.0, 10.0, 9.0, 10.0, 11.0])
        volume = pd.Series([100.0, 150.0, 200.0, 120.0, 80.0, 90.0, 110.0, 130.0])

        result = obv_slope(close, volume)

        # OBV 计算:
        # price_change: NaN, 1, 1, -1, -1, -1, 1, 1
        # direction: NaN, 1, 1, -1, -1, -1, 1, 1
        # direction * volume: NaN, 150, 200, -120, -80, -90, 110, 130
        # cumsum: NaN, 150, 350, 230, 150, 60, 170, 300
        # obv_slope 需要 20 个点，这里只有 8 个，所以全部是 NaN
        assert all(pd.isna(result))

    def test_obv_slope_with_enough_data(self) -> None:
        """obv_slope 需要至少 21 个数据点（OBV 第一个值是 NaN）。"""
        # 构造 25 个数据点
        close = pd.Series([10.0 + i * 0.1 for i in range(25)], dtype=float)
        volume = pd.Series([100.0 + i for i in range(25)], dtype=float)

        result = obv_slope(close, volume)

        # OBV[0] 是 NaN（因为 diff()[0] 是 NaN）
        # OBV[1] 开始有值，所以 rolling(20) 需要到 index 20 才有 20 个有效值
        # 前 20 个应该是 NaN
        assert all(pd.isna(result.iloc[:20]))
        # 第 21 个开始有值
        assert not pd.isna(result.iloc[20])


class TestEdgeCases:
    """边界情况测试。"""

    def test_factors_handle_nan_input(self) -> None:
        """因子能处理包含 NaN 的输入。"""
        close = pd.Series([10.0, np.nan, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0])

        # 不应该抛出异常
        result = mom_5(close)
        assert isinstance(result, pd.Series)

    def test_factors_handle_constant_input(self) -> None:
        """因子能处理常量输入。"""
        close = pd.Series([10.0] * 25)

        result = mom_20(close)

        # 常量输入的动量应该是 0
        assert abs(result.iloc[20] - 0.0) < 1e-10

    def test_factors_handle_empty_series(self) -> None:
        """因子能处理空序列。"""
        close = pd.Series([], dtype=float)

        result = mom_5(close)

        assert len(result) == 0

    def test_volatility_with_zero_returns(self) -> None:
        """零收益率时波动率为 0。"""
        close = pd.Series([10.0] * 25)  # 价格不变

        result = volatility_20(close)

        # 对数收益率全为 0，标准差为 0
        assert abs(result.iloc[20] - 0.0) < 1e-10

    def test_volume_ratio_with_zero_volume(self) -> None:
        """成交量为 0 时能正常处理。"""
        volume = pd.Series([0.0] * 25)

        result = volume_ratio(volume)

        # 0 / 0 = NaN
        assert all(pd.isna(result))


class TestFactorExports:
    """测试因子导出。"""

    def test_all_factors_exported(self) -> None:
        """所有因子都在 __init__.py 中导出。"""
        from quant.features import (
            mom_5,
            mom_10,
            mom_20,
            mom_60,
            obv_slope,
            rev_5,
            rev_10,
            volatility_5,
            volatility_20,
            volatility_60,
            volume_ratio,
            volume_std_20,
        )

        # 确保所有因子都是可调用函数
        assert callable(mom_5)
        assert callable(mom_10)
        assert callable(mom_20)
        assert callable(mom_60)
        assert callable(rev_5)
        assert callable(rev_10)
        assert callable(volatility_5)
        assert callable(volatility_20)
        assert callable(volatility_60)
        assert callable(volume_ratio)
        assert callable(volume_std_20)
        assert callable(obv_slope)
