"""因子库：精选 10-20 个只依赖 OHLCV 的因子。

从 Alpha158 表达式清单中精选，只使用 OHLCV 数据（不需要财务、分钟线等）。

因子分类：
- 动量类 (momentum): mom_5, mom_10, mom_20, mom_60
- 反转类 (reversal): rev_5, rev_10
- 波动类 (volatility): volatility_5, volatility_20, volatility_60
- 成交量类 (volume): volume_ratio, volume_std_20, obv_slope

使用示例:
    >>> from quant.features import mom_20, volatility_20
    >>> import pandas as pd
    >>> close = pd.Series([10, 11, 12, 13, 14, 15])
    >>> mom_20(close)  # 需要至少 20 个数据点
"""

from __future__ import annotations

# 动量类因子
from quant.features.momentum import (
    mom_5,
    mom_10,
    mom_20,
    mom_60,
)

# 反转类因子
from quant.features.reversal import (
    rev_5,
    rev_10,
)

# 波动类因子
from quant.features.volatility import (
    volatility_5,
    volatility_20,
    volatility_60,
)

# 成交量类因子
from quant.features.volume import (
    obv_slope,
    volume_ratio,
    volume_std_20,
)

__all__ = [
    # 动量类
    "mom_5",
    "mom_10",
    "mom_20",
    "mom_60",
    # 反转类
    "rev_5",
    "rev_10",
    # 波动类
    "volatility_5",
    "volatility_20",
    "volatility_60",
    # 成交量类
    "volume_ratio",
    "volume_std_20",
    "obv_slope",
]
