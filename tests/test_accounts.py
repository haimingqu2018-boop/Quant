"""账户日志、每日流程、实盘执行的测试。全部在临时目录里用合成行情运行。"""

import json

import numpy as np
import pandas as pd
import pytest
from conftest import make_actions, make_costs, make_market, make_universe

from quant.backtest.account import Account, Fill, Order
from quant.backtest.runner import run_backtest
from quant.execution import fills as fills_module
from quant.execution import ticket as ticket_module
from quant.paper import ledger
from quant.strategy.etf_rotation import EtfRotation

PARAMS = {"lookback": 20, "top_k": 1, "frequency": "weekly"}
SYMBOLS = ("510300.SH", "159915.SZ", "518880.SH")


def _market(n=140, seed=11):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2026-01-05", periods=n)
    bars = {}
    for symbol in SYMBOLS:
        close = np.round(2.0 * np.exp(np.cumsum(rng.normal(0.0006, 0.012, n))), 3)
        open_ = np.round(np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.003, n)), 3)
        bars[symbol] = pd.DataFrame(
            {"open": open_, "high": np.maximum(open_, close), "low": np.minimum(open_, close),
             "close": close, "volume": 1e9}, index=days,
        )  # fmt: skip
    actions = {SYMBOLS[0]: make_actions(SYMBOLS[0], [(days[70], 0.03, 1.0)])}
    return make_market(bars, actions, days), days


def _setup(quant_home, mode=ledger.PAPER, start_index=30, name="acct"):
    market, days = _market()
    universe = make_universe(*SYMBOLS, t0=("518880.SH",))
    costs = make_costs(slippage_rate=0.0005)
    ledger.create_account(
        ledger.AccountConfig(name, mode, 20000.0, f"{days[start_index]:%Y-%m-%d}", dict(PARAMS)),
        universe,
        costs,
    )
    return market, days, universe, costs


# ---------------------------------------------------------------- 模拟盘


def test_paper_account_matches_backtest_exactly(quant_home):
    market, days, universe, costs = _setup(quant_home)
    ledger.advance("acct", days[-1], market)
    entries = ledger.read_journal("acct")
    backtest = run_backtest(market, universe, costs, EtfRotation(list(SYMBOLS), **PARAMS),
                            days[30], days[-1])  # fmt: skip
    assert [e["record"] for e in entries] == [r.to_dict() for r in backtest.records]
    assert sum(len(e["record"]["fills"]) for e in entries) > 4


def test_advancing_day_by_day_equals_advancing_in_one_go(quant_home):
    market, days, universe, costs = _setup(quant_home, name="daily")
    for day in days[30:]:
        # 每天只能看到当天及以前的数据，像真实运行那样
        added = ledger.advance("daily", day, market.truncated(day))
        assert [e["date"] for e in added] == [f"{day:%Y-%m-%d}"]
    ledger.create_account(
        ledger.AccountConfig("bulk", ledger.PAPER, 20000.0, f"{days[30]:%Y-%m-%d}", dict(PARAMS)),
        universe,
        costs,
    )
    ledger.advance("bulk", days[-1], market)
    daily = [(e["record"], e["state"]) for e in ledger.read_journal("daily")]
    bulk = [(e["record"], e["state"]) for e in ledger.read_journal("bulk")]
    assert daily == bulk


def test_rerunning_the_same_day_adds_nothing(quant_home):
    market, days, universe, costs = _setup(quant_home)
    assert len(ledger.advance("acct", days[40], market)) == 11
    assert ledger.advance("acct", days[40], market) == []
    assert len(ledger.read_journal("acct")) == 11


def test_missed_days_are_caught_up(quant_home):
    market, days, universe, costs = _setup(quant_home)
    ledger.advance("acct", days[35], market)
    added = ledger.advance("acct", days[50], market)  # 中间两周没开机
    assert [e["date"] for e in added] == [f"{d:%Y-%m-%d}" for d in days[36:51]]


def test_verify_passes_on_untouched_history(quant_home):
    market, days, universe, costs = _setup(quant_home)
    ledger.advance("acct", days[-1], market)
    assert ledger.verify("acct", market) == []


def test_verify_detects_revised_market_data(quant_home):
    market, days, universe, costs = _setup(quant_home)
    ledger.advance("acct", days[-1], market)
    bars = {s: f.copy() for s, f in market.bars.items()}
    bars[SYMBOLS[1]].loc[days[60], ["high", "close"]] *= 1.01  # 来源悄悄改了一天的收盘价
    revised = make_market(bars, market.action_frames, days)
    found = ledger.verify("acct", revised)
    assert found and found[0].date == f"{days[60]:%Y-%m-%d}"
    assert found[0].field == "fingerprint"


def test_verify_detects_a_tampered_journal(quant_home):
    market, days, universe, costs = _setup(quant_home)
    ledger.advance("acct", days[45], market)
    path = ledger.journal_path("acct")
    lines = path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[5])
    entry["record"]["nav"] += 0.01
    lines[5] = json.dumps(entry, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    found = ledger.verify("acct", market)
    assert [(m.date, m.field) for m in found] == [(entry["date"], "nav")]


def test_journal_with_out_of_order_dates_is_refused(quant_home):
    market, days, universe, costs = _setup(quant_home)
    ledger.advance("acct", days[33], market)
    path = ledger.journal_path("acct")
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([*lines, lines[0]]) + "\n", encoding="utf-8")
    with pytest.raises(ledger.LedgerError, match="不是严格递增"):
        ledger.read_journal("acct")


def test_account_cannot_be_overwritten_and_names_are_checked(quant_home):
    universe, costs = make_universe(*SYMBOLS), make_costs()
    config = ledger.AccountConfig("a1", ledger.PAPER, 20000.0, "2026-02-02", dict(PARAMS))
    ledger.create_account(config, universe, costs)
    with pytest.raises(ledger.LedgerError, match="已经存在"):
        ledger.create_account(config, universe, costs)
    for bad in ("a b", "a/b", ""):
        with pytest.raises(ledger.LedgerError):
            ledger.account_dir(bad)
    with pytest.raises(ValueError):
        ledger.create_account(
            ledger.AccountConfig("a2", ledger.PAPER, 20000.0, "2026-02-02", {"lookback": 0}),
            universe,
            costs,
        )
    # 没有标的池的账户建不出来：账户必须带着自己的标的池和费率
    with pytest.raises(ledger.LedgerError, match="没有标的池"):
        ledger.create_account(
            ledger.AccountConfig("a3", ledger.PAPER, 20000.0, "2026-02-02", dict(PARAMS))
        )
    assert ledger.list_accounts() == ["a1"]


def test_account_carries_its_own_universe_and_costs(quant_home):
    market, days, universe, costs = _setup(quant_home)
    config = ledger.load_config("acct")
    assert config.build_universe() == universe
    assert config.build_costs() == costs
    # 518880 当天可卖的设定也跟着存了下来
    assert config.build_universe().instruments["518880.SH"].t0 is True
    assert set(config.sim) == {"cash_buffer", "rebalance_band", "price_band", "sell_band", "dividend_lag",
                               "min_carry_fraction", "etf_buy_protection"}  # fmt: skip


def test_only_one_process_can_advance_an_account(quant_home):
    import os
    import time

    market, days, universe, costs = _setup(quant_home)
    with ledger.account_lock("acct"):
        with pytest.raises(ledger.LedgerError, match="正被另一个进程处理"):
            ledger.advance("acct", days[31], market)
        with pytest.raises(ledger.LedgerError, match="正被另一个进程处理"):
            ledger.rebase("acct", "测试")
    assert ledger.read_journal("acct") == []
    lock = ledger.account_dir("acct") / ".lock"
    assert not lock.exists()
    # 上一次运行异常退出留下的锁：超过一小时的视为残留，自动清掉
    lock.write_text("123", encoding="utf-8")
    old = time.time() - 2 * 3600
    os.utime(lock, (old, old))
    assert len(ledger.advance("acct", days[31], market)) == 2
    assert not lock.exists()


def test_rebase_makes_the_journal_the_starting_point(quant_home):
    market, days, universe, costs = _setup(quant_home)
    ledger.advance("acct", days[60], market)
    bars = {s: f.copy() for s, f in market.bars.items()}
    for symbol in SYMBOLS:
        bars[symbol].loc[days[45], ["high", "close"]] *= 1.01
    revised = make_market(bars, market.action_frames, days)
    assert ledger.verify("acct", revised)
    with pytest.raises(ledger.LedgerError, match="必须写明原因"):
        ledger.rebase("acct", "  ")
    mark = ledger.rebase("acct", "来源修订了 3 月的收盘价")
    assert mark["date"] == f"{days[60]:%Y-%m-%d}"
    assert len(ledger.read_journal("acct")) == 31  # 标记不算在逐日记录里
    assert ledger.verify("acct", revised) == []
    # 之后照常推进，核对从定基那天的状态开始
    ledger.advance("acct", days[80], revised)
    assert ledger.verify("acct", revised) == []
    # 定基之后的日子如果再被改写，仍然查得出来
    bars[SYMBOLS[0]].loc[days[70], ["high", "close"]] *= 1.01
    again = ledger.verify("acct", make_market(bars, market.action_frames, days))
    assert again and again[0].date == f"{days[70]:%Y-%m-%d}"


def test_deposit_is_applied_on_its_day_and_survives_verify(quant_home):
    market, days, universe, costs = _setup(quant_home)
    key = f"{days[40]:%Y-%m-%d}"
    ledger.write_inputs("acct", key, ledger.DayInputs(deposit=10000.0, note="追加资金"))
    ledger.advance("acct", days[60], market)
    entries = {e["date"]: e for e in ledger.read_journal("acct")}
    before, on = entries[f"{days[39]:%Y-%m-%d}"], entries[key]
    assert on["state"]["contributed"] == 30000.0
    # 按上一交易日收盘的净值折成份额，当天开盘前到账
    assert on["record"]["units"] == pytest.approx(
        before["record"]["units"] + 10000.0 / before["record"]["nav"]
    )
    assert on["record"]["events"][0] == {
        "type": "deposit", "amount": 10000.0, "nav": pytest.approx(before["record"]["nav"])
    }  # fmt: skip
    # 当天没有成交时，总资产的变化 = 转入的钱 + 原有持仓当天的盈亏
    assert on["record"]["fills"] == [] and on["record"]["positions"]
    (symbol, shares), = on["record"]["positions"].items()  # fmt: skip
    move = market.bar(symbol, days[40]).close - market.bar(symbol, days[39]).close
    assert on["record"]["equity"] - before["record"]["equity"] == pytest.approx(
        10000.0 + shares * move, abs=0.01
    )
    assert ledger.verify("acct", market) == []
    with pytest.raises(ledger.LedgerError, match="已经处理完"):
        ledger.write_inputs("acct", key, ledger.DayInputs(deposit=1.0))


# ---------------------------------------------------------------- 实盘


def _first_orders(quant_home):
    """把实盘账户推进到第一次出现委托的那天，返回（行情, 日期, 标的池, 成本, 委托, 执行日）。"""
    market, days, universe, costs = _setup(quant_home, mode=ledger.LIVE, name="live")
    for i, day in enumerate(days[30:], 30):
        ledger.advance("live", day, market)
        account = ledger.load_account("live")
        if account.pending:
            return market, days, universe, costs, account.pending, days[i + 1]
    raise AssertionError("合成行情里没有出现任何信号")


def test_live_account_stops_until_fills_are_provided(quant_home):
    market, days, universe, costs, orders, trade_day = _first_orders(quant_home)
    with pytest.raises(ledger.NeedsFills):
        ledger.advance("live", trade_day, market)
    assert ledger.load_account("live").last_day == f"{trade_day - pd.offsets.BDay(1):%Y-%m-%d}"


def test_live_fills_are_booked_and_unfilled_orders_carry_over(quant_home):
    market, days, universe, costs, orders, trade_day = _first_orders(quant_home)
    order = orders[0]
    assert order.side == "buy"
    half = order.quantity // 200 * 100
    bar = market.bar(order.symbol, trade_day)
    key = f"{trade_day:%Y-%m-%d}"
    fill = Fill(key, order.symbol, "buy", half, bar.open + 0.001, round(half * (bar.open + 0.001), 2),
                5.0, 0.0, 0.0, order.reference_price, bar.open, "broker")  # fmt: skip
    ledger.write_inputs("live", key, ledger.DayInputs(fills=fills_module.fills_to_dicts([fill])))
    (entry,) = ledger.advance("live", trade_day, market)
    assert entry["record"]["positions"] == {order.symbol: half}
    assert entry["record"]["fills"][0]["source"] == "broker"
    assert entry["record"]["cash"] == pytest.approx(20000 - fill.amount - 5.0)
    carried = entry["state"]["pending"]
    assert [(o["symbol"], o["quantity"]) for o in carried] == [
        (order.symbol, order.quantity - half)
    ]
    assert "顺延" in entry["record"]["rejected"][0]["reason"]
    assert ledger.verify("live", market) == []


def test_confirming_no_fills_carries_the_order(quant_home):
    market, days, universe, costs, orders, trade_day = _first_orders(quant_home)
    key = f"{trade_day:%Y-%m-%d}"
    ledger.write_inputs("live", key, ledger.DayInputs(fills=[]))
    (entry,) = ledger.advance("live", trade_day, market)
    assert entry["record"]["fills"] == []
    assert len(entry["state"]["pending"]) == len(orders)


def test_unplanned_fill_is_flagged(quant_home):
    market, days, universe, costs, orders, trade_day = _first_orders(quant_home)
    other = next(s for s in SYMBOLS if s != orders[0].symbol)
    key = f"{trade_day:%Y-%m-%d}"
    fill = Fill(key, other, "buy", 100, 2.0, 200.0, 5.0, 0.0, 0.0, 0.0, 2.0, "broker")
    ledger.write_inputs("live", key, ledger.DayInputs(fills=fills_module.fills_to_dicts([fill])))
    (entry,) = ledger.advance("live", trade_day, market)
    reasons = [r["reason"] for r in entry["record"]["rejected"]]
    assert any("计划外" in r for r in reasons)


def test_cash_adjustment_changes_nav_but_not_units(quant_home):
    market, days, universe, costs = _setup(quant_home, mode=ledger.LIVE, name="live")
    key = f"{days[30]:%Y-%m-%d}"
    ledger.write_inputs("live", key, ledger.DayInputs(adjustment=12.34, note="利息"))
    (entry,) = ledger.advance("live", days[30], market)
    assert entry["state"]["units"] == 20000.0
    assert entry["record"]["nav"] == pytest.approx(20012.34 / 20000)


# ---- 成交文件


def _write_csv(path, text, encoding="utf-8-sig"):
    path.write_text(text, encoding=encoding)
    return path


def test_parse_broker_export_with_chinese_columns_and_gbk(tmp_path):
    universe = make_universe(*SYMBOLS)
    text = (
        "成交日期,证券代码,证券名称,操作,成交数量,成交均价,成交金额,手续费,印花税,过户费\n"
        "20260309,510300,沪深300ETF,证券买入,3000,4.012,12036.00,5.00,0.00,0.00\n"
        "20260309,510300,沪深300ETF,证券买入,1900,4.014,7626.60,5.00,0.00,0.00\n"
        "20260309,159915,创业板ETF,证券卖出,5000,2.230,11150.00,5.00,0.00,0.00\n"
        "20260306,518880,黄金ETF,证券买入,100,5.0,500.00,5.00,0.00,0.00\n"
    )
    path = _write_csv(tmp_path / "成交.csv", text, encoding="gbk")
    day = pd.Timestamp("2026-03-09")
    rows = fills_module.parse_fills(path, day, universe)
    assert len(rows) == 3  # 别的日期的那一行被排除
    market = make_market({s: pd.DataFrame({"open": [4.0], "high": [4.1], "low": [3.9],
                                           "close": [4.0], "volume": [1e9]}, index=[day])
                          for s in SYMBOLS}, days=[day])  # fmt: skip
    pending = [Order("510300.SH", "buy", 4900, "2026-03-06", False, 4.0)]
    fills = fills_module.consolidate(rows, day, pending, market, universe, make_costs())
    buy = next(f for f in fills if f.side == "buy")
    assert (buy.quantity, buy.amount, buy.commission) == (4900, 19662.6, 10.0)
    assert buy.price == pytest.approx(19662.6 / 4900)
    assert (buy.reference_price, buy.open_price, buy.source) == (4.0, 4.0, "broker")


def test_missing_fee_column_is_estimated_and_marked(tmp_path):
    universe = make_universe(*SYMBOLS)
    day = pd.Timestamp("2026-03-09")
    path = _write_csv(
        tmp_path / "f.csv", "证券代码,买卖标志,成交数量,成交价格\n510300,买入,5000,4.0\n"
    )
    rows = fills_module.parse_fills(path, day, universe)
    market = make_market({}, days=[day])
    (fill,) = fills_module.consolidate(rows, day, [], market, universe, make_costs())
    assert fill.commission == 5.0 and fill.source == "broker_fee_estimated"


def test_unrecognised_columns_are_reported_not_guessed(tmp_path):
    path = _write_csv(tmp_path / "f.csv", "a,b,c,d\n1,2,3,4\n")
    with pytest.raises(fills_module.FillImportError, match="找不到表示"):
        fills_module.parse_fills(path, pd.Timestamp("2026-03-09"), make_universe(*SYMBOLS))


def test_fill_outside_universe_is_refused(tmp_path):
    path = _write_csv(tmp_path / "f.csv", "证券代码,操作,成交数量,成交均价\n600519,买入,100,1500\n")
    with pytest.raises(fills_module.FillImportError, match="标的池以外"):
        fills_module.parse_fills(path, pd.Timestamp("2026-03-09"), make_universe(*SYMBOLS))


@pytest.mark.parametrize(("text", "side"), [("买入", "buy"), ("证券卖出", "sell"), ("B", "buy"),
                                            ("SELL", "sell"), ("卖", "sell")])  # fmt: skip
def test_side_words(text, side):
    assert fills_module._side(text) == side


def test_ambiguous_side_is_refused():
    for text in ("申购", "", "买卖"):
        with pytest.raises(fills_module.FillImportError):
            fills_module._side(text)


def _dry_run(fills, account, t0=()):
    from quant.backtest.simulator import Simulator

    market, days = _market()
    universe = make_universe(*SYMBOLS, t0=t0)
    simulator = Simulator(market, universe, make_costs(), EtfRotation(list(SYMBOLS), **PARAMS))
    return fills_module.dry_run(simulator, account, fills, days[45])


def test_fills_that_the_book_cannot_support_are_caught():
    day = "2026-03-09"
    sell = Fill(day, SYMBOLS[0], "sell", 100, 4.0, 400.0, 5.0, 0.0, 0.0)
    buy = Fill(day, SYMBOLS[1], "buy", 1000, 2.0, 2000.0, 5.0, 0.0, 0.0)
    assert "可卖数量不足" in _dry_run([sell], Account.open(1000.0))
    assert "现金不足" in _dry_run([buy], Account.open(1000.0))
    # 试记不改动原来的账户
    account = Account.open(5000.0)
    assert _dry_run([buy], account) == ""
    assert account.cash == 5000.0 and not account.positions and account.last_day is None


def test_dry_run_follows_the_real_booking_order_for_t0_instruments():
    """当天可卖的品种先买后卖是记得进去的；T+1 的品种不行。"""
    day = "2026-03-09"
    buy = Fill(day, SYMBOLS[2], "buy", 1000, 2.0, 2000.0, 5.0, 0.0, 0.0)
    sell = Fill(day, SYMBOLS[2], "sell", 1000, 2.01, 2010.0, 5.0, 0.0, 0.0)
    assert _dry_run([sell, buy], Account.open(5000.0), t0=(SYMBOLS[2],)) == ""
    assert "可卖数量不足" in _dry_run([sell, buy], Account.open(5000.0))


def test_compare_positions():
    account = Account.open(1000.0)
    account.apply_fill(Fill("d", SYMBOLS[0], "buy", 100, 4.0, 400.0, 5.0, 0.0, 0.0), t0=False)
    rows = fills_module.compare_positions(account, 595.5, {SYMBOLS[0]: 100, SYMBOLS[1]: 200}, 1.0)
    assert [(r["item"], r["diff"], r["ok"]) for r in rows] == [
        ("现金", 0.5, True), (SYMBOLS[1], 200, False), (SYMBOLS[0], 0, True)]  # fmt: skip


def test_execution_quality_by_hand():
    orders = [{"symbol": "A", "side": "buy", "quantity": 1000, "reference_price": 2.0}]
    fills = [{"symbol": "A", "side": "buy", "quantity": 600, "price": 2.02, "amount": 1212.0,
              "open_price": 2.0, "commission": 5.0, "stamp_duty": 0.0, "transfer_fee": 0.0}]  # fmt: skip
    row = fills_module.execution_quality(fills, orders, make_costs(slippage_rate=0.0005)).iloc[0]
    assert row["fill_ratio"] == 0.6
    assert row["slippage_vs_open"] == pytest.approx(0.01)
    assert row["fee_rate"] == pytest.approx(5 / 1212)


# ---- 调仓清单


def _limits(**changes):
    base = {"trading_enabled": True, "max_order_amount": 60000.0, "max_orders": 6,
            "max_drawdown_pause": 0.25, "cash_tolerance": 1.0}  # fmt: skip
    return ticket_module.RiskLimits(**{**base, **changes})


def _ticket(limits, orders=None, nav=None, account=None):
    market, days = _market()
    universe = make_universe(*SYMBOLS)
    account = account or Account.open(20000.0)
    close = market.last_close(SYMBOLS[0], days[50])
    orders = orders or [Order(SYMBOLS[0], "buy", 5000, f"{days[50]:%Y-%m-%d}", False, close)]
    nav = nav if nav is not None else pd.Series([1.0, 1.02])
    return ticket_module.build_ticket("t", account, orders, market, universe, limits,
                                      days[50], days[51], nav, {SYMBOLS[0]: "沪深300ETF"}), close  # fmt: skip


def test_ticket_gives_a_limit_price_inside_the_band(quant_home):
    ticket, close = _ticket(_limits())
    assert ticket.actionable
    (line,) = ticket.lines
    assert line.limit_price == pytest.approx(round(close * 1.02, 3), abs=0.0011)
    assert line.amount == round(5000 * line.limit_price, 2)
    assert line.name == "沪深300ETF"


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        (_limits(trading_enabled=False), "出清单的开关"),
        (_limits(max_order_amount=1000.0), "单笔上限"),
        (_limits(max_orders=0), "笔数"),
    ],
)
def test_ticket_is_blocked_by_limits(quant_home, limits, expected):
    ticket, _ = _ticket(limits)
    assert not ticket.actionable
    assert any(expected in reason for reason in ticket.blocked)


def test_ticket_is_blocked_after_a_deep_drawdown(quant_home):
    ticket, _ = _ticket(_limits(), nav=pd.Series([1.0, 1.4, 1.0]))  # 从 1.4 回撤 28.6%
    assert any("停止条件" in reason for reason in ticket.blocked)
    ok, _ = _ticket(_limits(), nav=pd.Series([1.0, 1.4, 1.1]))  # 回撤 21.4%
    assert ok.actionable


def test_ticket_refuses_to_sell_more_than_held(quant_home):
    market, days = _market()
    order = Order(SYMBOLS[0], "sell", 500, f"{days[50]:%Y-%m-%d}", False, 2.0)
    ticket, _ = _ticket(_limits(), orders=[order])
    assert any("账面只有 0" in reason for reason in ticket.blocked)


def test_ticket_csv_can_be_read_back(quant_home, tmp_path):
    ticket, _ = _ticket(_limits())
    path = ticket_module.write_ticket(ticket, tmp_path / "tickets")
    frame = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
    assert frame.loc[0, "证券代码"] == "510300" and frame.loc[0, "方向"] == "买入"
    assert frame.loc[0, "数量"] == "5000"


def test_real_risk_config_loads():
    from pathlib import Path

    limits = ticket_module.load_risk(Path(__file__).parents[1] / "config" / "risk.toml")
    assert limits.trading_enabled is True and limits.max_order_amount > 0
