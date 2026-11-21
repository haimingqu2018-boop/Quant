"""账户：现金、持仓、挂起的委托。可以完整地转成字典存盘，再从字典还原。"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field


@dataclass
class Position:
    shares: int
    sellable: int  # 今天可卖的数量（T+1 的品种当天买入的部分不可卖）
    cost: float  # 持仓总成本（含买入费用），只用于展示盈亏，不参与撮合


@dataclass
class Order:
    symbol: str
    side: str
    quantity: int
    created: str  # 生成这笔委托的信号日
    close_position: bool = False  # 卖出全部持仓（含不足一手的零头）
    reference_price: float = 0.0  # 信号日收盘价，用来算滑点和做下单前检查


@dataclass
class Fill:
    date: str
    symbol: str
    side: str
    quantity: int
    price: float
    amount: float
    commission: float
    stamp_duty: float
    transfer_fee: float
    reference_price: float = 0.0  # 信号日收盘价
    open_price: float = 0.0  # 成交日开盘价
    source: str = "sim"  # sim 为模拟撮合，broker 为导入的真实成交

    @property
    def fees(self) -> float:
        return self.commission + self.stamp_duty + self.transfer_fee


@dataclass
class Account:
    cash: float
    units: float  # 份额数。净值 = 总资产 ÷ 份额，资金进出只改变份额，不改变净值
    positions: dict[str, Position] = field(default_factory=dict)
    pending: list[Order] = field(default_factory=list)
    last_day: str | None = None  # 最后处理完的交易日
    contributed: float = 0.0  # 累计投入的本金

    @classmethod
    def open(cls, cash: float) -> Account:
        if cash <= 0:
            raise ValueError("初始资金必须为正")
        return cls(cash=float(cash), units=float(cash), contributed=float(cash))

    def shares(self, symbol: str) -> int:
        position = self.positions.get(symbol)
        return position.shares if position else 0

    def sellable(self, symbol: str) -> int:
        position = self.positions.get(symbol)
        return position.sellable if position else 0

    def release_t1(self) -> None:
        """新的一天开始：昨天及以前买入的全部可卖。"""
        for position in self.positions.values():
            position.sellable = position.shares

    def apply_fill(self, fill: Fill, t0: bool) -> None:
        position = self.positions.get(fill.symbol)
        if fill.side == "buy":
            cost = fill.amount + fill.fees
            if cost > self.cash + 1e-6:
                raise ValueError(
                    f"现金不足：买入 {fill.symbol} 需要 {cost:.2f}，只有 {self.cash:.2f}"
                )
            self.cash = round(self.cash - cost, 2)  # 现金始终保持到分，存盘再读回才不会有浮点误差
            if position is None:
                position = self.positions[fill.symbol] = Position(0, 0, 0.0)
            position.shares += fill.quantity
            position.cost += cost
            if t0:
                position.sellable += fill.quantity
        else:
            if position is None or fill.quantity > position.sellable:
                have = position.sellable if position else 0
                raise ValueError(f"可卖数量不足：卖出 {fill.symbol} {fill.quantity}，可卖 {have}")
            position.cost *= 1 - fill.quantity / position.shares
            position.shares -= fill.quantity
            position.sellable -= fill.quantity
            self.cash = round(self.cash + fill.amount - fill.fees, 2)
            if position.shares == 0:
                del self.positions[fill.symbol]

    def apply_dividend(self, symbol: str, cash_per_share: float) -> float:
        position = self.positions.get(symbol)
        if position is None or cash_per_share <= 0:
            return 0.0
        amount = round(position.shares * cash_per_share, 2)
        self.cash = round(self.cash + amount, 2)
        return amount

    def apply_split(self, symbol: str, ratio: float) -> int:
        """份额拆分或合并。折算后不足 1 份的零头舍去（基金份额折算的通行做法），返回舍去前后的份额差。"""
        position = self.positions.get(symbol)
        if position is not None and ratio != 1.0:
            was_fully_sellable = position.sellable == position.shares
            new_shares = int(math.floor(position.shares * ratio + 1e-9))
            position.sellable = (
                new_shares
                if was_fully_sellable
                else int(math.floor(position.sellable * ratio + 1e-9))
            )
            position.shares = new_shares
            if new_shares == 0:
                del self.positions[symbol]
        for order in self.pending:
            if order.symbol == symbol and ratio != 1.0:
                order.quantity = int(math.floor(order.quantity * ratio + 1e-9))
                order.reference_price = order.reference_price / ratio
        return self.shares(symbol)

    def deposit(self, amount: float, nav: float) -> None:
        """资金转入（正数）或转出（负数），按当日净值折成份额。"""
        if self.cash + amount < -1e-6:
            raise ValueError(f"现金不足以转出：现金 {self.cash:.2f}，转出 {-amount:.2f}")
        self.cash = round(self.cash + amount, 2)
        self.units += amount / nav
        self.contributed += amount

    # ---- 存盘

    def to_dict(self) -> dict:
        return {
            "cash": self.cash,
            "units": self.units,
            "contributed": self.contributed,
            "last_day": self.last_day,
            "positions": {s: asdict(p) for s, p in sorted(self.positions.items())},
            "pending": [asdict(o) for o in self.pending],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Account:
        return cls(
            cash=float(data["cash"]),
            units=float(data["units"]),
            contributed=float(data.get("contributed", 0.0)),
            last_day=data.get("last_day"),
            positions={s: Position(**p) for s, p in data["positions"].items()},
            pending=[Order(**o) for o in data["pending"]],
        )
