"""实盘记账路径：应收分红、除权日、成交的记账顺序、外部输入的误用。

每条用例断言的是「应当如此」的行为，在当前代码下失败。编号对应 review/B2_code_review.md。
"""

from __future__ import annotations

import pandas as pd
import pytest
from qhelpers import DAYS, Scripted, make_actions, make_bars, make_costs, make_market, make_universe
from typer.testing import CliRunner

from quant.backtest.account import Account, Fill, Position
from quant.backtest.simulator import Simulator
from quant.execution import fills as fills_module
from quant.paper import ledger

D = DAYS
LONG = pd.bdate_range("2026-01-05", periods=14)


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
    分红实际已经到了券商账户（规则文档：实际到账是除息后 3 至 7 个交易日）。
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


def test_g1a_real_buy_paid_with_a_dividend_that_already_arrived_can_be_booked():
    sim, account, fills = _held_a_with_a_dividend_then_rotate_to_b()
    # 清单上的 4900 份是按「含应收分红的总资产」算出来的，照清单成交却记不进账面
    assert fills_module.dry_run(sim, account, fills, LONG[6]) == ""


def test_g1b_reconcile_explains_a_cash_gap_that_equals_the_receivable():
    sim, account, _ = _held_a_with_a_dividend_then_rotate_to_b()
    # 分红提前到账：券商现金 = 账面现金 + 应收。操作手册说这种差异「不用修正」，
    # 对账却把它标成不一致，并提示用 cash-flow --adjust 修正
    rows = fills_module.compare_positions(account, account.cash + 495.0, {"A": 9900}, 1.0)
    cash = rows[0]
    assert cash["ok"] or any("应收" in str(row["item"]) for row in rows), rows


def test_g1c_adjusting_for_an_early_dividend_as_the_cli_suggests_counts_it_twice():
    sim, account, fills = _held_a_with_a_dividend_then_rotate_to_b()
    # G1a 的成交记不进去，命令行让先对账；对账显示现金少 495 元，并提示用 --adjust 修正。照做：
    sim.step(account, LONG[6], broker_fills=fills, adjustment=495.0)
    assert account.cash == 385.0  # 此刻与券商一致
    for day in LONG[7:11]:
        sim.step(account, day, broker_fills=[])
    # LONG[10] 账面的应收「到账」，同一笔分红又进了一次现金。券商账户里始终是 385 元
    assert account.cash == 385.0


# ---------------------------------------------------------------- G5：导入成交时当天的行情还没有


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


def test_g5a_import_check_before_the_days_data_arrives_does_not_blame_the_book():
    """操作手册的顺序是「收盘后先 fills-import，再 run-daily」，而当天的行情是 run-daily 才取的。

    导入时本地数据只到前一个交易日，当天生效的拆分在试记里不会发生，卖出折算后的全部份额被拒绝，
    提示还是「账面可能与实际不符，先对账」。数据到了以后同一个文件又能导入。
    """
    sell = _broker(D[1], "A", "sell", 2000, 5.0)
    with_data, account = _bought_before_a_split()
    assert fills_module.dry_run(with_data, account, [sell], D[1]) == ""
    without_data, account = _bought_before_a_split(known_until=D[0])
    assert "可卖数量不足" not in fills_module.dry_run(without_data, account, [sell], D[1])


def test_g5b_open_price_of_a_real_fill_is_taken_when_the_day_is_booked():
    """fills-import 在导入时取当天开盘价；按手册的顺序这时还没有当天的行情，存下的是 0。

    之后 execution-stats 的「相对开盘价的滑点」永远算不出来。记账那一刻行情已经有了，应当在那时补上。
    """
    full = make_market({"A": make_bars({d: (10.0, 10.0) for d in D})})
    universe = make_universe("A")
    rows = [{"symbol": "A", "side": "buy", "quantity": 1000, "price": 10.01, "amount": 10010.0,
             "commission": 5.0, "stamp_duty": 0.0, "transfer_fee": 0.0}]  # fmt: skip
    yesterday = full.truncated(D[0])  # 导入时本地数据只到前一个交易日
    (fill,) = fills_module.consolidate(rows, D[1], [], yesterday, universe, make_costs())
    account = Account.open(100000)
    sim = _sim(full, universe)
    sim.step(account, D[0], broker_fills=[])
    record = sim.step(account, D[1], broker_fills=[fill])
    assert record.fills[0].open_price == 10.0
    quality = fills_module.execution_quality([record.to_dict()["fills"][0]], [], make_costs())
    assert "slippage_vs_open" in quality.columns


# ---------------------------------------------------------------- G6：除权日行情待查，但当天实际有成交


def test_g6_real_sell_on_a_split_day_whose_bar_is_still_unconfirmed():
    """除权日的行情在清洗层待查时（对系统等同于没有），拆分推迟到下一根行情才生效。

    但券商那边当天已经按折算后的份额成交了：真实成交本身就证明这一天有交易，
    卖出 2000 份却被账面的 1000 份挡住。要等这一天的行情被确认才能导入。
    """
    rows = {d: (10.0, 10.0) for d in D[:2]} | {d: (5.0, 5.0) for d in D[3:6]}  # D[2] 待查
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[2], 0.0, 2.0)])})
    sim = _sim(market, make_universe("A"))
    account = Account.open(100000)
    sim.step(account, D[0], broker_fills=[_broker(D[0], "A", "buy", 1000, 10.0)])
    sim.step(account, D[1], broker_fills=[])
    sell = _broker(D[2], "A", "sell", 2000, 5.0)
    assert fills_module.dry_run(sim, account, [sell], D[2]) == ""


# ---------------------------------------------------------------- G7：同一只当天可卖的证券，先卖后买再卖


def test_g7_t0_sell_buy_sell_on_one_symbol_is_bookable():
    """持有 500 份、现金 100 元。当天：卖 500 → 用卖出的钱买回 500 → 再卖 500。

    合并后是「卖 1000、买 500」。卖 1000 超过开盘时的可卖数量，被排到买入之后；
    买入又没有钱（钱来自那笔卖出），于是整批成交记不进去。
    """
    market = make_market({"A": make_bars({d: (10.0, 10.0) for d in D})})
    sim = _sim(market, make_universe("A", t0=("A",)))
    account = Account(cash=100.0, units=5100.0, positions={"A": Position(500, 500, 5000.0)})
    fills = [_broker(D[0], "A", "sell", 1000, 10.0, 10.0), _broker(D[0], "A", "buy", 500, 10.0)]
    assert fills_module.dry_run(sim, account, fills, D[0]) == ""


# ---------------------------------------------------------------- G12：折算日清仓被标成「计划外的成交」


def test_g12_closing_a_position_on_its_split_day_is_not_flagged_as_unplanned():
    rows = {D[0]: (10.0, 10.0), D[1]: (10.0, 10.0), D[2]: (5.0, 5.0), D[3]: (5.0, 5.0)}
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[2], 0.0, 2.0)])})
    sim = _sim(market, make_universe("A"), {D[1]: {}})
    account = Account.open(100000)
    sim.step(account, D[0], broker_fills=[_broker(D[0], "A", "buy", 1000, 10.0)])
    planned = sim.step(account, D[1], broker_fills=[]).orders
    assert [(o.side, o.quantity, o.close_position) for o in planned] == [("sell", 1000, True)]
    # 清单：清仓 A。D[2] 一拆二，实际卖出折算后的全部 2000 份——正是清单要求的
    record = sim.step(account, D[2], broker_fills=[_broker(D[2], "A", "sell", 2000, 5.0)])
    assert account.positions == {} and account.pending == []
    assert record.rejected == []


# ---------------------------------------------------------------- G8：资金进出与现金修正的登记检查


def _live_account(quant_home, cash=1000.0):
    days = pd.bdate_range("2026-01-05", periods=10)
    market = make_market({"510300.SH": make_bars({d: (4.0, 4.0) for d in days})}, {}, days)
    ledger.create_account(
        ledger.AccountConfig("live", ledger.LIVE, cash, _key(days[0]),
                             {"lookback": 20, "top_k": 1, "frequency": "weekly"}),
        make_universe("510300.SH"),
        make_costs(),
    )  # fmt: skip
    return market, days


def test_g8_cash_flow_accepted_at_registration_is_bookable_on_its_day(quant_home):
    """登记时检查的是「现金 + 转出 + 修正 ≥ 0」，记账时却是先转出、后修正，各查各的。

    登记通过的组合到了那天记不进去，账户停住（要再登记一笔相反的数才能解开）。
    """
    from quant.ops.cli import app

    market, days = _live_account(quant_home)
    result = CliRunner().invoke(
        app, ["cash-flow", "live", "--deposit", "-1500", "--adjust", "2000", "--date", _key(days[0])]
    )
    if result.exit_code != 0:
        return  # 登记时就拒绝也是对的
    added = ledger.advance("live", days[0], market)  # 现在：ValueError 现金不足以转出
    assert [e["date"] for e in added] == [_key(days[0])]


def test_g13_fills_none_does_not_silently_discard_fills_already_imported(quant_home):
    from quant.ops.cli import app

    market, days = _live_account(quant_home, cash=20000.0)
    imported = fills_module.fills_to_dicts([_broker(days[0], "510300.SH", "buy", 1000, 4.0)])
    ledger.write_inputs("live", _key(days[0]), ledger.DayInputs(fills=imported))
    result = CliRunner().invoke(app, ["fills-none", "live", "--date", _key(days[0])])
    kept = ledger.read_inputs("live", _key(days[0])).fills
    # 手一滑执行了 fills-none：要么拒绝，要么保留已导入的成交。现在是不声不响地清空，买入的 1000 份从此不在账上
    assert result.exit_code != 0 or kept == imported


# ---------------------------------------------------------------- G14：step 中途失败后的账户对象


def test_g14_a_step_that_fails_midway_leaves_the_account_object_untouched():
    """tests/test_review_b.py 的 t11 断言「被拒绝的一步不留下半截状态」，那只对第一道检查成立。

    日志不受影响（advance 在 step 成功之后才写）；这里说的是内存里的账户对象。
    """
    market = make_market({"A": make_bars({d: (10.0, 10.0) for d in D}),
                          "B": make_bars({d: (10.0, 10.0) for d in D})})  # fmt: skip
    sim = _sim(market, make_universe("A", "B"))
    account = Account.open(1000)
    before = account.to_dict()
    with pytest.raises(ValueError, match="修正后为负"):
        sim.step(account, D[0], deposit=500.0, adjustment=-5000.0)
    assert account.to_dict() == before  # 现在：转入的 500 元已经记进了现金、份额和本金

    account = Account(cash=100.0, units=5100.0, positions={"A": Position(500, 500, 5000.0)})
    before = account.to_dict()
    fills = [_broker(D[0], "A", "sell", 500, 10.0), _broker(D[0], "B", "buy", 1000, 10.0)]
    with pytest.raises(ValueError, match="现金不足"):
        sim.step(account, D[0], broker_fills=fills)
    assert account.to_dict() == before  # 现在：A 已经卖掉了
