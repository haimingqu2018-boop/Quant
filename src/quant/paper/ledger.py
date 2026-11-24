"""账户日志。

每个账户一个目录：
- account.json：建账时写定的全部配置：模式、策略参数、初始资金、起始日，以及当时的标的池和费率。
  之后不改。全局的标的池或费率文件日后有变动，不影响已有账户；要用新的设定就另建一个账户。
- journal.jsonl：每处理完一个交易日追加一行，包含当日记录、处理后的账户状态、以及当日的外部输入
  （导入的成交、资金进出、现金修正）。只追加，不改写。
- inputs/：等待处理的外部输入（实盘成交、资金进出），按日期存放。

账户的当前状态永远从日志最后一行恢复。任何一天的结果都可以用日志里记下的输入重新算一遍来核对。

核对不一致时（最常见的原因是数据源改写了历史数据），账户会停下来。查明原因后可以「重新定基」：
在日志里追加一条标记，声明从这一天起以日志里的状态为准，之前的差异不再追究。标记本身留在日志里。
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

import pandas as pd

from quant import config as config_module
from quant import paths
from quant.backtest.account import Account, Fill
from quant.backtest.simulator import SimConfig, Simulator
from quant.config import CostModel, Universe
from quant.market import MarketData
from quant.risk import overlay as risk_overlay
from quant.strategy import etf_rotation as strategies

PAPER, LIVE = "paper", "live"


class LedgerError(RuntimeError):
    pass


@dataclass
class AccountConfig:
    name: str
    mode: str
    initial_cash: float
    start: str  # 第一个要处理的交易日
    strategy: dict  # 策略的「类型 + 参数」；没有 type 时是 rotation（见 quant.strategy.etf_rotation.build）
    sim: dict = field(default_factory=lambda: asdict(SimConfig()))
    universe: dict = field(default_factory=dict)  # 建账时的标的池
    costs: dict = field(default_factory=dict)  # 建账时的费率与成交假设
    risk: dict = field(
        default_factory=dict
    )  # 风险覆盖层的规则；空的就是全部不启用（见 quant.risk.overlay）
    created: str = ""

    def build_universe(self) -> Universe:
        if not self.universe:
            raise LedgerError(f"账户 {self.name} 的配置里没有标的池，无法运行")
        return config_module.universe_from_dict(self.universe)

    def build_costs(self) -> CostModel:
        if not self.costs:
            raise LedgerError(f"账户 {self.name} 的配置里没有费率，无法运行")
        return config_module.costs_from_dict(self.costs)

    def build_strategy(self):
        return strategies.build(self.build_universe().symbols, self.strategy)

    def build_overlay(self) -> risk_overlay.Overlay:
        return risk_overlay.from_dict(self.risk)


@dataclass
class DayInputs:
    """某个交易日来自外部的输入。fills 为 None 表示「没有提供」，空列表表示「确认当天没有成交」。"""

    fills: list[dict] | None = None
    deposit: float = 0.0
    adjustment: float = 0.0
    note: str = ""
    positions: dict[str, int] = field(default_factory=dict)  # 持仓修正：证券 → 增减的份额


def account_dir(name: str) -> Path:
    if not name or any(c in name for c in '\\/:*?"<>| '):
        raise LedgerError(f"账户名不能包含空格或特殊字符：{name!r}")
    return paths.accounts_dir() / name


def create_account(
    config: AccountConfig,
    universe: Universe | None = None,
    costs: CostModel | None = None,
    risk: dict | None = None,
) -> Path:
    """新建账户。universe、costs、risk 给出时写进账户配置（建账后不再随全局文件变化）。"""
    if config.mode not in (PAPER, LIVE):
        raise LedgerError(f"模式只能是 {PAPER} 或 {LIVE}")
    folder = account_dir(config.name)
    if (folder / "account.json").exists():
        raise LedgerError(f"账户 {config.name} 已经存在，不会覆盖")
    if config.initial_cash <= 0:
        raise LedgerError("初始资金必须为正")
    if universe is not None:
        config.universe = config_module.universe_to_dict(universe)
    if risk is not None:
        config.risk = dict(risk)
    if costs is not None:
        config.costs = config_module.costs_to_dict(costs)
    # 参数不合法、缺标的池时在这里就报错（保持各自原来的异常类型）
    symbols = config.build_universe().symbols
    config.build_costs()
    # 策略参数整理成统一的写法，并把正在生效的调仓频率写明：日后默认值变了不影响这个账户
    config.strategy = strategies.normalise(symbols, config.strategy)
    SimConfig(**config.sim)
    config.build_overlay()
    folder.mkdir(parents=True, exist_ok=True)
    config.created = datetime.now().isoformat(timespec="seconds")
    (folder / "account.json").write_text(
        json.dumps(asdict(config), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return folder


def base_config(name: str) -> AccountConfig:
    """建账时写下的配置（account.json），不含之后的调整。"""
    target = account_dir(name) / "account.json"
    if not target.exists():
        raise LedgerError(f"没有名为 {name} 的账户")
    return AccountConfig(**json.loads(target.read_text(encoding="utf-8")))


RECONFIGURABLE = ("strategy", "sim", "costs", "universe", "risk")


def config_timeline(name: str) -> list[tuple[str, AccountConfig]]:
    """账户配置随时间的变化：[(哪一天之后生效, 配置)]，按先后排列，第一项是建账时的配置。

    中途的调整记在日志里（kind = "config"），每条记录带着被调整的那几段的完整新内容。
    """
    timeline = [("", base_config(name))]
    for mark in _read_lines(name):
        if mark.get("kind") == "config":
            timeline.append((mark["after"], replace(timeline[-1][1], **mark["config"])))
    return timeline


def config_on(timeline: list[tuple[str, AccountConfig]], day: str) -> AccountConfig:
    """某个交易日生效的配置。"""
    current = timeline[0][1]
    for after, config in timeline[1:]:
        if day > after:
            current = config
    return current


def load_config(name: str) -> AccountConfig:
    """账户现在生效的配置：建账时的配置加上之后的全部调整。"""
    return config_timeline(name)[-1][1]


def list_accounts() -> list[str]:
    root = paths.accounts_dir()
    return sorted(p.parent.name for p in root.glob("*/account.json")) if root.exists() else []


# 本进程内「清掉了残留锁」的记录，由上层取走转成告警（见 take_lock_steals）。
# 为什么不做成回调参数：account_lock 有 advance / write_inputs / rebase / reconfigure 四个调用点，
# 每个都加一个可选参数只为了把一句话带出来，不值当；quant 的命令都是一次性进程，
# 模块级列表够用，且记录里带着账户名，取的人只挑自己那个账户，不会串到别人身上。
_lock_steals: list[dict] = []

STALE_LOCK_HOURS = 1.0  # 锁文件超过这个小时数没动过，视为上次运行异常退出留下的残留


def take_lock_steals() -> list[dict]:
    """取走并清空本进程记录下来的「清掉过残留锁」事件。

    清掉本身是对的（不然一次崩溃之后这个账户永远走不动），但悄悄清掉会让人以为
    没有人动过——上一次运行是怎么死的，值得人看一眼当天的日志。
    """
    out = list(_lock_steals)
    _lock_steals.clear()
    return out


@contextlib.contextmanager
def account_lock(name: str, wait: float = 0.0) -> Iterator[None]:
    """同一个账户同一时间只允许一个进程推进（计划任务和手动执行可能撞在一起）。"""
    target = account_dir(name) / ".lock"
    target.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    while True:
        try:
            handle = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            # 上一次运行异常退出会留下锁文件；超过一小时的视为残留
            with contextlib.suppress(OSError):
                age = (time.time() - target.stat().st_mtime) / 3600
                if age > STALE_LOCK_HOURS:
                    target.unlink()
                    _lock_steals.append(
                        {
                            "account": name,
                            "path": str(target),
                            "age_hours": round(age, 1),
                            "at": datetime.now().isoformat(timespec="seconds"),
                        }
                    )
                    continue
            if time.monotonic() >= deadline:
                raise LedgerError(
                    f"账户 {name} 正被另一个进程处理。确认没有别的 quant 在运行后，"
                    f"删除 {target} 再试"
                ) from None
            time.sleep(0.2)
    try:
        os.write(handle, f"{os.getpid()} {datetime.now().isoformat(timespec='seconds')}".encode())
        os.close(handle)
        yield
    finally:
        with contextlib.suppress(OSError):
            target.unlink()


# ---------------------------------------------------------------- 日志


def journal_path(name: str) -> Path:
    return account_dir(name) / "journal.jsonl"


def _read_lines(name: str) -> list[dict]:
    target = journal_path(name)
    if not target.exists():
        return []
    lines = target.read_text(encoding="utf-8").splitlines()
    entries = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError as exc:
            where = (
                "最后一行不完整（可能是写入时断电）"
                if number == len(lines)
                else f"第 {number} 行损坏"
            )
            raise LedgerError(f"{target} {where}：{exc}") from None
    return entries


def read_journal(name: str) -> list[dict]:
    """逐日的记录（不含重新定基的标记）。"""
    entries = [e for e in _read_lines(name) if e.get("kind", "day") == "day"]
    dates = [e["date"] for e in entries]
    if dates != sorted(set(dates)):
        raise LedgerError(f"{journal_path(name)} 里的日期不是严格递增的，日志可能被改动过")
    return entries


def rebase_point(name: str) -> dict | None:
    """最近一次重新定基的标记；没有则 None。"""
    marks = [e for e in _read_lines(name) if e.get("kind") == "rebase"]
    return marks[-1] if marks else None


def append_journal(name: str, entry: dict) -> None:
    target = journal_path(name)
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())  # 断电时要么整行都在、要么完全没有


def check_risk_state(
    name: str, account: Account, timeline: list[tuple[str, AccountConfig]]
) -> None:
    """规则在「已经处理过的那一天」就是开着的，状态里却没有 risk_state —— 那不是「刚启用」，是丢了。

    空状态只有一个合法来源：启用规则那天还没按它定过仓，`update_drawdown` 从当天净值起算。
    日志里少掉这一个键会让回撤起算点悄悄回到今天的净值：历史高点没了、档位全部失效，
    事后从日志上看不出来（评审 F6）。检查放在这一层而不是 `Account.from_dict`，
    因为只有这里同时看得见「账户状态」和「当天生效的 risk 配置」——
    不看配置就分不清「这个账户从不用回撤规则」和「状态丢了」。
    """
    if account.last_day is None or account.risk_state:
        return
    config = config_on(timeline, account.last_day)
    if not config.build_overlay().uses_drawdown:
        return
    raise ValueError(
        f"账户 {name} 的状态残缺：{account.last_day} 那天回撤规则是开着的，"
        "但 risk_state 整段不见了。整段缺失等于把回撤起算点重置成下一次运行的净值，"
        "高点会丢失、档位会失效。要么把状态补回来，要么先关掉规则跑一天再打开（明确地重新起算）。"
    )


def load_account(name: str, config: AccountConfig | None = None) -> Account:
    entries = read_journal(name)
    if entries:
        account = Account.from_dict(entries[-1]["state"])
        check_risk_state(name, account, config_timeline(name))
        return account
    return Account.open((config or load_config(name)).initial_cash)


def next_day(name: str, trading_days: pd.DatetimeIndex) -> pd.Timestamp | None:
    """账户下一个要处理的交易日。日历里没有时返回 None。"""
    config = load_config(name)
    account = load_account(name, config)
    if account.last_day is None:
        later = trading_days[trading_days >= pd.Timestamp(config.start)]
    else:
        later = trading_days[trading_days > pd.Timestamp(account.last_day)]
    return later[0] if len(later) else None


# ---------------------------------------------------------------- 外部输入


def inputs_path(name: str, day: str) -> Path:
    return account_dir(name) / "inputs" / f"{day}.json"


def read_inputs(name: str, day: str) -> DayInputs:
    target = inputs_path(name, day)
    if not target.exists():
        return DayInputs()
    return DayInputs(**json.loads(target.read_text(encoding="utf-8")))


def write_inputs(name: str, day: str, inputs: DayInputs, wait: float = 5.0) -> Path:
    """保存某一天的外部输入。与推进账户用同一把锁：不会出现「显示已登记、其实那一天刚刚记完」的情况。"""
    config = load_config(name)
    with account_lock(name, wait=wait):
        if day in {e["date"] for e in read_journal(name)}:
            raise LedgerError(f"{day} 已经处理完并记入日志，不能再改当天的输入")
        if day < config.start:
            raise LedgerError(f"{day} 早于账户的起始日 {config.start}，这一天不会被处理")
        target = inputs_path(name, day)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        partial.write_text(
            json.dumps(asdict(inputs), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        partial.replace(target)
        return target


# ---------------------------------------------------------------- 推进与核对


def make_simulator(config: AccountConfig, market: MarketData) -> Simulator:
    return Simulator(
        market,
        config.build_universe(),
        config.build_costs(),
        config.build_strategy(),
        SimConfig(**config.sim),
        config.build_overlay(),
    )


class NeedsFills(LedgerError):
    """实盘账户在有挂起委托的交易日必须先导入成交，或明确确认当天没有成交。"""


DEFAULT_FLAGS = {"signal": True, "execution": True, "frozen": False, "no_ticket": False}
NO_TICKET_REASON = "没有出过这一天的调仓清单，按无成交处理"


def _step(
    simulator: Simulator,
    account: Account,
    day: pd.Timestamp,
    mode: str,
    inputs: DayInputs,
    flags: dict[str, bool] | None = None,
    signal_day: bool | None = None,
):
    """flags 是当天生效的开关（见 quant.control），逐日记在日志里：

    - frozen：量化关闭。撤掉挂单，不撮合、不出信号。
    - signal：是否产生新委托。execution：是否执行挂着的委托。
    - no_ticket（只对实盘有意义）：这一天的调仓清单从来没有出过。

    实盘账户有委托挂着时，原则上必须先有成交输入才记账。三种情况例外，按「今天没有撮合」处理：
    量化关闭、执行开关关闭、这一天的清单没有出过——这三种情况下系统都没有让用户去下单。
    用户自己下了单的话照常导入成交，导入的成交照记。

    signal_day：今天是不是信号日。记账时由 advance 问策略并记进日志，重放时用日志里记的。
    """
    flags = DEFAULT_FLAGS | (flags or {})
    broker_fills, allow_execution, reason = None, flags["execution"], "执行开关关闭"
    if mode == LIVE:
        if inputs.fills is not None or flags["frozen"] or not account.pending:
            broker_fills = [Fill(**f) for f in (inputs.fills or [])]
        elif not flags["execution"]:
            pass  # 不撮合，委托留着
        elif flags["no_ticket"]:
            allow_execution, reason = False, NO_TICKET_REASON
        else:
            raise NeedsFills(
                f"{day:%Y-%m-%d} 有 {len(account.pending)} 笔委托在等待结果。"
                "请先用 quant fills-import 导入当天的成交；当天确实没有成交的话，用 quant fills-none 确认。"
            )
    return simulator.step(
        account,
        day,
        broker_fills=broker_fills,
        deposit=inputs.deposit,
        adjustment=inputs.adjustment,
        allow_signal=flags["signal"],
        allow_execution=allow_execution,
        position_adjustments=inputs.positions,
        freeze=flags["frozen"],
        skip_reason=reason,
        signal_day=signal_day,
    )


def scheduled(simulator: Simulator, day: pd.Timestamp, flags: dict[str, bool]) -> bool | None:
    """这一天按调仓频率是不是信号日。信号开关关着或量化关闭时不问（也就不需要日历），记为 None。"""
    if flags["frozen"] or not flags["signal"]:
        return None
    return bool(simulator.strategy.is_signal_day(day))


class _Simulators:
    """按配置的时间线给出每一天该用的模拟器。配置中途调整过的账户，前后两段用各自的配置。"""

    def __init__(self, timeline: list[tuple[str, AccountConfig]], market: MarketData) -> None:
        self.timeline, self.market = timeline, market
        self._built: dict[int, Simulator] = {}

    def on(self, day: str) -> Simulator:
        index = max(i for i, (after, _) in enumerate(self.timeline) if i == 0 or day > after)
        if index not in self._built:
            self._built[index] = make_simulator(self.timeline[index][1], self.market)
        return self._built[index]


def advance(
    name: str,
    upto: pd.Timestamp,
    market: MarketData,
    code: str = "",
    controls: dict[str, bool] | None = None,
    ticket_issued=None,
) -> list[dict]:
    """把账户推进到 upto（含），返回新追加的日志条目。已经处理过的日子不会重算。

    controls 是这次运行生效的开关（signal、execution、frozen），原样记进每一天的日志条目，
    日后重放核对用的是日志里记的值。「这一天是不是信号日」也在记账时判断一次并记下（signal_day）：
    周末、月末类的频率要用到交易所事先公布的开市安排，公布之后可能变，重放不重新判断。
    ticket_issued（可选）：给一个日期字符串，回答「这一天的调仓清单出过没有」。不给时一律当作出过，
    实盘账户有委托挂着就必须有成交输入。
    """
    base = DEFAULT_FLAGS | (controls or {})
    with account_lock(name):
        timeline = config_timeline(name)
        config = timeline[0][1]  # 模式、起始日、初始资金不会变，取建账时的
        account = load_account(name, config)
        simulators = _Simulators(timeline, market)
        first = pd.Timestamp(config.start)
        after = pd.Timestamp(account.last_day) if account.last_day else first - pd.Timedelta(days=1)
        days = market.trading_days[(market.trading_days > after) & (market.trading_days <= upto)]
        days = days[days >= first]
        added = []
        for day in days:
            key = f"{day:%Y-%m-%d}"
            inputs = read_inputs(name, key)
            flags = dict(base)
            if config.mode == LIVE and ticket_issued is not None:
                waiting = bool(account.pending) and inputs.fills is None
                flags["no_ticket"] = waiting and not ticket_issued(key)
            simulator = simulators.on(key)
            signal_day = scheduled(simulator, day, flags)
            record = _step(simulator, account, day, config.mode, inputs, flags, signal_day)
            entry = {
                "kind": "day",
                "date": key,
                "record": record.to_dict(),
                "state": account.to_dict(),
                "inputs": asdict(inputs),
                "controls": dict(flags),
                "signal_day": signal_day,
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


def verify(name: str, market: MarketData, limit: int = 10) -> list[Mismatch]:
    """用现在的数据和代码，按日志里记下的输入重算一遍，逐日与日志比对。

    完全一致说明：代码没有用到未来数据、历史数据没有被来源改写、日志没有被改动。
    不一致时返回最早的若干处差异。做过重新定基的账户从定基那天的状态开始重算。
    每一天用那一天生效的配置和日志里记下的开关来算。
    """
    timeline = config_timeline(name)
    config = timeline[0][1]
    entries = read_journal(name)
    mark = rebase_point(name)
    if mark is not None:
        account = Account.from_dict(mark["state"])
        check_risk_state(name, account, timeline)
        entries = [e for e in entries if e["date"] > mark["date"]]
    else:
        account = Account.open(config.initial_cash)
    simulators = _Simulators(timeline, market)
    found: list[Mismatch] = []
    for entry in entries:
        day = pd.Timestamp(entry["date"])
        try:
            inputs = DayInputs(**entry["inputs"])  # 条目被手改过（多了不认识的字段）也算一种不一致
            simulator = simulators.on(entry["date"])
            # 是不是信号日用当时记下的判断；这一项是后来才开始记的，更早的条目里没有，照旧重新判断
            record = _step(
                simulator, account, day, config.mode, inputs, entry.get("controls"),
                entry.get("signal_day"),
            ).to_dict()  # fmt: skip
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


def replay_nav(name: str, market: MarketData) -> pd.DataFrame:
    """按日志重放，给出逐日两列净值：日志里记的、现在这套代码与数据重算的。

    `verify` 回答「逐字段是否一致」，这里回答「累计差多少」——前向跟踪要用后者：
    模拟盘与研究用的引擎相同、参数相同，重放出来的收益却一路偏离，说明跑的东西已经不是研究的那个东西。
    做过重新定基的账户从定基那天之后开始比（之前的状态以日志为准，重放无意义）。
    重放中途报错不当「一致」：那是一致性检查失败，抛 LedgerError 让调用方明说。
    """
    timeline = config_timeline(name)
    entries = read_journal(name)
    mark = rebase_point(name)
    if mark is not None:
        account = Account.from_dict(mark["state"])
        check_risk_state(name, account, timeline)
        entries = [e for e in entries if e["date"] > mark["date"]]
    else:
        account = Account.open(timeline[0][1].initial_cash)
    simulators = _Simulators(timeline, market)
    rows = []
    for entry in entries:
        day = pd.Timestamp(entry["date"])
        try:
            inputs = DayInputs(**entry["inputs"])
            record = _step(
                simulators.on(entry["date"]), account, day, timeline[0][1].mode, inputs,
                entry.get("controls"), entry.get("signal_day"),
            ).to_dict()  # fmt: skip
        except Exception as exc:  # noqa: BLE001 重放失败必须显式报出来，不能当成「没有差异」
            raise LedgerError(f"重放到 {day:%Y-%m-%d} 失败：{type(exc).__name__}: {exc}") from exc
        journal_nav = (entry.get("record") or {}).get("nav")
        if journal_nav is None or record.get("nav") is None:
            raise LedgerError(f"{day:%Y-%m-%d} 的日志或重放里没有净值字段，比不了")
        rows.append({"date": day, "journal": float(journal_nav), "replay": float(record["nav"])})
    if not rows:
        raise LedgerError("账户日志里没有可比的日子（还没跑过，或全部在定基点之前）")
    frame = pd.DataFrame(rows).set_index("date")
    frame.attrs["rebase_day"] = mark["date"] if mark else None
    return frame


def rebase(name: str, reason: str) -> dict:
    """声明从日志的最后一天起以日志里的状态为准。标记追加在日志末尾，之前的记录原样保留。"""
    if not reason.strip():
        raise LedgerError("重新定基必须写明原因")
    with account_lock(name):
        entries = read_journal(name)
        if not entries:
            raise LedgerError("账户还没有任何记录，不需要重新定基")
        last = entries[-1]
        mark = {
            "kind": "rebase",
            "date": last["date"],
            "state": last["state"],
            "reason": reason.strip(),
            "written_at": datetime.now().isoformat(timespec="seconds"),
        }
        append_journal(name, mark)
        return mark


def _flatten(value: object, prefix: str = "") -> dict[str, object]:
    if isinstance(value, dict):
        out: dict[str, object] = {}
        for key, item in value.items():
            out.update(_flatten(item, f"{prefix}.{key}" if prefix else str(key)))
        return out
    return {prefix: value}


def _universe_changes(old: dict, new: dict) -> list[str]:
    """标的池的差别只说变了什么：加了谁、去掉了谁、谁的设定改了。"""
    lines = []
    for key in ("benchmark", "benchmark_kind"):
        if old.get(key) != new.get(key):
            lines.append(f"universe.{key}：{old.get(key)} → {new.get(key)}")
    before = {i["symbol"]: i for i in old.get("instruments", [])}
    after = {i["symbol"]: i for i in new.get("instruments", [])}
    added, removed = sorted(set(after) - set(before)), sorted(set(before) - set(after))
    if added:
        lines.append(f"universe：加入 {'、'.join(added)}")
    if removed:
        lines.append(f"universe：移出 {'、'.join(removed)}")
    for symbol in sorted(set(before) & set(after)):
        a, b = _flatten(before[symbol]), _flatten(after[symbol])
        for key in sorted(set(a) | set(b)):
            if a.get(key) != b.get(key):
                lines.append(f"universe.{symbol}.{key}：{a.get(key)} → {b.get(key)}")
    return lines


def describe_changes(old: AccountConfig, new: AccountConfig) -> list[str]:
    """逐项列出两份配置的差别，写成「sim.price_band：0.02 → 0.03」。"""
    lines = []
    for section in RECONFIGURABLE:
        if section == "universe":
            lines += _universe_changes(old.universe, new.universe)
            continue
        before, after = _flatten(getattr(old, section)), _flatten(getattr(new, section))
        for key in sorted(set(before) | set(after)):
            a, b = before.get(key, "（无）"), after.get(key, "（无）")
            if a != b:
                lines.append(f"{section}.{key}：{a} → {b}")
    return lines


def validate_config(config: AccountConfig) -> Universe:
    """把配置的每一段都构造一遍，逐项通过类型和范围检查。不合法时抛 LedgerError。"""
    try:
        universe = config.build_universe()
        config.build_costs()
        config.build_strategy()
        SimConfig(**config.sim)
        config.build_overlay()
    except LedgerError:
        raise
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise LedgerError(f"配置不合法：{exc}") from None
    return universe


def reconfigure(name: str, changes: dict[str, dict], reason: str, after: str | None = None) -> dict:
    """中途调整账户配置。changes 给出被调整的那几段（strategy、sim、costs、universe、risk）的完整新内容。

    从 after 那一天之后生效（默认是账户已处理到的那一天），之前的记录不动。after 不能早于已处理到的那一天。
    调整本身记在日志里，重放时每一天用当时生效的配置。挂着的委托不重算：它们是按旧配置生成的，
    从生效日起按新配置的限价和费率执行。模式、初始资金、起始日不能改。
    """
    if not reason.strip():
        raise LedgerError("调整配置必须写明原因")
    unknown = set(changes) - set(RECONFIGURABLE)
    if unknown:
        raise LedgerError(f"只能调整 {list(RECONFIGURABLE)}，不能调整 {sorted(unknown)}")
    with account_lock(name):
        current = load_config(name)
        account = load_account(name, current)
        updated = replace(current, **changes)
        try:
            universe = validate_config(updated)
        except LedgerError as exc:
            raise LedgerError(f"新的{exc}。没有改动") from None
        if "strategy" in changes:
            # 与建账时一样整理成统一的写法，写法不同、意思相同的不算一次调整
            tidy = strategies.normalise(universe.symbols, changes["strategy"])
            changes = {**changes, "strategy": tidy}
            updated = replace(current, **changes)
        in_use = set(account.positions) | {o.symbol for o in account.pending}
        dropped = sorted(in_use - set(universe.symbols))
        if dropped:
            raise LedgerError(f"{dropped} 还有持仓或挂单，不能从标的池里移出")
        diff = describe_changes(current, updated)
        if not diff:
            raise LedgerError("新的配置与现在的完全相同，没有需要调整的")
        booked = account.last_day or ""
        effective = booked if after is None else after
        if effective < booked:
            raise LedgerError(f"{booked} 及以前已经记账，调整不能从 {effective} 之后就生效")
        marks = config_marks(name)
        if marks and effective < marks[-1]["after"]:
            raise LedgerError(
                f"已经有一次调整从 {marks[-1]['after']} 之后生效，新的调整不能比它更早"
            )
        mark = {
            "kind": "config",
            "after": effective,
            "config": changes,
            "diff": diff,
            "reason": reason.strip(),
            "written_at": datetime.now().isoformat(timespec="seconds"),
        }
        append_journal(name, mark)
        return mark


def config_marks(name: str) -> list[dict]:
    """历次配置调整的记录。"""
    return [e for e in _read_lines(name) if e.get("kind") == "config"]


def _differs(a: object, b: object) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a != b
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
