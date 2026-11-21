"""每日流程：更新数据 → 校验 → 推进账户 → 回放核对 → 调仓清单 → 日报。

任何一步发现问题都停在那一步并在日报里写明，不会带着有问题的数据往下算信号。
同一天重复执行是安全的：已处理过的交易日不会重算，只会重新核对并重新生成日报。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from quant.backtest.account import Order
from quant.config import CostModel, Universe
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


def make_ticket(
    name: str, market: MarketData, universe: Universe, limits: ticket_module.RiskLimits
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
    return ticket_module.build_ticket(
        name, account, orders, market, universe, limits, last, trade_day, nav, names_lookup()
    )


def run_account(
    name: str,
    asof: date,
    universe: Universe,
    costs: CostModel,
    limits: ticket_module.RiskLimits,
    problems: list,
    update_notes: list[str] | None = None,
) -> DailyResult:
    result = DailyResult(account=name)
    config = ledger.load_config(name)
    upto = calendar.latest_trading_day(asof)
    market = MarketData.load(universe, until=upto)

    if validate.has_errors(problems):
        result.halted = "数据校验没有通过，今天不推进账户、不产生信号。问题解决后重新执行即可。"
    else:
        try:
            added = ledger.advance(name, upto, market, universe, costs, code_version())
            result.advanced = [e["date"] for e in added]
        except ledger.NeedsFills as exc:
            result.halted = str(exc)
        except Exception as exc:  # noqa: BLE001 账户推进出错时要留下日报而不是直接崩掉
            result.halted = f"推进账户时出错：{type(exc).__name__}: {exc}"

    result.mismatches = ledger.verify(name, market, universe, costs)
    if not result.halted and not result.mismatches:
        try:
            result.ticket = make_ticket(name, market, universe, limits)
        except calendar.CalendarError as exc:
            result.halted = f"无法确定下一个交易日：{exc}"
        if result.ticket is not None and config.mode == ledger.LIVE and result.ticket.actionable:
            result.ticket_file = ticket_module.write_ticket(
                result.ticket, ledger.account_dir(name) / "tickets"
            )
    result.report = report.build_report(
        name, market, universe, problems=problems, mismatches=result.mismatches,
        ticket=result.ticket, names=names_lookup(), halted=result.halted,
        update_notes=update_notes,
    )  # fmt: skip
    return result


def run_daily(
    asof: date,
    accounts: list[str],
    universe: Universe,
    costs: CostModel,
    limits: ticket_module.RiskLimits,
    fetch: bool = True,
) -> tuple[list[DailyResult], list, update.UpdateReport]:
    data_report = update.update_all(universe, fetch=fetch)
    problems = validate.validate(universe, asof, data_report.references if fetch else None)
    notes = [
        f"来源改写了历史数据：{k}（{v} 行，旧记录已另存）" for k, v in data_report.revisions.items()
    ]
    notes += [f"未取到：{line}" for line in data_report.failures]
    results = [
        run_account(name, asof, universe, costs, limits, problems, notes) for name in accounts
    ]
    return results, problems, data_report
