"""清洗层：把各来源的原始日线按多数裁决合成一份。

实测每个免费来源都有少量日期与其他来源对不上，而且错的日子各不相同，所以不指定「主来源」，
而是逐日、逐字段投票：

- 某个取值得到至少 2 个来源支持，并且支持数严格多于任何别的取值，才算确认。
- 只有一个来源、各说各的、或者两两打平的，记为待查，不进入回测。

「支持同一个取值」要考虑各来源保留的小数位不同（有的来源早年只给 2 位小数）：
两个数相差不超过较粗那一方最小单位的一半，才算一致。小数位按「来源 × 年份」统计，
避免把恰好以 0 结尾的数误判成低精度。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from quant import paths
from quant.data import store
from quant.data.schema import PRICE_COLUMNS

# 取值优先级：同一批一致的来源里，取小数位最多的；小数位相同再按这个顺序
PRICE_PRIORITY = ("tdx", "baostock", "sina", "tencent")
# 成交量优先取直接以 股 / 份 / 张 计的来源
VOLUME_PRIORITY = ("baostock", "sina", "tdx", "tencent")
AMOUNT_PRIORITY = ("baostock", "tdx")
VOLUME_REL_TOL = 1e-3
VOLUME_ABS_TOL = 100.0  # 以手计的来源换算回来最多差不到一手
MAX_DECIMALS = 4

OK = "ok"
SINGLE_SOURCE = "pending_single_source"
DISAGREE = "pending_disagree"
SUSPECT = "pending_suspect"
NOT_TRADING_DAY = "pending_not_trading_day"

CURATED_COLUMNS = [
    "symbol", "date", "open", "high", "low", "close", "volume", "amount",
    "n_sources", "n_agree", "volume_ok", "status",
]  # fmt: skip


def curated_path(symbol: str) -> Path:
    return paths.curated_dir() / "daily" / f"{symbol}.parquet"


def count_decimals(values: np.ndarray) -> np.ndarray:
    """每个数实际用到的小数位数（0 到 MAX_DECIMALS），空值记 0。"""
    out = np.full(values.shape, MAX_DECIMALS, dtype=np.int64)
    filled = np.zeros(values.shape, dtype=bool)
    for digits in range(MAX_DECIMALS + 1):
        scaled = values * 10**digits
        hit = ~filled & (np.abs(scaled - np.round(scaled)) < 1e-6)
        out[hit] = digits
        filled |= hit
    out[np.isnan(values)] = 0
    return out


MIN_PRECISION_SAMPLE = 20


def yearly_precision(values: pd.DataFrame) -> np.ndarray:
    """按「来源 × 年份」取用到过的最大小数位，返回与 values 同形状的数组。

    一年里样本太少时，这个估计不可靠（几个恰好以 0 结尾的价格会被当成低精度，
    进而放宽比较的容差），这时改用该来源全部历史的最大值；全部历史也太少，就按最细的精度算。
    宁可把一致误判成分歧（进入待查），不把分歧误判成一致。
    """
    decimals = pd.DataFrame(count_decimals(values.to_numpy()), index=values.index)
    counted = values.notna()
    years = values.index.year
    by_year = decimals.groupby(years).transform("max")
    enough = counted.groupby(years).transform("sum") >= MIN_PRECISION_SAMPLE
    overall = decimals.max().where(counted.sum() >= MIN_PRECISION_SAMPLE, MAX_DECIMALS)
    fallback = pd.DataFrame(
        np.broadcast_to(overall.to_numpy(), decimals.shape), index=decimals.index
    )
    return by_year.where(enough.to_numpy(), fallback).to_numpy()


def vote(
    values: pd.DataFrame, priority: tuple[str, ...], agree: np.ndarray, rank: np.ndarray | None
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """逐行投票。

    values：行是日期、列是来源；agree[i, s, t] 表示第 i 行来源 s 与 t 是否一致。
    rank：同样支持数时的优先级（越小越优先），形状同 values；None 表示只按 priority。
    返回（选中的值，支持数，是否确认，各来源是否站在胜出取值一边）。
    """
    data = values.to_numpy(dtype="float64")
    n_rows, n_src = data.shape
    present = ~np.isnan(data)
    support = (agree & present[:, :, None] & present[:, None, :]).sum(axis=2)
    support = np.where(present, support, 0)
    best = support.max(axis=1)

    score = _priority_score(values.columns, priority, data.shape, rank)
    score = np.where(present & (support == best[:, None]), score, np.inf)
    winner = score.argmin(axis=1)
    rows = np.arange(n_rows)
    chosen = np.where(best > 0, data[rows, winner], np.nan)

    # 与胜出取值不一致的来源里，最高的支持数
    with_winner = agree[rows, winner, :] & present & (best > 0)[:, None]
    rival = np.where(present & ~with_winner, support, 0).max(axis=1)
    confirmed = (best >= 2) & (best > rival)
    return chosen, best, confirmed, with_winner


def _priority_score(
    columns: pd.Index, priority: tuple[str, ...], shape: tuple, rank: np.ndarray | None
) -> np.ndarray:
    order = np.array([priority.index(c) if c in priority else len(priority) for c in columns])
    score = np.broadcast_to(order, shape).astype("float64")
    return score if rank is None else rank * 100 + score


def price_agreement(values: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """两个来源的价格是否一致。

    小数位相同的两个来源必须完全相等。小数位不同时，允许相差较粗一方的一个最小单位：
    实测通达信的指数价格是截断到 2 位而不是四舍五入（993.879 记为 993.87），
    用「半个单位」的容差会把它判成分歧。
    """
    data = values.to_numpy(dtype="float64")
    precision = yearly_precision(values)
    a, b = precision[:, :, None], precision[:, None, :]
    tolerance = np.where(a == b, 0.0, 10.0 ** (-np.minimum(a, b))) + 1e-6
    with np.errstate(invalid="ignore"):
        agree = np.abs(data[:, :, None] - data[:, None, :]) <= tolerance
    return agree, -precision.astype("float64")  # 小数位越多越优先


def volume_agreement(values: pd.DataFrame) -> np.ndarray:
    data = values.to_numpy(dtype="float64")
    a, b = data[:, :, None], data[:, None, :]
    with np.errstate(invalid="ignore"):
        diff = np.abs(a - b)
        return (diff <= VOLUME_ABS_TOL) | (diff <= VOLUME_REL_TOL * np.maximum(a, b))


@dataclass
class CurateReport:
    symbol: str
    rows: int = 0
    sources: list[str] = field(default_factory=list)
    status_counts: dict[str, int] = field(default_factory=dict)
    volume_unconfirmed: int = 0
    first: str | None = None
    last: str | None = None

    @property
    def pending(self) -> int:
        return sum(v for k, v in self.status_counts.items() if k != OK)


def curate_frames(
    symbol: str, raw: pd.DataFrame, trading_days: pd.DatetimeIndex | None
) -> pd.DataFrame:
    """raw 是各来源日线拼在一起的长表（含 source 列）。返回清洗后的表。"""
    if raw.empty:
        return pd.DataFrame(columns=CURATED_COLUMNS)
    wide = {
        column: raw.pivot(index="date", columns="source", values=column)
        for column in [*PRICE_COLUMNS, "volume", "amount"]
    }
    index = wide["close"].index
    sources = wide["close"].columns
    for column in wide:
        wide[column] = wide[column].reindex(columns=sources)
    present = wide["close"].notna() | wide["open"].notna()
    out = pd.DataFrame({"symbol": symbol, "date": index})
    n_rows = len(index)
    confirmed_all = np.ones(n_rows, dtype=bool)
    agree_min = np.full(n_rows, 99)
    in_majority = np.ones((n_rows, len(sources)), dtype=bool)
    precision_sum = np.zeros((n_rows, len(sources)))
    for column in PRICE_COLUMNS:
        agree, rank = price_agreement(wide[column])
        chosen, best, confirmed, with_winner = vote(wide[column], PRICE_PRIORITY, agree, rank)
        out[column] = chosen
        confirmed_all &= confirmed
        agree_min = np.minimum(agree_min, best)
        in_majority &= with_winner
        precision_sum += rank
    # 开高低收尽量取自同一个来源：分别投票会把不同小数位的数拼在一起，
    # 出现「最高价 3225.39 低于开盘价 3225.393」这种拼出来的矛盾
    score = np.where(
        in_majority,
        _priority_score(sources, PRICE_PRIORITY, in_majority.shape, precision_sum),
        np.inf,
    )
    donor = score.argmin(axis=1)
    has_donor = in_majority.any(axis=1)
    rows = np.arange(n_rows)
    for column in PRICE_COLUMNS:
        data = wide[column].to_numpy(dtype="float64")
        out[column] = np.where(has_donor, data[rows, donor], out[column].to_numpy())
    volume, _, volume_ok, _ = vote(
        wide["volume"], VOLUME_PRIORITY, volume_agreement(wide["volume"]), None
    )
    out["volume"] = volume
    amount = pd.Series(np.nan, index=index)
    for source in AMOUNT_PRIORITY:
        if source in wide["amount"].columns:
            amount = amount.fillna(wide["amount"][source])
    out["amount"] = amount.to_numpy()
    out["n_sources"] = present.sum(axis=1).to_numpy()
    out["n_agree"] = agree_min
    out["volume_ok"] = volume_ok

    prices = out[PRICE_COLUMNS]
    suspect = (
        prices.isna().any(axis=1)
        | (prices <= 0).any(axis=1)
        | (out["high"] + 1e-9 < prices.max(axis=1))
        | (out["low"] - 1e-9 > prices.min(axis=1))
    ).to_numpy()
    status = np.where(confirmed_all, OK, DISAGREE).astype(object)
    status[out["n_sources"].to_numpy() < 2] = SINGLE_SOURCE
    status[confirmed_all & suspect] = SUSPECT
    if trading_days is not None:
        status[~index.isin(trading_days)] = NOT_TRADING_DAY
    out["status"] = status
    return out[CURATED_COLUMNS].sort_values("date").reset_index(drop=True)


def curate_symbol(symbol: str, trading_days: pd.DatetimeIndex | None = None) -> CurateReport:
    raw = store.read_daily(symbol)
    frame = curate_frames(symbol, raw, trading_days)
    report = CurateReport(symbol=symbol)
    if frame.empty:
        return report
    target = curated_path(symbol)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".parquet.part")
    frame.to_parquet(partial, index=False)
    partial.replace(target)
    report.rows = len(frame)
    report.sources = sorted(raw["source"].unique())
    report.status_counts = frame["status"].value_counts().to_dict()
    report.volume_unconfirmed = int((~frame["volume_ok"] & (frame["status"] == OK)).sum())
    report.first = frame["date"].min().strftime("%Y-%m-%d")
    report.last = frame["date"].max().strftime("%Y-%m-%d")
    return report


def read_curated(symbol: str, only_ok: bool = True) -> pd.DataFrame:
    target = curated_path(symbol)
    if not target.exists():
        return pd.DataFrame(columns=CURATED_COLUMNS)
    frame = pd.read_parquet(target)
    return frame[frame["status"] == OK].reset_index(drop=True) if only_ok else frame
