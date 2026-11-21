"""账户日志。

每个账户一个目录：
- account.json：建账时写定的配置（模式、策略参数、初始资金、起始日），之后不改。
- journal.jsonl：每处理完一个交易日追加一行，包含当日记录、处理后的账户状态、以及当日的外部输入
  （导入的成交、资金进出、现金修正）。只追加，不改写。
- inputs/：等待处理的外部输入（实盘成交、资金进出），按日期存放。

账户的当前状态永远从日志最后一行恢复。任何一天的结果都可以用日志里记下的输入重新算一遍来核对。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from quant import paths
from quant.backtest.account import Account, Fill
from quant.backtest.simulator import SimConfig, Simulator
from quant.config import CostModel, Universe
from quant.market import MarketData
from quant.strategy.etf_rotation import EtfRotation

PAPER, LIVE = "paper", "live"


class LedgerError(RuntimeError):
    pass


@dataclass
class AccountConfig:
    name: str
    mode: str
    initial_cash: float
    start: str  # 第一个要处理的交易日
    strategy: dict  # EtfRotation 的参数
    sim: dict = field(default_factory=lambda: asdict(SimConfig()))
    created: str = ""

    def build_strategy(self, universe: Universe) -> EtfRotation:
        return EtfRotation(universe.symbols, **self.strategy)


@dataclass
class DayInputs:
    """某个交易日来自外部的输入。fills 为 None 表示「没有提供」，空列表表示「确认当天没有成交」。"""

    fills: list[dict] | None = None
    deposit: float = 0.0
    adjustment: float = 0.0
    note: str = ""


def account_dir(name: str) -> Path:
    if not name or any(c in name for c in '\\/:*?"<>| '):
        raise LedgerError(f"账户名不能包含空格或特殊字符：{name!r}")
    return paths.accounts_dir() / name


def create_account(config: AccountConfig) -> Path:
    if config.mode not in (PAPER, LIVE):
        raise LedgerError(f"模式只能是 {PAPER} 或 {LIVE}")
    folder = account_dir(config.name)
    if (folder / "account.json").exists():
        raise LedgerError(f"账户 {config.name} 已经存在，不会覆盖")
    if config.initial_cash <= 0:
        raise LedgerError("初始资金必须为正")
    EtfRotation(["X"], **config.strategy)  # 参数不合法时在这里就报错
    folder.mkdir(parents=True, exist_ok=True)
    config.created = datetime.now().isoformat(timespec="seconds")
    (folder / "account.json").write_text(
        json.dumps(asdict(config), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return folder


def load_config(name: str) -> AccountConfig:
    target = account_dir(name) / "account.json"
    if not target.exists():
        raise LedgerError(f"没有名为 {name} 的账户")
    return AccountConfig(**json.loads(target.read_text(encoding="utf-8")))


def list_accounts() -> list[str]:
    root = paths.accounts_dir()
    return sorted(p.parent.name for p in root.glob("*/account.json")) if root.exists() else []


# ---------------------------------------------------------------- 日志


def journal_path(name: str) -> Path:
    return account_dir(name) / "journal.jsonl"


def read_journal(name: str) -> list[dict]:
    target = journal_path(name)
    if not target.exists():
        return []
    entries = []
    for number, line in enumerate(target.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise LedgerError(f"{target} 第 {number} 行损坏：{exc}") from None
    dates = [e["date"] for e in entries]
    if dates != sorted(set(dates)):
        raise LedgerError(f"{target} 里的日期不是严格递增的，日志可能被改动过")
    return entries


def append_journal(name: str, entry: dict) -> None:
    target = journal_path(name)
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()


def load_account(name: str, config: AccountConfig | None = None) -> Account:
    entries = read_journal(name)
    if entries:
        return Account.from_dict(entries[-1]["state"])
    return Account.open((config or load_config(name)).initial_cash)


# ---------------------------------------------------------------- 外部输入


def inputs_path(name: str, day: str) -> Path:
    return account_dir(name) / "inputs" / f"{day}.json"


def read_inputs(name: str, day: str) -> DayInputs:
    target = inputs_path(name, day)
    if not target.exists():
        return DayInputs()
    return DayInputs(**json.loads(target.read_text(encoding="utf-8")))


def write_inputs(name: str, day: str, inputs: DayInputs) -> Path:
    if day in {e["date"] for e in read_journal(name)}:
        raise LedgerError(f"{day} 已经处理完并记入日志，不能再改当天的输入")
    target = inputs_path(name, day)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(asdict(inputs), ensure_ascii=False, indent=2), encoding="utf-8")
    return target


# ---------------------------------------------------------------- 推进与核对


def make_simulator(
    config: AccountConfig, market: MarketData, universe: Universe, costs: CostModel
) -> Simulator:
    return Simulator(
        market, universe, costs, config.build_strategy(universe), SimConfig(**config.sim)
    )


class NeedsFills(LedgerError):
    """实盘账户在有挂起委托的交易日必须先导入成交，或明确确认当天没有成交。"""


def _step(simulator: Simulator, account: Account, day: pd.Timestamp, mode: str, inputs: DayInputs):
    broker_fills = None
    if mode == LIVE:
        if inputs.fills is None and account.pending:
            raise NeedsFills(
                f"{day:%Y-%m-%d} 有 {len(account.pending)} 笔委托在等待结果。"
                "请先用 quant fills-import 导入当天的成交；当天确实没有成交的话，用 quant fills-none 确认。"
            )
        broker_fills = [Fill(**f) for f in (inputs.fills or [])]
    return simulator.step(
        account, day, broker_fills=broker_fills, deposit=inputs.deposit,
        adjustment=inputs.adjustment,
    )  # fmt: skip


def advance(
    name: str,
    upto: pd.Timestamp,
    market: MarketData,
    universe: Universe,
    costs: CostModel,
    code: str = "",
) -> list[dict]:
    """把账户推进到 upto（含），返回新追加的日志条目。已经处理过的日子不会重算。"""
    config = load_config(name)
    account = load_account(name, config)
    simulator = make_simulator(config, market, universe, costs)
    first = pd.Timestamp(config.start)
    after = pd.Timestamp(account.last_day) if account.last_day else first - pd.Timedelta(days=1)
    days = market.trading_days[(market.trading_days > after) & (market.trading_days <= upto)]
    days = days[days >= first]
    added = []
    for day in days:
        key = f"{day:%Y-%m-%d}"
        inputs = read_inputs(name, key)
        record = _step(simulator, account, day, config.mode, inputs)
        entry = {
            "date": key,
            "record": record.to_dict(),
            "state": account.to_dict(),
            "inputs": asdict(inputs),
            "meta": {"written_at": datetime.now().isoformat(timespec="seconds"), "code": code},
        }
        append_journal(name, entry)
        added.append(entry)
    return added


@dataclass
class Mismatch:
    date: str
    field: str
    journal: object
    replay: object

    def __str__(self) -> str:
        return f"{self.date} {self.field}：日志里是 {self.journal}，重算得到 {self.replay}"


def verify(
    name: str, market: MarketData, universe: Universe, costs: CostModel, limit: int = 10
) -> list[Mismatch]:
    """用现在的数据和代码，按日志里记下的输入从头重算一遍，逐日与日志比对。

    完全一致说明：代码没有用到未来数据、历史数据没有被来源改写、日志没有被改动。
    不一致时返回最早的若干处差异。
    """
    config = load_config(name)
    entries = read_journal(name)
    account = Account.open(config.initial_cash)
    simulator = make_simulator(config, market, universe, costs)
    found: list[Mismatch] = []
    for entry in entries:
        day = pd.Timestamp(entry["date"])
        inputs = DayInputs(**entry["inputs"])
        try:
            record = _step(simulator, account, day, config.mode, inputs).to_dict()
        except Exception as exc:  # noqa: BLE001 重算失败本身就是一种不一致
            found.append(Mismatch(entry["date"], "重算失败", "-", f"{type(exc).__name__}: {exc}"))
            break
        for key, value in entry["record"].items():
            if _differs(value, record.get(key)):
                found.append(Mismatch(entry["date"], key, value, record.get(key)))
        if _differs(entry["state"], account.to_dict()):
            found.append(Mismatch(entry["date"], "账户状态", "见日志", "与重算不同"))
        if len(found) >= limit:
            break
    return found[:limit]


def _differs(a: object, b: object) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) > 1e-9 * max(1.0, abs(float(a)))
        except (TypeError, ValueError):
            return True
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() != b.keys() or any(_differs(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) != len(b) or any(_differs(x, y) for x, y in zip(a, b, strict=True))
    return a != b


def nav_series(entries: list[dict], start: str) -> pd.Series:
    index = [
        pd.Timestamp(start) - pd.Timedelta(days=1),
        *[pd.Timestamp(e["date"]) for e in entries],
    ]
    return pd.Series([1.0, *[e["record"]["nav"] for e in entries]], index=pd.DatetimeIndex(index))
