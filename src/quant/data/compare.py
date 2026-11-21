"""多来源交叉核对：同一只证券的日线在各来源之间逐日比较。

免费数据源没有质量承诺，交叉核对是发现错误的主要手段。
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from quant.data.schema import PRICE_COLUMNS

# 价格允许的差异：各来源保留的小数位不同（指数有的 2 位有的 3 位）
PRICE_TOLERANCE = 0.0051
# 成交量允许的相对差异：有的来源以“手”为单位，换算回来会损失尾数
VOLUME_TOLERANCE = 0.001


@dataclass
class PairResult:
    reference: str
    other: str
    common_days: int
    only_reference: int
    only_other: int
    price_mismatch_days: int
    max_price_diff: float
    volume_mismatch_days: int
    first_mismatch: str | None

    @property
    def consistent(self) -> bool:
        return self.price_mismatch_days == 0 and self.volume_mismatch_days == 0


def compare_pair(reference: pd.DataFrame, other: pd.DataFrame) -> PairResult:
    """只比较两边日期范围重叠的部分；重叠区间内一边有、一边没有的交易日单独计数。"""
    ref_name, other_name = reference["source"].iloc[0], other["source"].iloc[0]
    low = max(reference["date"].min(), other["date"].min())
    high = min(reference["date"].max(), other["date"].max())
    a = reference[reference["date"].between(low, high)].set_index("date")
    b = other[other["date"].between(low, high)].set_index("date")
    common = a.index.intersection(b.index)
    pa, pb = a.loc[common, PRICE_COLUMNS], b.loc[common, PRICE_COLUMNS]
    price_diff = (pa - pb).abs()
    # 一边有价格、一边为空，也算不一致
    price_bad = (price_diff.max(axis=1) > PRICE_TOLERANCE) | (pa.isna() != pb.isna()).any(axis=1)
    volume_a, volume_b = a.loc[common, "volume"], b.loc[common, "volume"]
    scale = pd.concat([volume_a, volume_b], axis=1).max(axis=1).clip(lower=1)
    # 以“手”为单位的来源换算后最多差一手，小成交量时不能只看相对差异
    volume_bad = ((volume_a - volume_b).abs() / scale > VOLUME_TOLERANCE) & (
        (volume_a - volume_b).abs() > 100
    )
    bad_days = common[(price_bad | volume_bad).to_numpy()]
    return PairResult(
        reference=ref_name,
        other=other_name,
        common_days=len(common),
        only_reference=len(a.index.difference(b.index)),
        only_other=len(b.index.difference(a.index)),
        price_mismatch_days=int(price_bad.sum()),
        max_price_diff=float(price_diff.max().max()) if len(common) else 0.0,
        volume_mismatch_days=int(volume_bad.sum()),
        first_mismatch=bad_days.min().strftime("%Y-%m-%d") if len(bad_days) else None,
    )


def compare_all(frames: dict[str, pd.DataFrame], reference: str) -> list[PairResult]:
    base = frames[reference]
    return [compare_pair(base, frame) for name, frame in frames.items() if name != reference]
