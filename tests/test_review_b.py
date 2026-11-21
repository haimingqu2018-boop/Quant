"""评审 B 的复现用例里，因为返工改了接口或规则而不能原样运行的那几条，按新的接口重写在这里。

原始用例保留在 review/tests_b/（24 条里有 18 条不用改就通过）。这里每条测试的名字沿用原来的编号。
"""

import numpy as np
import pandas as pd
import pytest
from conftest import DAYS, Scripted, make_actions, make_bars, make_costs, make_market, make_universe

from quant.backtest.account import Account, Fill
from quant.backtest.simulator import Simulator
from quant.execution import fills as fills_module
from quant.paper import daily, ledger

SYMBOLS = ("510300.SH", "159915.SZ", "518880.SH")
PARAMS = {"lookback": 20, "top_k": 1, "frequency": "weekly"}


def _sim(market, universe, plan, costs=None):
    return Simulator(market, universe, costs or make_costs(), Scripted(plan))


# ---- T1：除权日没有行情


def test_t1_split_on_a_day_without_a_bar_is_applied_on_the_next_bar():
    rows = {d: (10.0, 10.0) for d in DAYS[:5]} | {d: (5.0, 5.0) for d in DAYS[6:]}
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(DAYS[5], 0.0, 2.0)])})
    sim = _sim(market, make_universe("A"), {DAYS[0]: {"A": 1.0}, DAYS[7]: {}})
    account = Account.open(100000)
    records = [sim.step(account, day) for day in DAYS]
    # 原始用例只断言了除权日当天的净值。这里把复牌日也查上：份额在复牌日折算，净值全程不跳
    assert records[5].positions == {"A": 9900} and records[5].events == []
    assert records[6].positions == {"A": 19800}
    assert records[6].events == [{"type": "split", "symbol": "A", "ex_date": f"{DAYS[5]:%Y-%m-%d}",
                                  "ratio": 2.0, "before": 9900, "after": 19800}]  # fmt: skip
    navs = [r.nav for r in records[1:8]]
    assert max(navs) - min(navs) < 1e-9
    # 之后清仓：卖出的是折算后的全部份额
    assert records[8].fills[0].quantity == 19800 and account.positions == {}


# ---- T5：导入前的检查要按当天的除权除息来


def test_t5_precheck_on_split_day_uses_post_split_holdings():
    market = make_market(
        {"A": make_bars({DAYS[0]: (10.0, 10.0), DAYS[1]: (5.0, 5.0)})},
        {"A": make_actions("A", [(DAYS[1], 0.0, 2.0)])},
    )
    sim = _sim(market, make_universe("A"), {})
    account = Account.open(100000)
    buy = Fill(f"{DAYS[0]:%Y-%m-%d}", "A", "buy", 1000, 10.0, 10000.0, 5.0, 0.0, 0.0)
    sim.step(account, DAYS[0], broker_fills=[buy])
    sell = Fill(f"{DAYS[1]:%Y-%m-%d}", "A", "sell", 2000, 5.0, 10000.0, 5.0, 0.0, 0.0)
    assert fills_module.dry_run(sim, account, [sell], DAYS[1]) == ""
    assert account.shares("A") == 1000  # 试记不改动账户
    too_many = Fill(f"{DAYS[1]:%Y-%m-%d}", "A", "sell", 2100, 5.0, 10500.0, 5.0, 0.0, 0.0)
    assert "可卖数量不足" in fills_module.dry_run(sim, account, [too_many], DAYS[1])


# ---- T6、T16、T22：账户自带标的池和费率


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
    config = ledger.AccountConfig(
        name=name, mode=ledger.PAPER, initial_cash=100000.0,
        start=f"{days[start_index]:%Y-%m-%d}", strategy=dict(PARAMS),
    )  # fmt: skip
    ledger.create_account(config, make_universe(*SYMBOLS), make_costs())
    return market, days


def test_t6_adding_a_symbol_to_the_global_universe_does_not_touch_existing_accounts(quant_home):
    market, days = _account()
    ledger.advance("acct", days[60], market)
    assert ledger.verify("acct", market) == []
    # 全局标的池多了一只 ETF：账户用的仍是建账时写定的那 3 只，历史照样核对得上
    wider = make_universe(*SYMBOLS, "510500.SH")
    assert ledger.load_config("acct").build_universe().symbols == list(SYMBOLS)
    assert ledger.verify("acct", market) == []
    # 数据更新和校验的范围则是两者的并集
    assert set(daily.data_universe(wider, ["acct"]).symbols) == {*SYMBOLS, "510500.SH"}


def test_t16_inputs_before_start_are_rejected_not_silently_ignored(quant_home):
    market, days = _account()
    with pytest.raises(ledger.LedgerError, match="早于账户的起始日"):
        ledger.write_inputs("acct", f"{days[10]:%Y-%m-%d}", ledger.DayInputs(deposit=5000.0))


def test_t22_account_keeps_the_fee_schedule_it_was_created_with(quant_home):
    market, days = _account()
    ledger.advance("acct", days[60], market)
    stored = ledger.load_config("acct").build_costs()
    assert stored == make_costs()
    # 账户的费率存在 account.json 里，核对时不读全局的 costs.toml，改全局文件不会让历史对不上
    assert ledger.verify("acct", market) == []
    simulator = ledger.make_simulator(ledger.load_config("acct"), market)
    assert simulator.costs == make_costs()


# ---- T11：把账户全部转空


def test_t11_full_withdrawal_is_refused_with_a_clear_message():
    market = make_market({"A": make_bars({d: (10.0, 10.0) for d in DAYS})})
    sim = _sim(market, make_universe("A"), {})
    account = Account.open(10000)
    with pytest.raises(ValueError, match="全部转出"):
        sim.step(account, DAYS[0], deposit=-10000.0)
    # 被拒绝的一步不留下半截状态，账户照常可以往下走
    assert account.to_dict() == Account.open(10000).to_dict()
    sim.step(account, DAYS[0], deposit=-9000.0)
    record = sim.step(account, DAYS[1])
    assert (record.cash, record.units, record.nav) == (1000.0, 1000.0, 1.0)


# ---- T24：没买够的买单，模拟撮合和实盘记账用同一条规则


def _paper_and_live(market, universe, costs):
    paper, live = Account.open(100000), Account.open(100000)
    for account in (paper, live):
        _sim(market, universe, {DAYS[0]: {"A": 1.0}}, costs).step(account, DAYS[0])
    assert [o.quantity for o in paper.pending] == [9900]
    sim = _sim(market, universe, {}, costs)
    record = sim.step(paper, DAYS[1])
    real = [Fill(**{**fill.__dict__, "source": "broker"}) for fill in record.fills]
    sim.step(live, DAYS[1], broker_fills=real)
    assert paper.positions == live.positions and paper.cash == live.cash
    return paper, live, record


def test_t24_small_remainder_after_a_gap_up_is_dropped_in_both():
    rows = {d: (10.0, 10.0) for d in DAYS} | {DAYS[1]: (10.15, 10.15)}
    paper, live, record = _paper_and_live(
        make_market({"A": make_bars(rows)}), make_universe("A"), make_costs()
    )
    # 100000 ÷ 10.15 = 9852 → 9800 份；99470 + 佣金 24.87 = 99494.87
    assert record.fills[0].quantity == 9800 and paper.cash == pytest.approx(505.13)
    assert paper.pending == live.pending == []


def test_t24_large_remainder_is_carried_in_both():
    market = make_market({"A": make_bars({d: (10.0, 10.0) for d in DAYS}, volume=100000)})
    paper, live, record = _paper_and_live(
        market, make_universe("A"), make_costs(max_participation=0.05)
    )
    # 当天最多成交 100000 × 5% = 5000 份，其余 4900 份两边都顺延
    assert record.fills[0].quantity == 5000
    assert [o.quantity for o in paper.pending] == [4900]
    assert paper.pending == live.pending


# ---- 以下各条原样通过，照抄过来放进常规测试里，防止以后改回去


def test_t3_pending_buy_after_merge_stays_whole_lots():
    rows = {d: (10.0, 10.0) for d in DAYS[:2]} | {d: (20.0, 20.0) for d in DAYS[2:]}
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(DAYS[2], 0.0, 0.5)])})
    sim = _sim(market, make_universe("A"), {DAYS[1]: {"A": 0.031}})
    account = Account.open(100000)
    records = [sim.step(account, day) for day in DAYS[:4]]
    assert [o.quantity for o in records[1].orders] == [300]
    # 合并后 300 → 150 → 取整到 100；买完之后不应当还挂着不足一手的零头
    assert records[2].fills[0].quantity == 100
    assert account.pending == []


def test_t12_adjustment_is_available_to_same_day_broker_buy():
    market = make_market({"A": make_bars({d: (11.0, 11.0) for d in DAYS})})
    sim = _sim(market, make_universe("A"), {})
    account = Account.open(1000)
    buy = Fill(f"{DAYS[0]:%Y-%m-%d}", "A", "buy", 100, 11.0, 1100.0, 5.0, 0.0, 0.0, source="broker")
    sim.step(account, DAYS[0], broker_fills=[buy], adjustment=500.0)
    assert account.cash == 395.0


def test_t12b_negative_adjustment_cannot_make_cash_negative():
    market = make_market({"A": make_bars({d: (11.0, 11.0) for d in DAYS})})
    sim = _sim(market, make_universe("A"), {})
    account = Account.open(1000)
    with pytest.raises(ValueError, match="修正后为负"):
        sim.step(account, DAYS[0], adjustment=-1500.0)


def test_t13_t0_round_trip_in_broker_fills():
    market = make_market({"A": make_bars({d: (10.0, 10.0) for d in DAYS})})
    sim = _sim(market, make_universe("A", t0=("A",)), {})
    account = Account.open(100000)
    day = f"{DAYS[0]:%Y-%m-%d}"
    fills = [
        Fill(day, "A", "buy", 1000, 10.0, 10000.0, 5.0, 0.0, 0.0, source="broker"),
        Fill(day, "A", "sell", 1000, 10.1, 10100.0, 5.0, 0.0, 0.0, source="broker"),
    ]
    sim.step(account, DAYS[0], broker_fills=fills)
    assert account.shares("A") == 0 and account.cash == 100090.0


# ---- 成交文件

DAY = pd.Timestamp("2026-01-06")
ONE = make_universe("510300.SH")


def _parse(path):
    return fills_module.parse_fills(path, DAY, ONE)


def test_t7_empty_amount_cell_falls_back_to_quantity_times_price(tmp_path):
    path = tmp_path / "fills.csv"
    path.write_text(
        "成交日期,证券代码,操作,成交数量,成交均价,成交金额,手续费\n"
        "20260106,510300,证券买入,1000,4.000,,5.00\n",
        encoding="utf-8",
    )
    (row,) = _parse(path)
    assert row["amount"] == 4000.0 and row["commission"] == 5.0


def test_t7b_amount_that_contradicts_quantity_times_price_is_refused(tmp_path):
    path = tmp_path / "fills.csv"
    path.write_text(
        "成交日期,证券代码,操作,成交数量,成交均价,成交金额\n"
        "20260106,510300,证券买入,1000,4.000,400.00\n",
        encoding="utf-8",
    )
    with pytest.raises(fills_module.FillImportError):
        _parse(path)


def test_t8_unrecognised_date_column_must_not_merge_other_days(tmp_path):
    path = tmp_path / "fills.csv"
    path.write_text(
        "发生日期,证券代码,操作,成交数量,成交均价,成交金额\n"
        "20260105,510300,证券买入,1000,4.000,4000.00\n"
        "20260106,510300,证券买入,500,4.100,2050.00\n",
        encoding="utf-8",
    )
    try:
        rows = _parse(path)
    except fills_module.FillImportError:
        return  # 认不出日期列时拒绝导入也是对的
    assert [r["quantity"] for r in rows] == [500]


def test_t9_text_file_with_xls_suffix(tmp_path):
    path = tmp_path / "fills.xls"  # 券商客户端「导出 Excel」得到的常常是制表符分隔的 GBK 文本
    text = (
        "成交日期\t证券代码\t操作\t成交数量\t成交均价\t成交金额\n"
        "20260106\t510300\t证券买入\t1000\t4.000\t4000.00\n"
    )
    path.write_bytes(text.encode("gbk"))
    assert len(_parse(path)) == 1


@pytest.mark.parametrize("code", ['"=""510300"""', "SH510300", "sh.510300"])
def test_t10_code_written_in_other_common_forms_is_recognised(tmp_path, code):
    path = tmp_path / "fills.csv"
    path.write_text(
        "成交日期,证券代码,操作,成交数量,成交均价,成交金额\n"
        f"20260106,{code},证券买入,1000,4.000,4000.00\n",
        encoding="utf-8",
    )
    (row,) = _parse(path)
    assert row["symbol"] == "510300.SH"


# ---- 清洗层投票、指标


def _raw(per_source, last):
    """前 29 天各来源的开高低收都取同一个数；最后一天用 last[来源] = (开, 高, 低, 收)。"""
    days = pd.bdate_range("2026-03-02", periods=30)
    rows = []
    for source, prices in per_source.items():
        for day, price in zip(days[:-1], prices, strict=True):
            rows.append((source, day, price, price, price, price, 1000.0))
        rows.append((source, days[-1], *last[source], 1000.0))
    frame = pd.DataFrame(rows, columns=["source", "date", "open", "high", "low", "close", "volume"])
    frame["amount"] = np.nan
    frame["symbol"] = "X"
    return frame


FINE = [round(1.2 + 0.001 * (i % 9 + 1), 3) for i in range(29)]
COARSE = [round(p, 2) for p in FINE]


def _three_sources(tdx_close: float):
    from quant.data import curate

    raw = _raw(
        {"tdx": FINE, "baostock": FINE, "sina": COARSE},
        {
            "tdx": (1.234, tdx_close, 1.234, tdx_close),
            "baostock": (1.234, 1.234, 1.234, 1.234),
            "sina": (1.23, 1.23, 1.23, 1.23),
        },
    )
    out = curate.curate_frames("X", raw, None)
    assert (out["status"].iloc[:-1] == curate.OK).all()
    return out.iloc[-1]


def test_t4_coarse_source_must_not_bridge_two_fine_sources_that_disagree():
    from quant.data import curate

    # 1.232 和 1.234 四舍五入都是 1.23：2 位小数的来源无法裁决谁对，待查
    assert _three_sources(1.232)["status"] == curate.DISAGREE


def test_t4c_coarse_source_can_side_with_the_fine_source_it_is_consistent_with():
    from quant.data import curate

    # 1.239 四舍五入是 1.24，与 2 位小数来源的 1.23 对不上；1.234 对得上。这时它确实能裁决
    row = _three_sources(1.239)
    assert (row["status"], row["close"], row["n_agree"]) == (curate.OK, 1.234, 2)


def test_t4b_coarse_source_still_adds_its_vote_when_the_fine_sources_agree():
    from quant.data import curate

    raw = _raw(
        {"tdx": FINE, "baostock": FINE, "sina": COARSE},
        {s: (p,) * 4 for s, p in (("tdx", 1.234), ("baostock", 1.234), ("sina", 1.23))},
    )
    row = curate.curate_frames("X", raw, None).iloc[-1]
    assert (row["status"], row["close"], row["n_agree"]) == (curate.OK, 1.234, 3)


def test_t15_coarse_value_that_is_neither_rounding_nor_truncation_is_not_agreement():
    from quant.data import curate

    raw = _raw(
        {"tdx": FINE, "sina": COARSE},
        {"tdx": (1.221, 1.221, 1.221, 1.221), "sina": (1.23, 1.23, 1.23, 1.23)},
    )
    # 1.221 四舍五入和截断都是 1.22，1.23 与它相差 9 个最小单位
    assert curate.curate_frames("X", raw, None)["status"].iloc[-1] == curate.DISAGREE


def test_t21_constant_return_sharpe_is_not_astronomical():
    from quant.backtest import metrics

    nav = pd.Series(1.001 ** np.arange(60), index=pd.bdate_range("2026-01-05", periods=60))
    assert abs(metrics.summarize(nav)["sharpe"]) < 1e6
