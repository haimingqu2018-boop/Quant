"""实盘记账：成交导入、导入前检查、日志核对、外部输入。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from qhelpers import DAYS, Scripted, make_actions, make_bars, make_costs, make_market, make_universe

from quant.backtest.account import Account, Fill
from quant.backtest.simulator import Simulator
from quant.execution import fills as fills_module
from quant.paper import ledger

SYMBOLS = ("510300.SH", "159915.SZ", "518880.SH")
PARAMS = {"lookback": 20, "top_k": 1, "frequency": "weekly"}
DAY = pd.Timestamp("2026-01-06")


def test_t5_precheck_on_split_day_uses_post_split_holdings():
    market = make_market(
        {"A": make_bars({DAYS[0]: (10.0, 10.0), DAYS[1]: (5.0, 5.0)})},
        {"A": make_actions("A", [(DAYS[1], 0.0, 2.0)])},
    )
    universe = make_universe("A")
    sim = Simulator(market, universe, make_costs(), Scripted({}))
    account = Account.open(100000)
    buy = Fill(f"{DAYS[0]:%Y-%m-%d}", "A", "buy", 1000, 10.0, 10000.0, 5.0, 0.0, 0.0)
    sim.step(account, DAYS[0], broker_fills=[buy])
    # 除权日实际持有 2000 份，全部卖出
    sell = Fill(f"{DAYS[1]:%Y-%m-%d}", "A", "sell", 2000, 5.0, 10000.0, 5.0, 0.0, 0.0)
    problems = fills_module.check_against_account([sell], account, universe)
    sim.step(account, DAYS[1], broker_fills=[sell])  # 记账本身接受这笔成交
    assert account.shares("A") == 0
    assert problems == [], problems  # fills-import 却在这一步拒绝导入


def _market(n=80, seed=11):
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
    return make_market(bars, {}, days), days


def _account(name="acct", start_index=30):
    market, days = _market()
    ledger.create_account(
        ledger.AccountConfig(
            name=name, mode=ledger.PAPER, initial_cash=100000.0,
            start=f"{days[start_index]:%Y-%m-%d}", strategy=dict(PARAMS),
        )
    )  # fmt: skip
    return market, days


def test_t6_adding_a_symbol_to_the_universe_does_not_invalidate_history(quant_home):
    market, days = _account()
    universe, costs = make_universe(*SYMBOLS), make_costs()
    ledger.advance("acct", days[60], market, universe, costs)
    assert ledger.verify("acct", market, universe, costs) == []
    # 标的池里加一只还没有任何行情的 ETF：过去每一天的交易、持仓、净值都不受影响
    wider = make_universe(*SYMBOLS, "510500.SH")
    found = ledger.verify("acct", market, wider, costs)
    assert found == [], [str(m) for m in found[:3]]


def test_t16_inputs_before_start_are_rejected_not_silently_ignored(quant_home):
    market, days = _account()
    with pytest.raises(ledger.LedgerError):
        ledger.write_inputs("acct", f"{days[10]:%Y-%m-%d}", ledger.DayInputs(deposit=5000.0))


def test_t22_editing_fee_assumption_does_not_brick_existing_paper_account(quant_home):
    market, days = _account()
    universe = make_universe(*SYMBOLS)
    ledger.advance("acct", days[60], market, universe, make_costs())
    # config/costs.toml 的注释请用户「拿到实际费率后改这里」。改完之后，已有模拟盘账户的历史
    # 是按旧费率记的；run_account 在 verify 有差异时不再出调仓清单，而日志又不允许改写
    cheaper = make_costs(**{"fund.commission_rate": 0.0001})
    found = ledger.verify("acct", market, universe, cheaper)
    assert found == [], [str(m) for m in found[:2]]


def test_t24_paper_and_live_carry_the_same_remainder_after_a_gap_up():
    """同一笔买单、同样少买了 400 份：模拟撮合把剩余的丢掉，实盘记账把剩余的顺延。"""
    rows = {d: (10.0, 10.0) for d in DAYS}
    rows[DAYS[1]] = (10.5, 10.5)
    market = make_market({"A": make_bars(rows)})
    universe = make_universe("A")
    paper, live = Account.open(100000), Account.open(100000)
    for account in (paper, live):
        Simulator(market, universe, make_costs(), Scripted({DAYS[0]: {"A": 1.0}})).step(
            account, DAYS[0]
        )
    assert [o.quantity for o in paper.pending] == [9900]
    sim = Simulator(market, universe, make_costs(), Scripted({}))
    record = sim.step(paper, DAYS[1])
    bought = record.fills[0]
    assert bought.quantity == 9500
    real = Fill(**{**bought.__dict__, "source": "broker"})
    sim.step(live, DAYS[1], broker_fills=[real])
    assert paper.positions == live.positions and paper.cash == live.cash
    assert paper.pending == live.pending, (paper.pending, live.pending)


# ---- 成交文件

UNIVERSE = make_universe("510300.SH")


def _parse_or_reject(path):
    """认得出来就返回明细；认不出来应当报 FillImportError。别的异常或静默丢行都不对。"""
    try:
        return fills_module.parse_fills(path, DAY, UNIVERSE)
    except fills_module.FillImportError:
        return None


def test_t7_empty_amount_cell_falls_back_to_quantity_times_price(tmp_path):
    path = tmp_path / "fills.csv"
    path.write_text(
        "成交日期,证券代码,操作,成交数量,成交均价,成交金额,手续费\n"
        "20260106,510300,证券买入,1000,4.000,,5.00\n",
        encoding="utf-8",
    )
    rows = _parse_or_reject(path)
    assert rows is None or rows[0]["amount"] == 4000.0, rows  # 现在：amount = 0.0，等于白拿 1000 份


def test_t8_unrecognised_date_column_must_not_merge_other_days(tmp_path):
    path = tmp_path / "fills.csv"
    path.write_text(
        "发生日期,证券代码,操作,成交数量,成交均价,成交金额\n"
        "20260105,510300,证券买入,1000,4.000,4000.00\n"
        "20260106,510300,证券买入,500,4.100,2050.00\n",
        encoding="utf-8",
    )
    rows = _parse_or_reject(path)
    assert rows is None or [r["quantity"] for r in rows] == [500], rows


def test_t9_text_file_with_xls_suffix(tmp_path):
    path = tmp_path / "fills.xls"  # 通达信、同花顺客户端「导出 Excel」得到的常常是制表符分隔的 GBK 文本
    text = (
        "成交日期\t证券代码\t操作\t成交数量\t成交均价\t成交金额\n"
        "20260106\t510300\t证券买入\t1000\t4.000\t4000.00\n"
    )
    path.write_bytes(text.encode("gbk"))
    rows = _parse_or_reject(path)
    assert rows is None or len(rows) == 1


@pytest.mark.parametrize("code", ['"=""510300"""', "SH510300", "sh.510300"])
def test_t10_code_written_in_other_common_forms_is_not_silently_dropped(tmp_path, code):
    path = tmp_path / "fills.csv"
    path.write_text(
        "成交日期,证券代码,操作,成交数量,成交均价,成交金额\n"
        f"20260106,{code},证券买入,1000,4.000,4000.00\n",
        encoding="utf-8",
    )
    rows = _parse_or_reject(path)
    assert rows is None or len(rows) == 1, rows  # 现在：返回空列表，被当成「合计行」跳过
