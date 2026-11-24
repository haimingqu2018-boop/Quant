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
from quant.backtest import simulator
from quant.backtest.account import Order
from quant.backtest.simulator import SimConfig
from quant.config import Universe, merge_universes
from quant.data import adjudicate, calendar, health, update, validate
from quant.execution import ticket as ticket_module
from quant.market import MarketData
from quant.ops import alerts, report, stages
from quant.paper import ledger
from quant.research import forward
from quant.research.protocol import code_version


def _day_of(value: object) -> str:
    """把 `pd.Timestamp` 或 `date` 变成 YYYY-MM-DD，用来拼告警的 key。"""
    return f"{pd.Timestamp(value):%Y-%m-%d}"


def _emit(
    collected: list,
    level: str,
    source: str,
    key: str,
    title: str,
    body: str = "",
    account: str = "",
) -> None:
    """产生一条告警并把结果记进本次运行的汇总。

    写不出去（目录只读、磁盘满）也只让**告警这件事本身**失败，绝不把记账拖成失败：
    规格 §2 最后一条，通知和告警都不参与退出码。
    """
    try:
        alert, bumped = alerts.raise_alert(level, source, key, title, body=body, account=account)
    except Exception as exc:  # noqa: BLE001
        collected.append((level, "failed", f"{type(exc).__name__}: {exc}"))
        return
    collected.append((level, "bump" if bumped else "new", alert.key))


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
    rejected: list = field(default_factory=list)  # 这次新记账那几天里没能成交的委托及原因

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
    log: stages.StagesLog | None = None,
    collected: list | None = None,
) -> DailyResult:
    controls = controls or control.Controls()
    # 不传 log 时给一个不落盘的记录器：库调用（研究、单测）不会被偷偷写文件，
    # 但阶段判定的代码路径只有一条，不会出现"测试走的和实跑走的不一样"
    log = log if log is not None else stages.StagesLog(command="run-daily", day=asof, root=None)
    collected = collected if collected is not None else []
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
    t = log.clock()
    verify_reason = ""
    try:
        result.mismatches = ledger.verify(name, market)
    except ledger.LedgerError as exc:
        result.halted = result.halted or str(exc)
        verify_status = "attention"
        verify_reason = f"回放核对没跑成：{type(exc).__name__}: {exc}"
    else:
        verify_status = "attention" if result.mismatches else "ok"
        if result.mismatches:
            verify_reason = f"{len(result.mismatches)} 天与日志不一致"
            _emit(
                collected,
                "error",
                "verify",
                f"replay_mismatch/{name}",
                f"账户 {name} 回放核对不一致（{len(result.mismatches)} 天）",
                body="；".join(str(m) for m in result.mismatches[:3])[:400],
                account=name,
            )
    log.add(
        "verify",
        verify_status,
        account=name,
        counts={"mismatches": len(result.mismatches)},
        reason=verify_reason,
        started=t,
    )
    if result.mismatches:
        result.halted = (
            "回放核对不一致，今天不推进账户。查明原因后，如果确认以日志为准，"
            f'用 quant account-rebase {name} --reason "..." 重新定基。'
        )
    elif result.halted:
        log.add(
            "advance",
            "not_run",
            account=name,
            reason=f"前一步已经把这个账户停住：{result.halted}"[:400],
        )
    elif not switches.advance:
        result.skipped = (
            "记账环节已关闭（stages.advance），这个账户停在原处。"
            "再打开时会把漏掉的交易日补上，补的时候按那时的开关算"
        )
        log.add("advance", "not_run", account=name, reason=result.skipped[:300])
    elif own_errors:
        result.halted = "数据校验没有通过，今天不推进账户、不产生信号。问题解决后重新执行即可。"
        log.add(
            "advance",
            "not_run",
            account=name,
            counts={"error": len(own_errors)},
            reason="本账户标的的数据校验有 error，按规则不记账："
            + "；".join(f"{p.subject}：{p.message}" for p in own_errors[:2])[:300],
        )
    else:
        behind = ledger.next_day(name, market.trading_days)
        t = log.clock()
        try:
            added = ledger.advance(
                name, upto, market, code_version(), switches.step_flags(),
                ticket_issued=(lambda day: ticket_path(name, day).exists()) if live else None,
            )  # fmt: skip
            result.advanced = [e["date"] for e in added]
            result.rejected = [
                r for e in added for r in (e.get("record") or {}).get("rejected", [])
            ]
            if len(added) > 1 and not switches.normal:
                result.notices.append(
                    f"这次补记了 {len(added)} 个交易日（{added[0]['date']} 起），都是按现在的开关记的"
                )
            elif len(added) > 1 and behind is not None:
                result.notices.append(f"这次补记了 {len(added)} 个交易日（{added[0]['date']} 起）")
        except ledger.NeedsFills as exc:
            result.halted = str(exc)
            log.add(
                "advance",
                "attention",
                account=name,
                reason=f"缺成交，记不下去：{exc}"[:400],
                started=t,
            )
            _emit(
                collected,
                "error",
                "advance",
                f"fills_missing/{name}/{_day_of(upto)}",
                f"账户 {name} 有挂起的委托但没有当天的成交输入",
                body=str(exc)[:400],
                account=name,
            )
        except Exception as exc:  # noqa: BLE001 账户推进出错时要留下日报而不是直接崩掉
            result.halted = f"推进账户时出错：{type(exc).__name__}: {exc}"
            log.add("advance", "attention", account=name, reason=result.halted[:400], started=t)
            # 规格 §2 产生点 3 的后半句："有成交记不进账面"也停在这里（现金不够、数量对不上、
            # 账面与实际不符……）。缺成交那一支单独报了 key，这一支兜底报 advance_failed，
            # 否则停住的原因只活在日报正文里，`quant alerts` 与驾驶舱看不到这次停摆。
            _emit(
                collected,
                "error",
                "advance",
                f"advance_failed/{name}/{_day_of(upto)}",
                f"账户 {name} 推进到 {_day_of(upto)} 时停住：{type(exc).__name__}",
                body=str(exc)[:400],
                account=name,
            )
        else:
            log.add(
                "advance",
                "ok",
                account=name,
                counts={"days": len(result.advanced)},
                reason="" if result.advanced else "没有新的交易日要记",
                started=t,
            )
        # 锁被清掉过就要说一声：清残留锁是对的，否则一次崩溃会让这个账户永远走不动；
        # 但"悄悄清掉"会让人以为没人动过，而上一次运行到底死在哪一步是人该去查的。
        # 只挑本账户的事件——记录里带着账户名，别的账户留下的残渣不该算在这条告警上。
        for steal in ledger.take_lock_steals():
            if steal["account"] != name:
                continue
            _emit(
                collected,
                "warn",
                "advance",
                f"lock_stolen/{name}",
                f"账户 {name} 的执行清掉了一把残留锁",
                body=(
                    f"{steal['path']} 已经 {steal['age_hours']} 小时没动过，按上次运行异常退出"
                    "留下的残留处理掉了。如果那一次是在记账中途死的，先看这一天前后的日志"
                    "是否完整（quant account-status / quant account-verify），确认账面没被记两遍。"
                )[:400],
                account=name,
            )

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
    # 信号、执行两个阶段各自记一条：出不出清单、为什么不出、清单能不能用。
    # 三态里 "没做" 分两种——按开关没做（原因写开关名）、按情况没做（原因写挡住的那一步）。
    t = log.clock()
    if switches.frozen:
        log.add("signal", "not_run", account=name, reason="量化开关关闭（账户被冻结）", started=t)
    elif not switches.signal:
        log.add(
            "signal", "not_run", account=name, reason="信号开关关闭（stages.signal）", started=t
        )
    elif result.ticket is None:
        if result.halted or result.mismatches:
            log.add(
                "signal",
                "not_run",
                account=name,
                reason=f"没走到出清单这一步：{result.halted or '回放核对没过'}"[:300],
                started=t,
            )
        else:
            log.add(
                "signal",
                "ok",
                account=name,
                counts={"lines": 0},
                reason="没有挂起的委托（今天不是信号日，或上一次调仓已执行完）",
                started=t,
            )
    else:
        blocked = list(result.ticket.blocked)
        log.add(
            "signal",
            "attention" if blocked else "ok",
            account=name,
            counts={"lines": len(result.ticket.lines), "blocked": len(blocked)},
            reason="；".join(blocked)[:300],
            started=t,
        )
    t = log.clock()
    if not switches.execution:
        log.add(
            "execution",
            "not_run",
            account=name,
            reason=(
                "执行开关关闭（stages.execution）：实盘不出清单"
                if live
                else "执行开关关闭（stages.execution）：模拟盘不撮合，委托留着"
            ),
            started=t,
        )
    elif live:
        if result.ticket is None:
            log.add("execution", "not_run", account=name, reason="没有清单可执行", started=t)
        elif not result.ticket.actionable:
            log.add(
                "execution",
                "attention",
                account=name,
                counts={"lines": len(result.ticket.lines)},
                reason="清单被挡住：" + "；".join(result.ticket.blocked)[:250],
                started=t,
            )
        else:
            log.add(
                "execution",
                "ok",
                account=name,
                counts={
                    "lines": len(result.ticket.lines),
                    "written": int(result.ticket_file is not None),
                },
                reason=f"清单：{result.ticket_file}" if result.ticket_file else "",
                started=t,
            )
    else:
        # 模拟盘的撮合发生在记账里（回测/模拟盘/实盘同一个 step），这里不另算一遍笔数，
        # 只说明"执行环节按开关是开的、结果在 advance 的记录里"
        log.add(
            "execution",
            "ok",
            account=name,
            counts={"mode": "sim", "rejected": len(result.rejected)},
            reason="模拟盘撮合在记账环节内完成",
            started=t,
        )
    guarded = [r for r in result.rejected if simulator.PREMIUM_GUARD in str(r.get("reason", ""))]
    if guarded:
        _emit(
            collected,
            "warn",
            "execution",
            f"etf_premium_guard/{name}/{_day_of(upto)}",
            f"ETF 溢价保护拒绝了 {len(guarded)} 笔买入",
            body="；".join(f"{r.get('symbol')}：{r.get('reason')}" for r in guarded[:3])[:400],
            account=name,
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
            _emit(
                collected,
                "error",
                "signal",
                f"replay_drift/{name}",
                f"账户 {name} 的重放偏离超出容差",
                body=str(replay.get("message") or "")[:400],
                account=name,
            )
        elif not replay.get("comparable", True):
            result.notices.append(f"重放偏离比不了：{replay.get('message')}"[:400])
        # 实测值越出事先登记的区间（规格 §2 产生点 9）。判据只对它登记的那个账户成立。
        if result.tracking.get("registered") is True and result.tracking.get("applies"):
            judged = result.tracking.get("judged") or {}
            alert_now = result.tracking.get("days_to_alert") is None
            if result.tracking.get("today_breach"):
                _emit(
                    collected,
                    "error" if alert_now else "warn",
                    "signal",
                    f"forward_{'alert' if alert_now else 'breach'}/{name}",
                    f"账户 {name} 前向跟踪越界：{result.tracking.get('headline')}",
                    body=(
                        f"连续越界 {result.tracking.get('streak')} 天，"
                        f"登记的连续门限 k={judged.get('k')}"
                    )[:400],
                    account=name,
                )
    t = log.clock()
    if not controls.report:
        log.add(
            "report", "not_run", account=name, reason="日报开关关闭（stages.report）", started=t
        )
    else:
        try:
            result.report = report.build_report(
                name, market, problems=problems, mismatches=result.mismatches,
                ticket=result.ticket, names=names_lookup(),
                halted=result.halted, update_notes=update_notes,
                notices=[*result.notices, result.skipped],
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001 日报生成失败不该把整个账户的处理带走
            result.notices.append(f"日报没生成：{type(exc).__name__}: {exc}")
            log.add(
                "report",
                "attention",
                account=name,
                reason=f"日报生成失败：{type(exc).__name__}: {exc}"[:300],
                started=t,
            )
        else:
            log.add(
                "report",
                "ok",
                account=name,
                counts={"path": str(result.report) if result.report else ""},
                started=t,
            )
    return result


def run_daily(
    asof: date,
    accounts: list[str],
    universe: Universe,
    limits: ticket_module.RiskLimits,
    fetch: bool = True,
    controls: control.Controls | None = None,
    log: stages.StagesLog | None = None,
    collected: list | None = None,
) -> tuple[list[DailyResult], list, update.UpdateReport]:
    """controls 为 None 时全部按打开处理。一个账户出错只停它自己，其余账户照常。

    `log` / `collected` 是第 8 轮加的插桩点：`quant run-daily` 传一个会落盘的 StagesLog 进来，
    库调用（研究、单测）不传就是内存记录，不落文件、行为与之前一致。
    """
    controls = controls or control.Controls()
    log = log if log is not None else stages.StagesLog(command="run-daily", day=asof, root=None)
    collected = collected if collected is not None else []
    requested = (
        fetch  # 命令行 --no-fetch 表达的是"这一次要不要联网"，与开关是两回事，记录里要分得开
    )
    do_fetch = fetch and controls.fetch
    broken: dict[str, str] = {}
    universes = []
    for name in accounts:
        try:
            universes.append(account_universe(name))
        except Exception as exc:  # noqa: BLE001 配置或日志读不出来的账户，单独标出来
            broken[name] = f"账户的配置或日志读不出来：{type(exc).__name__}: {exc}"
    scope = merge_universes(universe, universes)
    t = log.clock()
    data_report = update.update_all(scope, fetch=do_fetch)
    unhealthy: list[str] = []
    if do_fetch:
        # 来源健康度只在真的取过数之后判，否则"新鲜度超标"会把每次离线补算都报成问题
        try:
            thresholds = health.health_config()
            for source, source_health in health.check_all_sources(scope.symbols, asof).items():
                if (
                    source_health.completeness < thresholds["min_completeness"]
                    or source_health.staleness_days > thresholds["max_staleness_days"]
                ):
                    unhealthy.append(source)
        except Exception:  # noqa: BLE001 健康度检查失败不阻断流程（与 validate 里同一取向）
            unhealthy = []
    rows = sum(
        v
        for per_source in data_report.fetched.values()
        for v in per_source.values()
        if isinstance(v, int)
    )
    if not requested:
        fetch_status, fetch_reason = "not_run", "命令行 --no-fetch：本次没有要求联网"
    elif not controls.fetch:
        fetch_status, fetch_reason = (
            "not_run",
            "联网更新已关闭（config/control.toml 的 stages.fetch）",
        )
    else:
        fetch_status = "attention" if (data_report.failures or data_report.revisions) else "ok"
        fetch_reason = "；".join(
            [f"未取到：{line}" for line in data_report.failures[:2]]
            + [f"{k} 被来源改写 {v} 行" for k, v in list(data_report.revisions.items())[:2]]
        )[:300]
    log.add(
        "fetch",
        fetch_status,
        counts={
            "requested": requested,
            "switch": controls.fetch,
            "symbols": len(scope.symbols),
            "rows": rows,
            "failures": len(data_report.failures),
            "revisions": len(data_report.revisions),
            "sources_unhealthy": len(unhealthy),
        },
        reason=fetch_reason,
        started=t,
    )
    for source in unhealthy:
        _emit(
            collected,
            "warn",
            "fetch",
            f"data_health/{source}",
            f"数据来源 {source} 的完整度或新鲜度不达标",
            body="阈值取 config/data_health.toml 的 [health] 段（这个文件可以不写，"
            "缺了就用内置默认值）；quant data-health 看明细",
        )

    problems = validate.validate(scope, asof, data_report.references if do_fetch else None)
    errors = [p for p in problems if p.level == "error"]
    warnings = [p for p in problems if p.level == "warning"]
    by_subject: dict[str, int] = {}
    for problem in problems:
        by_subject[problem.subject] = by_subject.get(problem.subject, 0) + 1
    t = log.clock()
    log.add(
        "validate",
        "attention" if problems else "ok",
        counts={
            "error": len(errors),
            "warning": len(warnings),
            "subjects": len(by_subject),
        },
        reason="；".join(f"{s} {n} 条" for s, n in sorted(by_subject.items()))[:300],
        started=t,
    )
    error_subjects: dict[str, list[str]] = {}
    for problem in errors:
        error_subjects.setdefault(problem.subject, []).append(problem.message)
    for subject, messages in sorted(error_subjects.items()):
        _emit(
            collected,
            "error",
            "validate",
            f"validate_error/{subject}/{asof:%Y-%m-%d}",
            f"数据校验有 error：{subject}（{len(messages)} 条）",
            body="；".join(messages[:3])[:400],
        )
    try:
        pending = adjudicate.list_adjudications(active_only=True)
    except Exception:  # noqa: BLE001 读不出来就当不知道，不阻断流程
        pending = []
    if pending:
        _emit(
            collected,
            "warn",
            "validate",
            f"adjudication_pending/{asof:%Y-%m-%d}",
            f"有 {len(pending)} 条人工裁决还没撤销，说明相关数据仍是待查状态",
            body="；".join(a.key for a in pending[:3])[:400],
        )
    notes = [
        f"来源改写了历史数据：{k}（{v} 行，旧记录已另存）" for k, v in data_report.revisions.items()
    ]
    notes += [f"未取到：{line}" for line in data_report.failures]

    # 记录数据版本
    try:
        from quant.data import versions

        versions.record_run(scope.symbols, source="tdx")
    except Exception as exc:  # noqa: BLE001 版本记录失败不阻断流程
        # 但不阻断 ≠ 不留痕迹：这里以前是 `pass`，坏了半年没人知道（第 9 轮）
        notes.append(f"数据版本没记上：{type(exc).__name__}: {exc}")

    results = []
    for name in accounts:
        if name in broken:
            results.append(DailyResult(account=name, halted=broken[name]))
            log.add("verify", "not_run", account=name, reason=broken[name][:300])
            continue
        try:
            results.append(
                run_account(name, asof, limits, problems, notes, controls, log=log, collected=collected)
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001 这个账户停住，其余账户照常
            results.append(
                DailyResult(account=name, halted=f"处理账户时出错：{type(exc).__name__}: {exc}")
            )
            log.add("advance", "attention", account=name, reason=f"处理账户时出错：{exc}"[:300])
    t = log.clock()
    kinds: dict[str, int] = {"new": 0, "bump": 0, "failed": 0}
    levels: dict[str, int] = {"error": 0, "warn": 0, "info": 0}
    for level, kind, _key in collected:
        kinds[kind] = kinds.get(kind, 0) + 1
        levels[level] = levels.get(level, 0) + 1
    log.add(
        "alerts",
        "attention" if kinds.get("failed") or levels["error"] else "ok",
        counts={
            "new": kinds["new"],
            "bump": kinds["bump"],
            "failed": kinds["failed"],
            "error": levels["error"],
            "warn": levels["warn"],
        },
        reason=(
            # 写不出去和没得写是两回事，混在一起说会让人以为今天确实没有告警（第 9 轮 §8）
            f"有 {kinds['failed']} 条告警写不下去（不影响记账与退出码）："
            f"{next((k for lv, kd, k in collected if kd == 'failed'), '')}"[:300]
            if kinds.get("failed")
            else (
                "告警在各产生点当场写入，本阶段汇总的是本次运行的计数"
                if kinds["new"] or kinds["bump"]
                else "本次没有产生告警"
            )
        ),
        started=t,
    )
    log.set_accounts(
        [
            {
                "account": r.account,
                "advanced": r.advanced,
                "halted": r.halted,
                "skipped": r.skipped,
                "report": str(r.report) if r.report else "",
            }
            for r in results
        ]
    )
    return results, problems, data_report
