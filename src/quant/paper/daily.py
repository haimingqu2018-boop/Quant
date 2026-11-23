"""每日流程：更新数据 → 校验 → 回放核对 → 推进账户 → 调仓清单 → 日报。

任何一步发现问题都停在那一步并在日报里写明，不会带着有问题的数据往下算信号。
同一天重复执行是安全的：已处理过的交易日不会重算，只会重新核对并重新生成日报。

每个账户用的是它自己的标的池和费率（建账时写定，中途的调整记在日志里），不随全局配置变化。
每个环节做不做由控制面决定（config/control.toml，见 quant.control）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from quant import control
from quant.backtest.account import Order
from quant.backtest.simulator import SimConfig
from quant.config import Universe, merge_universes
from quant.data import calendar, update, validate
from quant.execution import ticket as ticket_module
from quant.market import MarketData
from quant.ops import report
from quant.paper import ledger
from quant.research import forward
from quant.research.protocol import code_version


@dataclass
class DailyResult:
    account: str
    report: Path | None = None
    advanced: list[str] = field(default_factory=list)
    halted: str = ""  # 出了需要处理的问题，账户停住
    skipped: str = ""  # 按开关的设定没有记账，不是问题
    notices: list[str] = field(default_factory=list)  # 开关造成的、要让人看见的状态
    mismatches: list = field(default_factory=list)
    ticket: ticket_module.Ticket | None = None
    ticket_file: Path | None = None
    tracking: dict = field(default_factory=dict)  # 前向跟踪与重放偏离，见 research.forward

    @property
    def ok(self) -> bool:
        return not self.halted and not self.mismatches


def names_lookup() -> dict[str, str]:
    frame = update.securities()
    return dict(zip(frame["symbol"], frame["name"], strict=False))


def account_universe(name: str) -> Universe:
    """账户用到过的全部证券：配置中途调整过标的池时，取各个时期的并集。"""
    universes = [config.build_universe() for _, config in ledger.config_timeline(name)]
    return merge_universes(universes[-1], universes[:-1])


def data_universe(base: Universe, accounts: list[str]) -> Universe:
    """数据更新和校验要覆盖的范围：全局标的池，加上各账户自己的标的。"""
    return merge_universes(base, [account_universe(n) for n in accounts])


def load_market(name: str, upto: pd.Timestamp) -> MarketData:
    """行情读到「要处理到的日期」与「账户已处理到的日期」里较晚的一天。

    指定的日期早于账户已经处理到的日期时（例如补看某天的日报），回放核对仍需要完整的历史。
    """
    config = ledger.load_config(name)
    account = ledger.load_account(name, config)
    until = upto
    if account.last_day is not None:
        until = max(upto, pd.Timestamp(account.last_day))
    return MarketData.load(account_universe(name), until=until)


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
        equity=float(entries[-1]["record"]["equity"]),
    )  # fmt: skip


def ticket_path(name: str, day: str) -> Path:
    return ledger.account_dir(name) / "tickets" / f"{day}.csv"


def run_account(
    name: str,
    asof: date,
    limits: ticket_module.RiskLimits,
    problems: list,
    update_notes: list[str] | None = None,
    controls: control.Controls | None = None,
) -> DailyResult:
    controls = controls or control.Controls()
    switches = controls.for_account(name)
    result = DailyResult(account=name)
    config = ledger.load_config(name)
    live = config.mode == ledger.LIVE
    try:
        upto = calendar.latest_trading_day(asof)
    except calendar.CalendarError as exc:
        # 日历覆盖不到今天（年初、或日历没更新成）：不推进，但日报照出，写明原因
        upto, result.halted = pd.Timestamp(asof), f"交易日历有问题，今天不推进账户：{exc}"
    market = load_market(name, upto)
    own = set(config.build_universe().symbols)
    own_errors = [p for p in problems if p.level == "error" and p.subject in own | {"交易日历"}]
    if switches.frozen:
        result.notices.append(
            "量化已关闭（冻结）：照常估值记账，挂着的委托已撤销，不出信号、不执行"
        )
    else:
        if not switches.signal:
            result.notices.append(
                "信号开关关闭：不产生新委托；关闭前已经挂着的委托只再执行一次，没成交的不再顺延"
            )
        if not switches.execution:
            result.notices.append(
                "执行开关关闭：不出调仓清单，没有成交输入的日子按无成交记账"
                if live
                else "执行开关关闭：不撮合，挂着的委托留着"
            )
        if live and not limits.trading_enabled:
            result.notices.append(
                "出清单的开关关闭（config/risk.toml 的 trading_enabled）：不出调仓清单"
            )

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
    elif result.halted:
        pass
    elif not switches.advance:
        result.skipped = (
            "记账环节已关闭（stages.advance），这个账户停在原处。"
            "再打开时会把漏掉的交易日补上，补的时候按那时的开关算"
        )
    elif own_errors:
        result.halted = "数据校验没有通过，今天不推进账户、不产生信号。问题解决后重新执行即可。"
    else:
        behind = ledger.next_day(name, market.trading_days)
        try:
            added = ledger.advance(
                name, upto, market, code_version(), switches.step_flags(),
                ticket_issued=(lambda day: ticket_path(name, day).exists()) if live else None,
            )  # fmt: skip
            result.advanced = [e["date"] for e in added]
            if len(added) > 1 and not switches.normal:
                result.notices.append(
                    f"这次补记了 {len(added)} 个交易日（{added[0]['date']} 起），都是按现在的开关记的"
                )
            elif len(added) > 1 and behind is not None:
                result.notices.append(f"这次补记了 {len(added)} 个交易日（{added[0]['date']} 起）")
        except ledger.NeedsFills as exc:
            result.halted = str(exc)
        except Exception as exc:  # noqa: BLE001 账户推进出错时要留下日报而不是直接崩掉
            result.halted = f"推进账户时出错：{type(exc).__name__}: {exc}"

    if not result.mismatches and not result.skipped:
        try:
            result.ticket = make_ticket(name, market, limits)
        except calendar.CalendarError as exc:
            result.halted = result.halted or f"无法确定下一个交易日：{exc}"
        except Exception as exc:  # noqa: BLE001 做清单出错同样只停这一个账户
            result.halted = result.halted or f"生成调仓清单时出错：{type(exc).__name__}: {exc}"
        if result.ticket is not None and not switches.execution:
            result.ticket.blocked.append("执行开关关闭（config/control.toml），这张清单不能用")
        # 账户因为缺成交而停住时，清单仍然有效（它就是在等这张清单的结果）；
        # 因为别的原因（数据、日历、记账出错）停住时，清单不能用，日报里要写明
        waiting_for_fills = "委托在等待结果" in result.halted
        if result.ticket is not None and result.halted and not waiting_for_fills:
            result.ticket.blocked.append("今天的流程没有执行完（原因见日报顶部），这张清单不能用")
        if result.ticket is not None and live and result.ticket.actionable:
            result.ticket_file = ticket_module.write_ticket(
                result.ticket, ledger.account_dir(name) / "tickets"
            )
    # 前向跟踪：判据在看到结果之前写死在 config/research.toml，这里只负责按天算「越界第几天」。
    # 核对没过、今天没记账时不算——那天的净值本身不可信，判越界等于自欺；冻结与关闭照样算，
    # 但在结论里点明「这段净值不是策略做出来的」。跟踪出错不停账户，它只是观察者。
    if not result.mismatches and not result.halted and not result.skipped:
        try:
            result.tracking = forward.daily_tracking(
                name, market=market, switches=switches.step_flags()
            )
        except Exception as exc:  # noqa: BLE001 跟踪算不出来只说明它自己
            result.tracking = {
                "registered": None,
                "headline": f"前向跟踪没算成：{type(exc).__name__}: {exc}",
            }
        line = result.tracking.get("headline") or result.tracking.get("message") or ""
        if line:
            result.notices.append(line)
        replay = result.tracking.get("replay") or {}
        if replay.get("alert"):
            result.notices.append(f"重放偏离超容差：{replay.get('message')}"[:400])
        elif not replay.get("comparable", True):
            result.notices.append(f"重放偏离比不了：{replay.get('message')}"[:400])
    if controls.report:
        result.report = report.build_report(
            name, market, problems=problems, mismatches=result.mismatches,
            ticket=result.ticket, names=names_lookup(), halted=result.halted,
            update_notes=update_notes, notices=[*result.notices, result.skipped],
        )  # fmt: skip
    return result


def run_daily(
    asof: date,
    accounts: list[str],
    universe: Universe,
    limits: ticket_module.RiskLimits,
    fetch: bool = True,
    controls: control.Controls | None = None,
) -> tuple[list[DailyResult], list, update.UpdateReport]:
    """controls 为 None 时全部按打开处理。一个账户出错只停它自己，其余账户照常。"""
    controls = controls or control.Controls()
    fetch = fetch and controls.fetch
    broken: dict[str, str] = {}
    universes = []
    for name in accounts:
        try:
            universes.append(account_universe(name))
        except Exception as exc:  # noqa: BLE001 配置或日志读不出来的账户，单独标出来
            broken[name] = f"账户的配置或日志读不出来：{type(exc).__name__}: {exc}"
    scope = merge_universes(universe, universes)
    data_report = update.update_all(scope, fetch=fetch)
    problems = validate.validate(scope, asof, data_report.references if fetch else None)
    notes = [
        f"来源改写了历史数据：{k}（{v} 行，旧记录已另存）" for k, v in data_report.revisions.items()
    ]
    notes += [f"未取到：{line}" for line in data_report.failures]

    # 记录数据版本
    try:
        from quant.data import versions

        versions.record_run(scope.symbols, source="tdx")
    except Exception:  # noqa: BLE001 版本记录失败不阻断流程
        pass

    results = []
    for name in accounts:
        if name in broken:
            results.append(DailyResult(account=name, halted=broken[name]))
            continue
        try:
            results.append(run_account(name, asof, limits, problems, notes, controls))
        except Exception as exc:  # noqa: BLE001 这个账户停住，其余账户照常
            results.append(
                DailyResult(account=name, halted=f"处理账户时出错：{type(exc).__name__}: {exc}")
            )
    return results, problems, data_report
