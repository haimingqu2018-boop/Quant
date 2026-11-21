"""交易规则：每手数量、最小报价单位、涨跌停价、限价、费用。全部是没有状态的纯函数，便于逐条测试。

规则的文字说明见 docs/撮合规则.md，这里的实现以它为准。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

from quant.config import CostModel

BUY, SELL = "buy", "sell"

_TICK = {"stock": 0.01, "fund": 0.001, "cbond": 0.001}
_LOT = {"stock": 100, "fund": 100, "cbond": 10}
_CENT = Decimal("0.01")


def tick_size(kind: str) -> float:
    return _TICK[kind]


def lot_size(kind: str, symbol: str = "") -> int:
    """买入的最小单位。科创板股票 200 股起、之后以 1 股递增，这里按 200 股一手处理（偏保守）。"""
    if kind == "stock" and symbol.startswith("688"):
        return 200
    return _LOT[kind]


def floor_to_lot(quantity: float, lot: int) -> int:
    if quantity <= 0:
        return 0
    return int(math.floor(quantity / lot + 1e-9)) * lot


def _decimal(value: float) -> Decimal:
    # 先按 10 位小数转成字符串，去掉 9574.784999999999 这类二进制表示带来的尾差
    return Decimal(repr(round(value, 10)))


def round_money(value: float) -> float:
    """四舍五入到分。用十进制运算：浮点数的 round 在半分钱上进位方向不定。"""
    return float(_decimal(value).quantize(_CENT, rounding=ROUND_HALF_UP))


def round_price(price: float, tick: float, mode: str = "nearest") -> float:
    """取整到最小报价单位。mode：nearest 四舍五入，up 向上，down 向下。"""
    rounding = {"nearest": ROUND_HALF_UP, "up": ROUND_CEILING, "down": ROUND_FLOOR}[mode]
    return float(_decimal(price).quantize(Decimal(str(tick)), rounding=rounding))


def limit_prices(reference: float, pct: float, kind: str) -> tuple[float, float]:
    """由参考价得到跌停价和涨停价。

    与参考价之差不足一个报价单位时，取参考价 ± 一个报价单位（交易所规则）。
    """
    tick = tick_size(kind)
    base = round_price(reference, tick)
    low = min(round_price(reference * (1 - pct), tick), round_price(base - tick, tick))
    high = max(round_price(reference * (1 + pct), tick), round_price(base + tick, tick))
    return max(low, tick), high


def band_prices(reference: float, band: float, kind: str) -> tuple[float, float]:
    """参考价 ± band，取整到最小报价单位。"""
    tick = tick_size(kind)
    low = round_price(reference * (1 - band), tick)
    return max(low, tick), round_price(reference * (1 + band), tick)


def order_limits(
    reference: float, limit_pct: float, kind: str, buy_band: float, sell_band: float | None
) -> tuple[float, float, float, float]:
    """一笔委托当天能成交的价格范围。返回（跌停价，涨停价，卖出价下限，买入价上限）。

    买入价上限 = 参考价 ×（1 + buy_band），不高于涨停价：开盘价高出这个数就不追。
    卖出价下限：sell_band 为 None 时就是跌停价，也就是按开盘价卖、不设价格下限；否则是参考价 ×（1 − sell_band）。
    撮合和调仓清单都从这里取数，两边不会不一致。
    """
    limit_low, limit_high = limit_prices(reference, limit_pct, kind)
    buy_cap = min(limit_high, band_prices(reference, buy_band, kind)[1])
    sell_floor = limit_low
    if sell_band is not None:
        sell_floor = max(limit_low, band_prices(reference, sell_band, kind)[0])
    return limit_low, limit_high, sell_floor, buy_cap


def reference_price(prev_close: float, cash_per_share: float, split_ratio: float) -> float:
    """除权除息生效日的参考价 =（前收盘价 − 每份现金分红）÷ 折算比例。"""
    return (prev_close - cash_per_share) / split_ratio


def chained_reference(prev_close: float, events) -> float:
    """同一天有多个事件生效时的参考价：按除权日先后逐个递推。

    events 里每一项有 cash_per_share、split_ratio 两个属性，已按除权日升序。
    不能把现金相加、比例相乘再算一次：先折算后分红时，分红是按折算后的份额发的。
    """
    reference = prev_close
    for event in events:
        reference = reference_price(reference, event.cash_per_share, event.split_ratio)
    return reference


def scale_order_quantity(quantity: int, ratio: float, lot: int) -> int:
    """份额折算后挂单的数量：同比例折算，再向下取整到整手。"""
    scaled = int(math.floor(quantity * ratio + 1e-9))
    return int(math.floor(scaled / lot + 1e-9)) * lot


def scale_shares(shares: int, ratio: float) -> int:
    """份额折算后的持仓：不足 1 份的零头舍去。"""
    return int(math.floor(shares * ratio + 1e-9))


@dataclass(frozen=True)
class Fees:
    commission: float
    stamp_duty: float
    transfer_fee: float

    @property
    def total(self) -> float:
        return round(self.commission + self.stamp_duty + self.transfer_fee, 2)


def fees(kind: str, side: str, amount: float, costs: CostModel) -> Fees:
    """一笔成交的费用，逐项四舍五入到分。amount 为成交金额。"""
    if amount <= 0:
        return Fees(0.0, 0.0, 0.0)
    schedule = costs.fees[kind]
    commission = max(amount * schedule.commission_rate, schedule.commission_min)
    stamp = amount * schedule.stamp_duty_rate if side == SELL else 0.0
    transfer = amount * schedule.transfer_fee_rate
    return Fees(round_money(commission), round_money(stamp), round_money(transfer))


def fill_price(
    side: str, open_price: float, slippage_rate: float, low: float, high: float, tick: float
) -> float:
    """按开盘价加滑点成交，向不利方向取到最小报价单位，但不超出 [low, high]。

    low、high 是当天能成交的价格范围（涨跌停价与限价里较紧的那个）。
    """
    if side == BUY:
        return min(round_price(open_price * (1 + slippage_rate), tick, "up"), high)
    return max(round_price(open_price * (1 - slippage_rate), tick, "down"), low)


def affordable_quantity(
    cash: float, price: float, wanted: int, lot: int, kind: str, costs: CostModel
) -> int:
    """现金够买多少：不超过 wanted，按整手递减，直到成交金额加费用不超过现金。"""
    quantity = min(floor_to_lot(wanted, lot), floor_to_lot(cash / price, lot))
    while quantity > 0:
        amount = round_money(quantity * price)
        if amount + fees(kind, BUY, amount, costs).total <= cash + 1e-9:
            return quantity
        quantity -= lot
    return 0
