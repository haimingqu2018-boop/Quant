"""第二轮评审（review/B2_code_review.md）的复现用例，按修复后的行为断言。

原始用例在 review/tests_b2/。其中三条的「应当如此」与最后的决定不同，这里按决定来写，原因写在各自的注释里：
G6（除权日行情待查时有成交：明确报错并等待，而不是提前让事件生效）、
G1c（修正金额等于应收分红：在命令行拒绝）、G2 与 G12b（卖出不再设 2% 限价）。
"""

import pandas as pd
import pytest
from conftest import DAYS, Scripted, make_actions, make_bars, make_costs, make_market, make_universe
from typer.testing import CliRunner

from quant.backtest import rules
from quant.backtest.account import Account, Fill, Position
from quant.backtest.simulator import Simulator
from quant.data import curate, store
from quant.data.sources import tdx_xdxr
from quant.execution import fills as fills_module
from quant.execution import ticket as ticket_module
from quant.ops import report
from quant.ops.cli import app
from quant.paper import ledger

D = DAYS
LONG = pd.bdate_range("2026-01-05", periods=14)
LIMITS = ticket_module.RiskLimits(True, 60000.0, 6, 0.25, 1.0)
NAV = pd.Series([1.0, 1.0])
runner = CliRunner()


def _key(day: pd.Timestamp) -> str:
    return f"{day:%Y-%m-%d}"


def _sim(market, universe, plan=None):
    return Simulator(market, universe, make_costs(), Scripted(plan or {}))


def _broker(day, symbol, side, quantity, price, fee=5.0) -> Fill:
    return Fill(_key(day), symbol, side, quantity, price, round(quantity * price, 2), fee, 0.0, 0.0,
                source="broker")  # fmt: skip


# ---------------------------------------------------------------- G1：应收分红与实盘


def _held_a_with_a_dividend_then_rotate_to_b():
    """实盘账户满仓 A。LONG[3] 除息每份 0.05 元（应收 495 元，账面第 7 个交易日 LONG[10] 才到账）。

    LONG[5] 的信号换到 B，清单：卖出 A 9900、买入 B 4900。LONG[6] 是除息后第 3 个交易日，
    分红实际已经到了券商账户。
    """
    a = {d: (2.0, 2.0) for d in LONG[:3]} | {d: (1.95, 1.95) for d in LONG[3:]}
    market = make_market(
        {"A": make_bars(a), "B": make_bars({d: (4.0, 4.0) for d in LONG})},
        {"A": make_actions("A", [(LONG[3], 0.05, 1.0)])},
        LONG,
    )
    sim = _sim(market, make_universe("A", "B"), {LONG[0]: {"A": 1.0}, LONG[5]: {"B": 1.0}})
    account = Account.open(20000)
    sim.step(account, LONG[0], broker_fills=[])
    sim.step(account, LONG[1], broker_fills=[_broker(LONG[1], "A", "buy", 9900, 2.0)])
    for day in LONG[2:6]:
        record = sim.step(account, day, broker_fills=[])
    assert [(o.symbol, o.side, o.quantity) for o in record.orders] == [
        ("A", "sell", 9900), ("B", "buy", 4900)]  # fmt: skip
    assert (account.cash, account.receivable_total) == (195.0, 495.0)
    # 照清单全部成交：券商现金 195 + 495（分红已到）+ 19305 − 5 = 19990，买 B 用 19605，剩 385
    fills = [_broker(LONG[6], "A", "sell", 9900, 1.95), _broker(LONG[6], "B", "buy", 4900, 4.0)]
    return sim, account, fills


def test_g1a_real_buy_paid_with_a_dividend_that_already_arrived_is_booked_once():
    sim, account, fills = _held_a_with_a_dividend_then_rotate_to_b()
    assert fills_module.dry_run(sim, account, fills, LONG[6]) == ""
    record = sim.step(account, LONG[6], broker_fills=fills)
    # 买入用到了应收的分红：提前转入现金，记一条事件
    assert record.events == [{"type": "dividend_received", "amount": 495.0, "early": True}]
    assert (account.cash, account.receivable_total) == (385.0, 0.0)
    # 到了原定的到账日不会再入一次账：现金始终与券商一致
    for day in LONG[7:12]:
        record = sim.step(account, day, broker_fills=[])
        assert record.events == [] and account.cash == 385.0


def test_g1a_receivable_is_not_touched_when_it_cannot_cover_the_shortfall():
    sim, account, fills = _held_a_with_a_dividend_then_rotate_to_b()
    too_much = [fills[0], _broker(LONG[6], "B", "buy", 5100, 4.0)]  # 还差 800 多，应收只有 495
    assert "现金不足" in fills_module.dry_run(sim, account, too_much, LONG[6])
    assert account.receivable_total == 495.0


def test_g1b_reconcile_explains_a_cash_gap_that_equals_the_receivable():
    sim, account, _ = _held_a_with_a_dividend_then_rotate_to_b()
    rows = fills_module.compare_positions(account, account.cash + 495.0, {"A": 9900}, 1.0)
    assert all(row["ok"] for row in rows)
    assert "不需要修正" in rows[0]["note"] and rows[1]["item"] == "应收分红"
    # 差额对不上任何一笔应收时仍然是不一致
    rows = fills_module.compare_positions(account, account.cash + 300.0, {"A": 9900}, 1.0)
    assert not rows[0]["ok"]


def _live_account(quant_home, cash=1000.0, symbol="510300.SH"):
    days = pd.bdate_range("2026-01-05", periods=10)
    market = make_market({symbol: make_bars({d: (4.0, 4.0) for d in days})}, {}, days)
    ledger.create_account(
        ledger.AccountConfig("live", ledger.LIVE, cash, _key(days[0]),
                             {"lookback": 20, "top_k": 1, "frequency": "weekly"}),
        make_universe(symbol),
        make_costs(),
    )  # fmt: skip
    return market, days


def test_g1c_cash_flow_refuses_an_adjustment_that_equals_a_receivable(quant_home):
    """原始用例是在记账那一层断言的；修正本身是用户的输入，拦的地方只能是命令行。"""
    market, days = _live_account(quant_home, cash=20000.0)
    account = Account.open(20000.0)
    account.positions["510300.SH"] = Position(1000, 1000, 4000.0)
    account.declare_dividend("510300.SH", 0.495, _key(days[0]), _key(days[0]))
    account.last_day = _key(days[0])
    entry = {"kind": "day", "date": _key(days[0]), "record": {}, "state": account.to_dict(),
             "inputs": {}, "meta": {}}  # fmt: skip
    ledger.append_journal("live", entry)
    args = ["cash-flow", "live", "--adjust", "495", "--date", _key(days[1])]
    refused = runner.invoke(app, args)
    assert refused.exit_code == 1 and "不需要修正" in refused.output
    assert ledger.read_inputs("live", _key(days[1])).adjustment == 0.0
    assert runner.invoke(app, [*args, "--force"]).exit_code == 0
    assert runner.invoke(app, ["cash-flow", "live", "--adjust", "12.3", "--date",
                               _key(days[1])]).exit_code == 0  # fmt: skip


# ---------------------------------------------------------------- G4：两个事件叠在同一个生效日


def _split_then_dividend_during_a_halt():
    """D[3] 一拆二，D[4] 每份（拆分后）分红 0.5 元，两天都没有行情，D[5] 复牌。总收益为 0。"""
    rows = {d: (10.0, 10.0) for d in D[:3]} | {d: (4.5, 4.5) for d in D[5:8]}
    actions = {"A": make_actions("A", [(D[3], 0.0, 2.0), (D[4], 0.5, 1.0)])}
    return make_market({"A": make_bars(rows)}, actions)


def test_g4a_reference_price_chains_through_events_in_ex_date_order():
    market = _split_then_dividend_during_a_halt()
    sim = Simulator(market, make_universe("A"), make_costs(), Scripted({D[0]: {"A": 1.0}}))
    account = Account.open(100000)
    records = [sim.step(account, day) for day in D[:6]]
    assert records[5].positions == {"A": 19800}
    assert records[5].nav == pytest.approx(records[2].nav, abs=1e-9)
    assert sim._reference("A", D[5]) == 4.5  # 10 ÷ 2 − 0.5，不是 (10 − 0.5) ÷ 2 = 4.75
    assert rules.chained_reference(10.0, market.effective_actions("A", None, D[5])) == 4.5


def test_g4b_adjusted_price_is_flat_when_the_total_return_is_zero():
    market = _split_then_dividend_during_a_halt()
    adjusted = market.view(D[5]).adjusted_close(["A"])["A"].dropna()
    assert adjusted.iloc[-1] == pytest.approx(adjusted.iloc[0], rel=1e-9)


# ---------------------------------------------------------------- G2、G3、G12：清单与撮合


def _write_xdxr(symbol: str, rows: list[tuple]) -> None:
    frame = pd.DataFrame(
        [
            {"ex_date": pd.Timestamp(day), "category": category, "cash_per_share": cash,
             "bonus_ratio": 0.0, "rights_ratio": 0.0, "split_ratio": ratio}
            for day, category, cash, ratio in rows
        ],
        columns=tdx_xdxr.COLUMNS,
    )  # fmt: skip
    store.write_reference("xdxr", symbol, frame)


@pytest.mark.parametrize(("sell_band", "expected"), [(None, 8.55), (0.02, 9.31)])
def test_g2_ticket_limit_uses_events_that_take_effect_on_resumption(
    quant_home, sell_band, expected
):
    """D[3] 除息 0.5 元，当天没有行情；D[4] 复牌，事件在 D[4] 生效，参考价 9.5。

    卖出不设限价时清单填跌停价 9.5 × 0.9 = 8.55；设 2% 限价时是 9.31。原先清单按除息前的 10 元算。
    """
    rows = {d: (10.0, 10.0) for d in D[:3]} | {d: (9.5, 9.5) for d in D[4:7]}
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[3], 0.5, 1.0)])})
    universe = make_universe("A")
    _write_xdxr("A", [(D[3], "dividend", 0.5, 1.0)])
    sim = _sim(market, universe, {D[0]: {"A": 0.5}, D[2]: {}})
    account = Account.open(100000)
    for day in D[:4]:
        sim.step(account, day)
    assert [(o.side, o.quantity) for o in account.pending] == [("sell", 4900)]
    ticket = ticket_module.build_ticket(
        "t", account, account.pending, market.truncated(D[3]), universe, LIMITS, D[3], D[4], NAV,
        sell_band=sell_band,
    )  # fmt: skip
    (line,) = ticket.lines
    assert line.limit_price == expected
    assert line.amount == 4900 * 9.5  # 卖出金额按除权后的参考价估算


def test_g3_ticket_on_a_consolidation_day_shows_what_will_actually_be_matched(quant_home):
    rows = {d: (10.0, 10.0) for d in D[:3]} | {d: (20.0, 20.0) for d in D[3:6]}
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[3], 0.0, 0.5)])})
    universe = make_universe("A")
    _write_xdxr("A", [(D[3], "split", 0.0, 0.5)])
    sim = _sim(market, universe, {D[2]: {"A": 1.0}})
    account = Account.open(50000)
    for day in D[:3]:
        sim.step(account, day)
    assert [(o.side, o.quantity) for o in account.pending] == [("buy", 4900)]
    # 执行日的事件这时还没有确认，行情对象里没有，清单从通达信的原始记录里读到它
    ticket = ticket_module.build_ticket(
        "t", account, account.pending, market.truncated(D[2]), universe, LIMITS, D[2], D[3], NAV
    )
    (line,) = ticket.lines
    fill = sim.step(account, D[3]).fills[0]
    assert (fill.quantity, fill.amount) == (2400, 48000.0)
    assert (line.quantity, line.limit_price, line.amount) == (2400, 20.4, 48960.0)
    assert ticket.blocked == [] and "折算前是 4,900" in line.note


def test_g12_closing_a_position_on_its_split_day_is_not_flagged_as_unplanned():
    rows = {D[0]: (10.0, 10.0), D[1]: (10.0, 10.0), D[2]: (5.0, 5.0), D[3]: (5.0, 5.0)}
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[2], 0.0, 2.0)])})
    sim = _sim(market, make_universe("A"), {D[1]: {}})
    account = Account.open(100000)
    sim.step(account, D[0], broker_fills=[_broker(D[0], "A", "buy", 1000, 10.0)])
    planned = sim.step(account, D[1], broker_fills=[]).orders
    assert [(o.side, o.quantity, o.close_position) for o in planned] == [("sell", 1000, True)]
    record = sim.step(account, D[2], broker_fills=[_broker(D[2], "A", "sell", 2000, 5.0)])
    assert account.positions == {} and account.pending == []
    assert record.rejected == []


def test_g12b_a_close_order_carried_across_a_consolidation_keeps_up_with_the_position(quant_home):
    # D[3] 合并（2 并 1）当天开盘跌停，清仓单顺延：挂单的数量要跟着折算后的持仓走
    rows = {d: (10.0, 10.0) for d in D[:3]} | {D[3]: (18.0, 18.0), D[4]: (18.0, 18.0)}
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[3], 0.0, 0.5)])})
    universe = make_universe("A")
    sim = _sim(market, universe, {D[0]: {"A": 0.5}, D[2]: {}})
    account = Account.open(100000)
    for day in D[:4]:
        record = sim.step(account, day)
    assert record.positions == {"A": 2450} and "跌停" in record.rejected[0]["reason"]
    assert [(o.quantity, o.close_position) for o in account.pending] == [(2450, True)]
    ticket = ticket_module.build_ticket(
        "t", account, account.pending, market.truncated(D[3]), universe, LIMITS, D[3], D[4], NAV
    )
    assert [line.quantity for line in ticket.lines] == [2450]
    assert ticket.blocked == []


# ---------------------------------------------------------------- G5、G6、G7：记账路径


def _bought_before_a_split(known_until: pd.Timestamp | None = None):
    full = make_market(
        {"A": make_bars({D[0]: (10.0, 10.0), D[1]: (5.0, 5.0), D[2]: (5.0, 5.0)})},
        {"A": make_actions("A", [(D[1], 0.0, 2.0)])},
    )
    account = Account.open(100000)
    _sim(full, make_universe("A")).step(
        account, D[0], broker_fills=[_broker(D[0], "A", "buy", 1000, 10.0)]
    )
    market = full if known_until is None else full.truncated(known_until)
    return _sim(market, make_universe("A")), account


def test_g5a_fill_on_a_split_day_without_that_days_bar_gets_a_clear_message():
    sell = _broker(D[1], "A", "sell", 2000, 5.0)
    with_data, account = _bought_before_a_split()
    assert fills_module.dry_run(with_data, account, [sell], D[1]) == ""
    # 当天的行情还没到：不说「可卖数量不足」，说清楚是在等行情
    same_day, account = _bought_before_a_split(known_until=D[1])
    assert fills_module.dry_run(same_day, account, [sell], D[1]) == ""
    late, account = _bought_before_a_split(known_until=D[0])
    assert late.market.pending_actions("A", D[1], D[1]) == []  # 事件本身也还没确认，不在行情里
    assert "可卖数量不足" in fills_module.dry_run(late, account, [sell], D[1])


def test_g5b_open_price_of_a_real_fill_is_taken_when_the_day_is_booked():
    full = make_market({"A": make_bars({d: (10.0, 10.0) for d in D})})
    universe = make_universe("A")
    rows = [{"symbol": "A", "side": "buy", "quantity": 1000, "price": 10.01, "amount": 10010.0,
             "commission": 5.0, "stamp_duty": 0.0, "transfer_fee": 0.0}]  # fmt: skip
    yesterday = full.truncated(D[0])  # 导入时本地数据只到前一个交易日
    (fill,) = fills_module.consolidate(rows, D[1], [], yesterday, universe, make_costs())
    assert fill.open_price == 0.0
    account = Account.open(100000)
    sim = _sim(full, universe)
    sim.step(account, D[0], broker_fills=[])
    record = sim.step(account, D[1], broker_fills=[fill])
    assert record.fills[0].open_price == 10.0 and fill.open_price == 0.0  # 不改传进来的对象
    quality = fills_module.execution_quality([record.to_dict()["fills"][0]], [], make_costs())
    assert quality.iloc[0]["slippage_vs_open"] == pytest.approx(0.001)


def test_g6_real_fill_while_an_action_waits_for_an_unconfirmed_bar_is_refused_clearly():
    """原始用例要求这笔成交能记进去（让事件提前生效）。没有那样做：当天没有已确认的价格，
    折算后的持仓无法估值，净值会跳。改成明确说明在等什么，行情确认后同一个文件就能导入。
    """
    rows = {d: (10.0, 10.0) for d in D[:2]} | {d: (5.0, 5.0) for d in D[3:6]}  # D[2] 待查
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[2], 0.0, 2.0)])})
    sim = _sim(market, make_universe("A"))
    account = Account.open(100000)
    sim.step(account, D[0], broker_fills=[_broker(D[0], "A", "buy", 1000, 10.0)])
    sim.step(account, D[1], broker_fills=[])
    problem = fills_module.dry_run(sim, account, [_broker(D[2], "A", "sell", 2000, 5.0)], D[2])
    assert "行情还没有被确认" in problem and "2026-01-07" in problem
    # 当天没有成交时照常走过这一天，事件留到 D[3] 生效
    assert sim.step(account, D[2], broker_fills=[]).positions == {"A": 1000}
    assert sim.step(account, D[3], broker_fills=[]).positions == {"A": 2000}


def test_g7_t0_sell_buy_sell_on_one_symbol_is_bookable():
    market = make_market({"A": make_bars({d: (10.0, 10.0) for d in D})})
    sim = _sim(market, make_universe("A", t0=("A",)))
    account = Account(cash=100.0, units=5100.0, positions={"A": Position(500, 500, 5000.0)})
    fills = [_broker(D[0], "A", "sell", 1000, 10.0, 10.0), _broker(D[0], "A", "buy", 500, 10.0)]
    record = sim.step(account, D[0], broker_fills=fills)
    # 卖 1000 分两段记：先卖可卖的 500，买回 500 之后再卖 500。现金 100 + 10000 − 10 − 5005 = 5085
    assert account.positions == {} and account.cash == 5085.0
    assert [(f.side, f.quantity, f.amount) for f in record.fills] == [
        ("sell", 1000, 10000.0), ("buy", 500, 5000.0)]  # fmt: skip
    # T+1 的品种买回来的当天不可卖，同样的成交记不进去
    t1 = _sim(market, make_universe("A"))
    account = Account(cash=100.0, units=5100.0, positions={"A": Position(500, 500, 5000.0)})
    assert "可卖数量不足" in fills_module.dry_run(t1, account, fills, D[0])


def test_a_fill_booked_in_two_parts_adds_up_to_the_cent():
    market = make_market({"A": make_bars({d: (3.333, 3.333) for d in D})})
    sim = _sim(market, make_universe("A", t0=("A",)))
    account = Account(cash=5000.0, units=6000.0, positions={"A": Position(300, 300, 1000.0)})
    sell = Fill(_key(D[0]), "A", "sell", 700, 3.333, 2333.1, 5.01, 0.0, 0.0, source="broker")
    buy = _broker(D[0], "A", "buy", 400, 3.333)
    sim.step(account, D[0], broker_fills=[sell, buy])
    assert account.cash == pytest.approx(5000.0 + 2333.1 - 5.01 - 1333.2 - 5.0, abs=1e-9)


# ---------------------------------------------------------------- G8、G13、R2：外部输入


def test_g8_cash_flow_is_checked_in_the_order_it_will_be_booked(quant_home):
    market, days = _live_account(quant_home)
    # 现金 1000：转出 1500 再修正 +2000，合计是正的，但记账时先转出，那一步就过不去
    refused = runner.invoke(
        app,
        ["cash-flow", "live", "--deposit", "-1500", "--adjust", "2000", "--date", _key(days[0])],
    )
    assert refused.exit_code == 1 and "不够转出" in refused.output
    assert runner.invoke(
        app, ["cash-flow", "live", "--deposit", "-500", "--adjust", "-400", "--date", _key(days[0])]
    ).exit_code == 0  # fmt: skip
    (entry,) = ledger.advance("live", days[0], market)
    assert entry["record"]["cash"] == 100.0


def test_g13_fills_none_does_not_silently_discard_fills_already_imported(quant_home):
    market, days = _live_account(quant_home, cash=20000.0)
    imported = fills_module.fills_to_dicts([_broker(days[0], "510300.SH", "buy", 1000, 4.0)])
    ledger.write_inputs("live", _key(days[0]), ledger.DayInputs(fills=imported))
    refused = runner.invoke(app, ["fills-none", "live", "--date", _key(days[0])])
    assert refused.exit_code == 1 and "--discard" in refused.output
    assert ledger.read_inputs("live", _key(days[0])).fills == imported
    assert (
        runner.invoke(app, ["fills-none", "live", "--date", _key(days[0]), "--discard"]).exit_code
        == 0
    )
    assert ledger.read_inputs("live", _key(days[0])).fills == []


def test_r2_inputs_cannot_be_written_while_the_account_is_being_advanced(quant_home):
    market, days = _live_account(quant_home)
    with ledger.account_lock("live"):
        with pytest.raises(ledger.LedgerError, match="正被另一个进程处理"):
            ledger.write_inputs("live", _key(days[0]), ledger.DayInputs(deposit=1.0), wait=0)
    assert ledger.read_inputs("live", _key(days[0])).deposit == 0.0


# ---------------------------------------------------------------- G14：step 失败不留半截状态


def test_g14_a_step_that_fails_midway_leaves_the_account_object_untouched():
    market = make_market({"A": make_bars({d: (10.0, 10.0) for d in D}),
                          "B": make_bars({d: (10.0, 10.0) for d in D})})  # fmt: skip
    sim = _sim(market, make_universe("A", "B"))
    account = Account.open(1000)
    before = account.to_dict()
    with pytest.raises(ValueError, match="修正后为负"):
        sim.step(account, D[0], deposit=500.0, adjustment=-5000.0)
    assert account.to_dict() == before

    account = Account(cash=100.0, units=5100.0, positions={"A": Position(500, 500, 5000.0)})
    before = account.to_dict()
    fills = [_broker(D[0], "A", "sell", 500, 10.0), _broker(D[0], "B", "buy", 1000, 10.0)]
    with pytest.raises(ValueError, match="现金不足"):
        sim.step(account, D[0], broker_fills=fills)
    assert account.to_dict() == before


# ---------------------------------------------------------------- G16：持仓修正


def test_g16_position_adjustment_books_the_one_share_a_fund_rounded_up():
    """512100 在 2022 年合并时把零头进一，账面是舍去，实际比账面多 1 份。清仓时卖出的是实际的数。"""
    rows = {
        D[0]: (2.0, 2.0),
        D[1]: (5.4712, 5.4712),
        D[2]: (5.4712, 5.4712),
        D[3]: (5.4712, 5.4712),
    }
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[1], 0.0, 0.36555)])})
    sim = _sim(market, make_universe("A"), {D[1]: {}})
    account = Account.open(20000)
    sim.step(account, D[0], broker_fills=[_broker(D[0], "A", "buy", 9900, 2.0)])
    record = sim.step(account, D[1], broker_fills=[])
    assert record.positions == {"A": 3618} and record.orders[0].close_position
    sell = _broker(D[2], "A", "sell", 3619, 5.471)
    assert "可卖数量不足" in fills_module.dry_run(sim, account, [sell], D[2])
    record = sim.step(account, D[2], broker_fills=[sell], position_adjustments={"A": 1})
    assert record.events == [{"type": "position_adjustment", "symbol": "A", "delta": 1,
                              "before": 3618, "after": 3619}]  # fmt: skip
    assert account.positions == {} and account.pending == [] and record.rejected == []
    with pytest.raises(ValueError, match="持仓修正后为负"):
        sim.step(account, D[3], position_adjustments={"A": -1})


def test_g16_position_adjust_command_writes_the_difference_and_survives_verify(quant_home):
    market, days = _live_account(quant_home, cash=20000.0)
    buy = fills_module.fills_to_dicts([_broker(days[0], "510300.SH", "buy", 1000, 4.0)])
    ledger.write_inputs("live", _key(days[0]), ledger.DayInputs(fills=buy))
    ledger.advance("live", days[0], market)
    args = ["position-adjust", "live", "-p", "510300=1001", "--reason", "折算进一", "--date"]
    assert "下一个要处理的交易日" in runner.invoke(app, [*args, _key(days[2])]).output
    assert runner.invoke(app, [*args, _key(days[1])]).exit_code == 0
    inputs = ledger.read_inputs("live", _key(days[1]))
    assert inputs.positions == {"510300.SH": 1} and "折算进一" in inputs.note
    (entry,) = ledger.advance("live", days[1], market)
    assert entry["record"]["positions"] == {"510300.SH": 1001}
    assert entry["record"]["equity"] == pytest.approx(20000 - 5 + 4.0)  # 多出的 1 份计入收益
    assert ledger.verify("live", market) == []


# ---------------------------------------------------------------- G9、G10、G11


def _raw(per_source, last):
    days = pd.bdate_range("2026-03-02", periods=30)
    rows = []
    for source, prices in per_source.items():
        for day, price in zip(days[:-1], prices, strict=True):
            rows.append((source, day, price, price, price, price, 1000.0))
        rows.append((source, days[-1], *last[source], 1000.0))
    frame = pd.DataFrame(rows, columns=["source", "date", "open", "high", "low", "close", "volume"])
    frame["amount"] = float("nan")
    frame["symbol"] = "X"
    return frame


def test_g9_a_coarse_source_does_not_end_up_as_the_donor_of_the_whole_row():
    fine = [round(1.2 + 0.001 * (i % 9 + 1), 3) for i in range(29)]
    raw = _raw(
        {"tdx": fine, "baostock": fine, "sina": [round(p, 2) for p in fine]},
        {
            "tdx": (1.234, 1.26, 1.22, 1.251),
            "baostock": (1.251, 1.26, 1.22, 1.234),
            "sina": (1.23, 1.26, 1.22, 1.23),
        },
    )
    row = curate.curate_frames("X", raw, None).iloc[-1]
    # 四列都站在多数一边的只有 2 位小数的来源；它可以投票，但取值来自 3 位小数的来源
    assert (row["status"], row["open"], row["close"]) == (curate.OK, 1.234, 1.234)


DAY = pd.Timestamp("2026-01-06")
ONE = make_universe("510300.SH")
HEADER = "成交日期,证券代码,操作,成交数量,成交均价,成交金额\n"


def _parse(tmp_path, *lines: str) -> list[dict]:
    path = tmp_path / "fills.csv"
    path.write_text(HEADER + "\n".join(lines) + "\n", encoding="utf-8")
    return fills_module.parse_fills(path, DAY, ONE)


@pytest.mark.parametrize(
    "date_text", ["2026年01月06日", "2026年1月6日", "2026/1/6", "2026-01-06 09:25:03", "20260106"]
)
def test_g10a_year_first_dates_are_read(tmp_path, date_text):
    rows = _parse(tmp_path, f"{date_text},510300,证券买入,1000,4.000,4000.00")
    assert [r["quantity"] for r in rows] == [1000]


@pytest.mark.parametrize("date_text", ["06/01/2026", "46028", "1月6日", "2026116", ""])
def test_g10a_a_date_that_cannot_be_read_is_reported_not_skipped(tmp_path, date_text):
    with pytest.raises(fills_module.FillImportError, match="认不出成交日期"):
        _parse(tmp_path, f"{date_text},510300,证券买入,1000,4.000,4000.00")


def test_g10a_a_file_with_only_other_days_says_which_days(tmp_path):
    with pytest.raises(fills_module.FillImportError, match="只有这些日期的：2026-01-05"):
        _parse(tmp_path, "20260105,510300,证券买入,1000,4.000,4000.00")
    # 混着别的日子的文件照常只取当天的
    rows = _parse(tmp_path, "20260105,510300,证券买入,1000,4.000,4000.00",
                  "20260106,510300,证券买入,500,4.100,2050.00")  # fmt: skip
    assert [r["quantity"] for r in rows] == [500]


def test_g10b_a_row_with_quantity_and_amount_but_no_price_is_not_dropped(tmp_path):
    (row,) = _parse(tmp_path, "20260106,510300,证券买入,1000,,4000.00")
    assert (row["quantity"], row["price"], row["amount"]) == (1000, 4.0, 4000.0)
    with pytest.raises(fills_module.FillImportError, match="既没有价格也没有金额"):
        _parse(tmp_path, "20260106,510300,证券买入,1000,,")
    with pytest.raises(fills_module.FillImportError, match="没有数量"):
        _parse(tmp_path, "20260106,510300,证券买入,,4.000,4000.00")
    assert _parse(tmp_path, "合计,,,,,") == []  # 没有任何数字的行才可以跳过


def test_g10c_numbers_written_for_excel_are_read_and_junk_is_a_clean_error(tmp_path):
    (row,) = _parse(tmp_path, '20260106,510300,证券买入,"=""1000""",4.000,"4,000.00"')
    assert (row["quantity"], row["amount"]) == (1000, 4000.0)
    with pytest.raises(fills_module.FillImportError, match="认不出的数字"):
        _parse(tmp_path, "20260106,510300,证券买入,1000股,4.000,4000.00")


def test_g11_daily_report_shows_the_receivable_dividend(quant_home):
    symbols = ("510300.SH", "159915.SZ")
    days = pd.bdate_range("2026-01-05", periods=60)
    close = [round(2.0 * 1.003**i - (0.05 if i >= 40 else 0.0), 3) for i in range(60)]
    open_ = [close[0], *close[:-1]]
    open_[40] = round(open_[40] - 0.05, 3)
    rising = pd.DataFrame(
        {"open": open_, "high": [max(o, c) for o, c in zip(open_, close, strict=True)],
         "low": [min(o, c) for o, c in zip(open_, close, strict=True)], "close": close,
         "volume": 1e9},
        index=days,
    )  # fmt: skip
    flat = pd.DataFrame({"open": 3.0, "high": 3.0, "low": 3.0, "close": 3.0, "volume": 1e9},
                        index=days)  # fmt: skip
    actions = {symbols[0]: make_actions(symbols[0], [(days[40], 0.05, 1.0)])}
    market = make_market({symbols[0]: rising, symbols[1]: flat}, actions, days)
    ledger.create_account(
        ledger.AccountConfig("acct", ledger.PAPER, 20000.0, _key(days[25]),
                             {"lookback": 20, "top_k": 1, "frequency": "weekly"}),
        make_universe(*symbols),
        make_costs(),
    )  # fmt: skip
    ledger.advance("acct", days[43], market)
    last = ledger.read_journal("acct")[-1]
    assert last["record"]["receivable"] > 0 and last["record"]["events"] == []
    path = report.build_report("acct", market, problems=[], mismatches=[], ticket=None, names={})
    html = path.read_text(encoding="utf-8")
    assert "应收分红 510300.SH" in html and f"{last['record']['receivable']:,.2f}" in html
    assert "应收分红" in runner.invoke(app, ["account-status", "acct"]).output
