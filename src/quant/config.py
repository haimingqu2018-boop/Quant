"""读取并校验 config 目录下的配置。配置错误在这里就报出来，不带到计算里去。"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from quant import paths
from quant.data.schema import KINDS
from quant.data.symbols import Symbol


class ConfigError(ValueError):
    pass


def _read(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"找不到配置文件：{path}")
    with open(path, "rb") as handle:
        return tomllib.load(handle)


def _ratio(value: object, name: str, upper: float = 1.0) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool) or not 0 <= value <= upper:
        raise ConfigError(f"{name} 应是 0 到 {upper} 之间的小数，实际为 {value!r}")
    return float(value)


def _positive_ratio(value: object, name: str) -> float:
    out = _ratio(value, name)
    if out <= 0:
        raise ConfigError(f"{name} 必须大于 0")
    return out


# ---------------------------------------------------------------- 标的池


@dataclass(frozen=True)
class Instrument:
    symbol: str
    kind: str
    asset_class: str
    t0: bool
    limits: tuple[tuple[date, float], ...]  # (生效日期, 涨跌幅限制)，按日期升序
    t0_from: date | None = None  # 当天可卖的起始日期；None 表示一直如此（t0 为 True 时）

    def limit_pct(self, day: date) -> float:
        current = None
        for start, pct in self.limits:
            if start <= day:
                current = pct
        if current is None:
            raise ConfigError(f"{self.symbol} 在 {day} 没有适用的涨跌幅限制")
        return current

    def same_day_sellable(self, day: date) -> bool:
        if not self.t0:
            return False
        return self.t0_from is None or day >= self.t0_from


@dataclass(frozen=True)
class Universe:
    instruments: dict[str, Instrument]
    benchmark: str
    benchmark_kind: str

    @property
    def symbols(self) -> list[str]:
        return list(self.instruments)

    def kind_of(self, symbol: str) -> str:
        if symbol == self.benchmark:
            return self.benchmark_kind
        return self.instruments[symbol].kind


def load_universe(path: Path | None = None) -> Universe:
    """加载标的池配置。

    支持 [[etf]] 和 [[stock]] 段。
    """
    path = path or paths.config_dir() / "universe_etf.toml"
    raw = _read(path)
    instruments: dict[str, Instrument] = {}

    # 解析 [[etf]] 段（kind 默认为 "fund"）
    _parse_instruments(raw.get("etf", []), instruments, default_kind="fund")

    # 解析 [[stock]] 段（kind 默认为 "stock"）
    _parse_instruments(raw.get("stock", []), instruments, default_kind="stock")

    if not instruments:
        raise ConfigError(f"{path} 里没有任何标的")
    benchmark = raw.get("benchmark") or {}
    if "symbol" not in benchmark:
        raise ConfigError("没有配置业绩基准")
    kind = benchmark.get("kind", "index")
    for name in [kind, *(i.kind for i in instruments.values())]:
        if name not in KINDS:
            raise ConfigError(f"未知品种：{name}")
    return Universe(instruments, str(Symbol.parse(benchmark["symbol"])), kind)


def _parse_instruments(
    items: list[dict],
    instruments: dict[str, Instrument],
    *,
    default_kind: str,
) -> None:
    """解析标的池配置项并添加到 instruments 字典。"""
    for item in items:
        symbol = str(Symbol.parse(item["symbol"]))
        if symbol in instruments:
            raise ConfigError(f"标的池里 {symbol} 重复")
        limits = []
        for rule in item.get("limit", []):
            limits.append((date.fromisoformat(rule["from"]), _ratio(rule["pct"], "涨跌幅限制")))
        if not limits:
            raise ConfigError(f"{symbol} 没有配置涨跌幅限制")
        if limits != sorted(limits):
            raise ConfigError(f"{symbol} 的涨跌幅限制没有按生效日期排列")
        if not isinstance(item.get("t0"), bool):
            raise ConfigError(f"{symbol} 的 t0 应是 true 或 false")
        t0_from = date.fromisoformat(item["t0_from"]) if "t0_from" in item else None
        instruments[symbol] = Instrument(
            symbol=symbol,
            kind=item.get("kind", default_kind),
            asset_class=str(item.get("asset_class", "")),
            t0=item["t0"],
            limits=tuple(limits),
            t0_from=t0_from,
        )


# ---------------------------------------------------------------- 成本


@dataclass(frozen=True)
class FeeSchedule:
    commission_rate: float
    commission_min: float
    stamp_duty_rate: float  # 仅卖出
    transfer_fee_rate: float  # 买卖都收


@dataclass(frozen=True)
class CostModel:
    fees: dict[str, FeeSchedule]
    slippage_rate: float
    max_participation: float

    def with_changes(self, **changes: object) -> CostModel:
        """敏感性分析用：返回改了个别参数的副本。fees 的键可写成 fund.commission_min 这种形式。"""
        fees = dict(self.fees)
        top = {"slippage_rate": self.slippage_rate, "max_participation": self.max_participation}
        for key, value in changes.items():
            if key in top:
                top[key] = float(value)
                continue
            kind, _, field = key.partition(".")
            if kind not in fees or field not in FeeSchedule.__dataclass_fields__:
                raise ConfigError(f"未知的成本参数：{key}")
            fees[kind] = FeeSchedule(**{**fees[kind].__dict__, field: float(value)})
        return CostModel(fees, **top)


def load_costs(path: Path | None = None) -> CostModel:
    raw = _read(path or paths.config_dir() / "costs.toml")
    fees = {}
    for kind in ("fund", "stock", "cbond"):
        section = raw.get(kind)
        if section is None:
            raise ConfigError(f"成本配置缺少 [{kind}]")
        minimum = section.get("commission_min")
        if (
            isinstance(minimum, bool)
            or not isinstance(minimum, int | float)
            or not 0 <= minimum < float("inf")
        ):
            raise ConfigError(f"{kind}.commission_min 应是非负数")
        fees[kind] = FeeSchedule(
            commission_rate=_ratio(section.get("commission_rate"), f"{kind}.commission_rate", 0.01),
            commission_min=float(minimum),
            stamp_duty_rate=_ratio(section.get("stamp_duty_rate"), f"{kind}.stamp_duty_rate", 0.01),
            transfer_fee_rate=_ratio(
                section.get("transfer_fee_rate"), f"{kind}.transfer_fee_rate", 0.01
            ),
        )
    execution = raw.get("execution") or {}
    return CostModel(
        fees=fees,
        slippage_rate=_ratio(execution.get("slippage_rate"), "slippage_rate", 0.05),
        max_participation=_ratio(execution.get("max_participation"), "max_participation"),
    )


# ---------------------------------------------------------------- 存进账户配置里的快照


def universe_to_dict(universe: Universe) -> dict:
    return {
        "benchmark": universe.benchmark,
        "benchmark_kind": universe.benchmark_kind,
        "instruments": [
            {
                "symbol": i.symbol,
                "kind": i.kind,
                "asset_class": i.asset_class,
                "t0": i.t0,
                "t0_from": i.t0_from.isoformat() if i.t0_from else None,
                "limits": [[start.isoformat(), pct] for start, pct in i.limits],
            }
            for i in universe.instruments.values()
        ],
    }


_UNIVERSE_KEYS = {"benchmark", "benchmark_kind", "instruments"}
_INSTRUMENT_KEYS = {"symbol", "kind", "asset_class", "t0", "t0_from", "limits"}


def universe_from_dict(data: dict) -> Universe:
    """多出不认识的键时报错：写错的键不能悄悄留在账户配置里没人读。"""
    unknown = sorted(set(data) - _UNIVERSE_KEYS)
    if unknown:
        raise ConfigError(f"标的池配置里有不认识的项：{unknown}")
    if not isinstance(data.get("instruments"), list) or not data["instruments"]:
        raise ConfigError("标的池里没有任何证券")
    instruments = {}
    for item in data["instruments"]:
        if not isinstance(item, dict) or set(item) - _INSTRUMENT_KEYS:
            raise ConfigError(f"标的池里有一项写得不对：{item!r}")
        if item["kind"] not in KINDS or not isinstance(item["t0"], bool):
            raise ConfigError(f"{item['symbol']} 的品种或 t0 写得不对")
        limits = tuple((date.fromisoformat(s), _ratio(p, "涨跌幅限制")) for s, p in item["limits"])
        if not limits or list(limits) != sorted(limits):
            raise ConfigError(f"{item['symbol']} 的涨跌幅限制为空或没有按生效日期排列")
        instruments[item["symbol"]] = Instrument(
            symbol=item["symbol"],
            kind=item["kind"],
            asset_class=item["asset_class"],
            t0=item["t0"],
            limits=limits,
            t0_from=date.fromisoformat(item["t0_from"]) if item.get("t0_from") else None,
        )
    return Universe(instruments, data["benchmark"], data["benchmark_kind"])


def costs_to_dict(costs: CostModel) -> dict:
    return {
        "fees": {kind: dict(schedule.__dict__) for kind, schedule in costs.fees.items()},
        "slippage_rate": costs.slippage_rate,
        "max_participation": costs.max_participation,
    }


def costs_from_dict(data: dict) -> CostModel:
    """多出不认识的键、数值不在合理范围时报错：写错的键不能悄悄留在配置里没人读。

    范围与 load_costs 相同（三个费率在 0 到 0.01 之间）：把「万 2.5」敲成 2.5 这种错在这里拦下。
    """
    unknown = sorted(set(data) - {"fees", "slippage_rate", "max_participation"})
    if unknown:
        raise ConfigError(f"费率配置里有不认识的项：{unknown}（各品种的费率在 fees 下面）")
    fees = {}
    for kind, values in data["fees"].items():
        if kind not in KINDS:
            raise ConfigError(f"费率配置里有未知品种：{kind}")
        if not isinstance(values, dict) or set(values) != set(FeeSchedule.__dataclass_fields__):
            raise ConfigError(
                f"fees.{kind} 应当恰好有这几项：{list(FeeSchedule.__dataclass_fields__)}"
            )
        minimum = values["commission_min"]
        if (
            isinstance(minimum, bool)
            or not isinstance(minimum, int | float)
            or not 0 <= minimum < float("inf")
        ):
            raise ConfigError(f"fees.{kind}.commission_min 应是不小于 0 的数，实际为 {minimum!r}")
        fees[kind] = FeeSchedule(
            commission_min=float(minimum),
            **{
                name: _ratio(values[name], f"fees.{kind}.{name}", 0.01)
                for name in ("commission_rate", "stamp_duty_rate", "transfer_fee_rate")
            },
        )
    return CostModel(
        fees=fees,
        slippage_rate=_ratio(data["slippage_rate"], "slippage_rate", 0.05),
        max_participation=_positive_ratio(data["max_participation"], "max_participation"),
    )


def merge_universes(base: Universe, others: list[Universe]) -> Universe:
    """数据更新用的并集：全局标的池加上各账户建账时写定的标的。

    - 合并时自动去重（相同 symbol 保留 base 的版本）
    - benchmark 取 base 的，不要求 others 一致
    """
    instruments = dict(base.instruments)
    for other in others:
        for symbol, instrument in other.instruments.items():
            instruments.setdefault(symbol, instrument)
    return Universe(instruments, base.benchmark, base.benchmark_kind)
