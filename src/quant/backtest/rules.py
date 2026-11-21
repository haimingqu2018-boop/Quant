"""交易规则：每手数量、最小报价单位、涨跌停价、费用。全部是没有状态的纯函数，便于逐条测试。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from quant.config import CostModel

BUY, SELL = "buy", "sell"

_TICK = {"stock": 0.01, "fund": 0.001, "cbond": 0.001}
_LOT = {"stock": 100, "fund": 100, "cbond": 10}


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


def round_price(price: float, tick: float) -> float:
    """四舍五入到最小报价单位。用十进制运算，避免 2.6235 这类数在二进制下进位出错。"""
    quantum = Decimal(str(tick))
    return float(Decimal(str(round(price, 8))).quantize(quantum, rounding=ROUND_HALF_UP))


def limit_prices(reference: float, pct: float, kind: str) -> tuple[float, float]:
    """由前收盘价（除权除息日为除权参考价）得到跌停价和涨停价。"""
    tick = tick_size(kind)
    return round_price(reference * (1 - pct), tick), round_price(reference * (1 + pct), tick)


def reference_price(prev_close: float, cash_per_share: float, split_ratio: float) -> float:
    """除权除息日的参考价 =（前收盘价 − 每份现金分红）÷ 拆分比例。"""
    return (prev_close - cash_per_share) / split_ratio


@dataclass(frozen=True)
class Fees:
    commission: float
    stamp_duty: float
    transfer_fee: float

    @property
    def total(self) -> float:
        return self.commission + self.stamp_duty + self.transfer_fee


def fees(kind: str, side: str, amount: float, costs: CostModel) -> Fees:
    """一笔成交的费用，逐项四舍五入到分。amount 为成交金额。"""
    if amount <= 0:
        return Fees(0.0, 0.0, 0.0)
    schedule = costs.fees[kind]
    commission = max(amount * schedule.commission_rate, schedule.commission_min)
    stamp = amount * schedule.stamp_duty_rate if side == SELL else 0.0
    transfer = amount * schedule.transfer_fee_rate
    return Fees(round(commission, 2), round(stamp, 2), round(transfer, 2))


def fill_price(
    side: str, open_price: float, slippage_rate: float, low: float, high: float
) -> float:
    """按开盘价加滑点成交：买入上浮、卖出下浮，但不超出当日的涨跌停价。"""
    if side == BUY:
        return min(open_price * (1 + slippage_rate), high)
    return max(open_price * (1 - slippage_rate), low)


def affordable_quantity(
    cash: float, price: float, wanted: int, lot: int, kind: str, costs: CostModel
) -> int:
    """现金够买多少：不超过 wanted，按整手递减，直到成交金额加费用不超过现金。"""
    quantity = min(wanted, floor_to_lot(cash / price, lot))
    while quantity > 0:
        amount = quantity * price
        if amount + fees(kind, BUY, amount, costs).total <= cash + 1e-9:
            return quantity
        quantity -= lot
    return 0
