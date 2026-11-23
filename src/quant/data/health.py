"""数据来源健康度监控。

监控每个数据源的：
- 完整率：过去 N 天里，该源有数据的交易日占比
- 时效性：数据到达时间与预期时间的差距
- 一致性：与其他源的同日数据偏差

健康度报告在日报中输出，异常时告警。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from quant import paths
from quant.data import store


@dataclass
class SourceHealth:
    """某个数据源的健康度指标。"""

    source: str
    completeness: float  # 完整率 0-1
    last_updated: pd.Timestamp | None  # 最后更新时间
    staleness_days: int  # 数据陈旧天数
    deviation: float | None  # 与其他源的平均偏差
    problem_symbols: list[str]  # 有问题的证券代码

    @property
    def healthy(self) -> bool:
        """是否健康（全部指标在阈值内）。"""
        config = health_config()
        if self.completeness < config["min_completeness"]:
            return False
        if self.staleness_days > config["max_staleness_days"]:
            return False
        if self.deviation is not None and self.deviation > config["max_deviation"]:
            return False
        return True

    def summary(self) -> str:
        """一句话总结。"""
        status = "正常" if self.healthy else "异常"
        parts = [
            f"{self.source}: {status}",
            f"完整率 {self.completeness:.1%}",
            f"最后更新 {self.last_updated:%Y-%m-%d %H:%M}" if self.last_updated else "无更新",
        ]
        if self.deviation is not None:
            parts.append(f"偏差 {self.deviation:.2%}")
        if self.problem_symbols:
            parts.append(f"问题标的 {len(self.problem_symbols)} 只")
        return "，".join(parts)


def health_config() -> dict:
    """健康度阈值配置。"""
    import tomllib

    config_path = paths.config_dir() / "data_health.toml"
    if not config_path.exists():
        # 默认配置
        return {
            "min_completeness": 0.95,
            "max_staleness_days": 3,
            "max_deviation": 0.05,
            "lookback_days": 60,
        }
    with open(config_path, "rb") as f:
        raw = tomllib.load(f)
    return raw.get("health", {})


def check_source_health(
    source: str,
    symbols: list[str],
    end_date: date,
    reference_source: str | None = None,
) -> SourceHealth:
    """检查某个数据源的健康度。

    reference_source: 用于比对一致性的参考源（默认用主源）
    """
    config = health_config()
    lookback = config.get("lookback_days", 60)
    start_date = end_date - timedelta(days=lookback)

    # 统计完整率
    total_days = len(pd.bdate_range(start_date, end_date))
    complete_count = 0
    problem_symbols = []

    for symbol in symbols:
        try:
            data = store.read_daily(symbol, source)
            if data is not None and len(data) > 0:
                # 只使用 end_date 之前的数据
                data = data[data["date"] <= pd.Timestamp(end_date)]
                data = data[data["date"] >= pd.Timestamp(start_date)]
                if data.empty:
                    problem_symbols.append(symbol)
                    continue
                dates_with_data = set(data["date"].dt.date)
                expected_dates = set(pd.bdate_range(start_date, end_date).date)
                missing = expected_dates - dates_with_data
                if len(missing) > total_days * (1 - config["min_completeness"]):
                    problem_symbols.append(symbol)
                else:
                    complete_count += 1
            else:
                problem_symbols.append(symbol)
        except Exception:
            problem_symbols.append(symbol)

    completeness = complete_count / len(symbols) if symbols else 0.0

    # 统计时效性：使用最后一个有数据的交易日
    last_updated = None
    staleness = 999
    if symbols:
        try:
            data = store.read_daily(symbols[0], source)
            if data is not None and not data.empty:
                data = data[data["date"] <= pd.Timestamp(end_date)]
                if not data.empty:
                    last_date = data["date"].max()
                    if pd.notna(last_date):
                        staleness = (pd.Timestamp(end_date) - last_date).days
                        last_updated = last_date
        except Exception:
            pass

    # 统计一致性（与参考源比对）
    deviation = None
    if reference_source and reference_source != source:
        deviations = []
        for symbol in symbols[:10]:  # 只检查前 10 只，避免太慢
            try:
                data1 = store.read_daily(symbol, source)
                data2 = store.read_daily(symbol, reference_source)
                if data1 is not None and data2 is not None and not data1.empty and not data2.empty:
                    data1 = data1[
                        (data1["date"] >= pd.Timestamp(start_date))
                        & (data1["date"] <= pd.Timestamp(end_date))
                    ]
                    data2 = data2[
                        (data2["date"] >= pd.Timestamp(start_date))
                        & (data2["date"] <= pd.Timestamp(end_date))
                    ]
                    if data1.empty or data2.empty:
                        continue
                    merged = pd.merge(
                        data1[["date", "close"]],
                        data2[["date", "close"]],
                        on="date",
                        suffixes=("_1", "_2"),
                    )
                    if not merged.empty:
                        diff = ((merged["close_1"] - merged["close_2"]) / merged["close_2"]).abs()
                        deviations.append(diff.mean())
            except Exception:
                pass
        if deviations:
            deviation = sum(deviations) / len(deviations)

    return SourceHealth(
        source=source,
        completeness=completeness,
        last_updated=last_updated,
        staleness_days=staleness,
        deviation=deviation,
        problem_symbols=problem_symbols,
    )


def check_all_sources(
    symbols: list[str],
    end_date: date,
    sources: list[str] | None = None,
) -> dict[str, SourceHealth]:
    """检查所有数据源的健康度，返回 {source_name: SourceHealth}。"""
    if sources is None:
        sources = ["tdx", "baostock", "sina"]

    results = {}
    for source in sources:
        # 用第一个源作为参考
        ref = sources[0] if source != sources[0] else (sources[1] if len(sources) > 1 else None)
        h = check_source_health(source, symbols, end_date, reference_source=ref)
        results[source] = h

    return results


def health_report(
    symbols: list[str],
    end_date: date,
    sources: list[str] | None = None,
) -> str:
    """生成健康度报告文本。"""
    results = check_all_sources(symbols, end_date, sources)
    lines = ["数据源健康度："]
    for r in results.values():
        status = "✓" if r.healthy else "✗"
        lines.append(f"  {status} {r.summary()}")
    return "\n".join(lines)
