"""每日流程：更新数据 → 校验 → 回放核对 → 推进账户 → 调仓清单 → 日报。

任何一步发现问题都停在那一步并在日报里写明，不会带着有问题的数据往下算信号。
同一天重复执行是安全的：已处理过的交易日不会重算，只会重新核对并重新生成日报。

每个账户用的是它自己建账时写定的标的池和费率（存在 account.json 里），不随全局配置变化。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from quant.backtest.account import Order
from quant.backtest.simulator import SimConfig
from quant.config import Universe, merge_universes
from quant.data import calendar, update, validate
from quant.execution import ticket as ticket_module
from quant.market import MarketData
from quant.ops import report
from quant.paper import ledger
from quant.research.protocol import code_version


@dataclass
class DailyResult:
    account: str
    report: Path | None = None
    advanced: list[str] = field(default_factory=list)
    halted: str = ""
    mismatches: list = field(default_factory=list)
    ticket: ticket_module.Ticket | None = None
    ticket_file: Path | None = None

    @property
    def ok(self) -> bool:
        return not self.halted and not self.mismatches


def names_lookup() -> dict[str, str]:
    frame = update.securities()
    return dict(zip(frame["symbol"], frame["name"], strict=False))


def data_universe(base: Universe, accounts: list[str]) -> Universe:
    """数据更新和校验要覆盖的范围：全局标的池，加上各账户建账时写定的标的。"""
    return merge_universes(base, [ledger.load_config(n).build_universe() for n in accounts])


def load_market(name: str, upto: pd.Timestamp) -> MarketData:
    """行情读到「要处理到的日期」与「账户已处理到的日期」里较晚的一天。

    指定的日期早于账户已经处理到的日期时（例如补看某天的日报），回放核对仍需要完整的历史。
    """
    config = ledger.load_config(name)
    account = ledger.load_account(name, config)
    until = upto
    if account.last_day is not None:
        until = max(upto, pd.Timestamp(account.last_day))
    return MarketData.load(config.build_universe(), until=until)


def make_ticket(
    name: str, market: MarketData, limits: ticket_module.RiskLimits
) -> ticket_module.Ticket | None:
    """根据账户里挂起的委托生成下一个交易日的清单。"""
    config = ledger.load_config(name)
    entries = ledger.read_journal(name)
    if not entries:
        return None
    account = ledger.load_account(name, config)
    if not account.pending:
        return None
    last = pd.Timestamp(entries[-1]["date"])
    trade_day = calendar.next_trading_day(last.date())
    orders = [Order(**o) for o in entries[-1]["state"]["pending"]]
    nav = ledger.nav_series(entries, config.start)
    sim = SimConfig(**config.sim)  # 清单与撮合用同一套限价设定
    return ticket_module.build_ticket(
        name, account, orders, market, config.build_universe(), limits, last, trade_day, nav,
        names_lookup(), price_band=sim.price_band, sell_band=sim.sell_band,
    )  # fmt: skip


def run_account(
    name: str,
    asof: date,
    limits: ticket_module.RiskLimits,
    problems: list,
    update_notes: list[str] | None = None,
) -> DailyResult:
    result = DailyResult(account=name)
    config = ledger.load_config(name)
    try:
        upto = calendar.latest_trading_day(asof)
    except calendar.CalendarError as exc:
        # 日历覆盖不到今天（年初、或日历没更新成）：不推进，但日报照出，写明原因
        upto, result.halted = pd.Timestamp(asof), f"交易日历有问题，今天不推进账户：{exc}"
    market = load_market(name, upto)
    own = set(config.build_universe().symbols)
    own_errors = [p for p in problems if p.level == "error" and p.subject in own | {"交易日历"}]

    # 先核对已有的历史。历史对不上时不再往后推进，否则会把有问题的状态继续写进日志
    try:
        result.mismatches = ledger.verify(name, market)
    except ledger.LedgerError as exc:
        result.halted = result.halted or str(exc)
    if result.mismatches:
        result.halted = (
            "回放核对不一致，今天不推进账户。查明原因后，如果确认以日志为准，"
            f'用 quant account-rebase {name} --reason "..." 重新定基。'
        )
    elif not result.halted and own_errors:
        result.halted = "数据校验没有通过，今天不推进账户、不产生信号。问题解决后重新执行即可。"
    elif not result.halted:
        try:
            added = ledger.advance(name, upto, market, code_version())
            result.advanced = [e["date"] for e in added]
        except ledger.NeedsFills as exc:
            result.halted = str(exc)
        except Exception as exc:  # noqa: BLE001 账户推进出错时要留下日报而不是直接崩掉
            result.halted = f"推进账户时出错：{type(exc).__name__}: {exc}"

    if not result.mismatches:
        try:
            result.ticket = make_ticket(name, market, limits)
        except calendar.CalendarError as exc:
            result.halted = result.halted or f"无法确定下一个交易日：{exc}"
        # 账户因为缺成交而停住时，清单仍然有效（它就是在等这张清单的结果）；
        # 因为别的原因（数据、日历、记账出错）停住时，清单不能用，日报里要写明
        waiting_for_fills = "委托在等待结果" in result.halted
        if result.ticket is not None and result.halted and not waiting_for_fills:
            result.ticket.blocked.append("今天的流程没有执行完（原因见日报顶部），这张清单不能用")
        if result.ticket is not None and config.mode == ledger.LIVE and result.ticket.actionable:
            result.ticket_file = ticket_module.write_ticket(
                result.ticket, ledger.account_dir(name) / "tickets"
            )
    result.report = report.build_report(
        name, market, problems=problems, mismatches=result.mismatches,
        ticket=result.ticket, names=names_lookup(), halted=result.halted,
        update_notes=update_notes,
    )  # fmt: skip
    return result


def run_daily(
    asof: date,
    accounts: list[str],
    universe: Universe,
    limits: ticket_module.RiskLimits,
    fetch: bool = True,
) -> tuple[list[DailyResult], list, update.UpdateReport]:
    scope = data_universe(universe, accounts)
    data_report = update.update_all(scope, fetch=fetch)
    problems = validate.validate(scope, asof, data_report.references if fetch else None)
    notes = [
        f"来源改写了历史数据：{k}（{v} 行，旧记录已另存）" for k, v in data_report.revisions.items()
    ]
    notes += [f"未取到：{line}" for line in data_report.failures]
    results = [run_account(name, asof, limits, problems, notes) for name in accounts]
    return results, problems, data_report
