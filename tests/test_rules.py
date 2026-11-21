"""交易规则的逐条测试。期望值都是手算的，注释里写了算式。"""

import pytest
from conftest import make_costs

from quant.backtest import rules
from quant.backtest.account import Account, Fill


def test_floor_to_lot():
    assert rules.floor_to_lot(9899.99, 100) == 9800
    assert rules.floor_to_lot(9900, 100) == 9900
    assert rules.floor_to_lot(99, 100) == 0
    assert rules.floor_to_lot(-5, 100) == 0
    assert rules.floor_to_lot(25, 10) == 20


def test_lot_sizes():
    assert rules.lot_size("fund") == 100
    assert rules.lot_size("cbond") == 10
    assert rules.lot_size("stock", "600519") == 100
    assert rules.lot_size("stock", "688981") == 200


@pytest.mark.parametrize(
    ("price", "tick", "expected"),
    [
        (2.6235, 0.001, 2.624),  # 恰好一半：进位
        (2.6234999, 0.001, 2.623),
        (11.033, 0.01, 11.03),
        (11.035, 0.01, 11.04),
        (1.0005, 0.001, 1.001),  # 二进制下 1.0005 略小于真值，直接用 round 会得到 1.0
    ],
)
def test_round_price_half_up(price, tick, expected):
    assert rules.round_price(price, tick) == expected


def test_limit_prices_for_fund():
    # 前收 4.859，10%：4.3731 → 4.373，5.3449 → 5.345
    assert rules.limit_prices(4.859, 0.10, "fund") == (4.373, 5.345)
    # 20% 的品种：前收 2.230 → 1.784、2.676
    assert rules.limit_prices(2.230, 0.20, "fund") == (1.784, 2.676)


def test_limit_prices_for_stock():
    # 前收 10.03，10%：9.027 → 9.03，11.033 → 11.03
    assert rules.limit_prices(10.03, 0.10, "stock") == (9.03, 11.03)


def test_reference_price_on_ex_date():
    assert rules.reference_price(4.859, 0.123, 1.0) == pytest.approx(4.736)
    assert rules.reference_price(5.192, 0.0, 5.0) == pytest.approx(1.0384)


def test_fund_commission_minimum_applies_below_20000():
    costs = make_costs()
    assert rules.fees("fund", "buy", 5000, costs).total == 5.0  # 5000 × 0.025% = 1.25 → 最低 5
    assert rules.fees("fund", "buy", 20000, costs).total == 5.0  # 恰好 5
    assert rules.fees("fund", "buy", 40000, costs).total == 10.0
    assert rules.fees("fund", "sell", 40000, costs).total == 10.0  # 基金卖出没有印花税


def test_stock_sell_pays_stamp_duty_and_transfer_fee():
    cost = rules.fees("stock", "sell", 10000, make_costs())
    assert (cost.commission, cost.stamp_duty, cost.transfer_fee) == (5.0, 5.0, 0.1)
    buy = rules.fees("stock", "buy", 10000, make_costs())
    assert (buy.commission, buy.stamp_duty, buy.transfer_fee) == (5.0, 0.0, 0.1)


def test_fees_can_be_reconfigured():
    costs = make_costs(**{"fund.commission_min": 0.0})
    assert rules.fees("fund", "buy", 5000, costs).total == 1.25
    with pytest.raises(ValueError):
        make_costs(**{"fund.no_such_field": 1})


def test_fill_price_is_capped_by_limits():
    assert rules.fill_price("buy", 2.0, 0.001, 1.8, 2.2) == pytest.approx(2.002)
    assert rules.fill_price("sell", 2.0, 0.001, 1.8, 2.2) == pytest.approx(1.998)
    assert rules.fill_price("buy", 2.199, 0.001, 1.8, 2.2) == 2.2
    assert rules.fill_price("sell", 1.801, 0.001, 1.8, 2.2) == 1.8


def test_affordable_quantity_accounts_for_fees():
    costs = make_costs()
    # 20000 元、单价 2.0：10000 份要 20000 + 5 元，不够；9900 份要 19805，够
    assert rules.affordable_quantity(20000, 2.0, 10000, 100, "fund", costs) == 9900
    assert rules.affordable_quantity(20000, 2.0, 5000, 100, "fund", costs) == 5000
    assert rules.affordable_quantity(204, 2.0, 100, 100, "fund", costs) == 0  # 200 + 5 > 204
    assert rules.affordable_quantity(205, 2.0, 100, 100, "fund", costs) == 100


# ---- 账户


def _fill(side, quantity, price=2.0, fee=5.0):
    return Fill("2026-01-05", "A", side, quantity, price, quantity * price, fee, 0.0, 0.0)


def test_t_plus_1_blocks_same_day_sale():
    account = Account.open(20000)
    account.apply_fill(_fill("buy", 1000), t0=False)
    with pytest.raises(ValueError, match="可卖数量不足"):
        account.apply_fill(_fill("sell", 1000), t0=False)
    account.release_t1()
    account.apply_fill(_fill("sell", 1000), t0=False)
    assert account.positions == {}
    assert account.cash == pytest.approx(20000 - 2005 + 1995)


def test_t_plus_0_allows_same_day_sale():
    account = Account.open(20000)
    account.apply_fill(_fill("buy", 1000), t0=True)
    account.apply_fill(_fill("sell", 1000), t0=True)
    assert account.positions == {}


def test_buy_beyond_cash_is_refused():
    account = Account.open(2000)
    with pytest.raises(ValueError, match="现金不足"):
        account.apply_fill(_fill("buy", 1000), t0=False)  # 需要 2005


def test_split_floors_fractional_shares():
    account = Account.open(20000)
    account.apply_fill(_fill("buy", 9900), t0=False)
    account.release_t1()
    assert account.apply_split("A", 0.36555) == 3618  # 9900 × 0.36555 = 3618.945
    assert account.sellable("A") == 3618


def test_deposit_keeps_nav_unchanged():
    account = Account.open(20000)
    nav = 1.25  # 假设总资产已涨到 25000
    account.deposit(10000, nav)
    assert account.units == pytest.approx(20000 + 8000)
    assert (25000 + 10000) / account.units == pytest.approx(nav)
    assert account.contributed == 30000
    with pytest.raises(ValueError, match="现金不足以转出"):
        account.deposit(-40000, nav)


def test_account_round_trips_through_dict():
    account = Account.open(20000)
    account.apply_fill(_fill("buy", 1000), t0=False)
    account.last_day = "2026-01-05"
    assert Account.from_dict(account.to_dict()).to_dict() == account.to_dict()
