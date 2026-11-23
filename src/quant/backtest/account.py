"""账户：现金、应收分红、持仓、挂起的委托。可以完整地转成字典存盘，再从字典还原。

金额一律保持到分（十进制四舍五入），存盘再读回不会产生浮点误差。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from quant.backtest.rules import scale_order_quantity, scale_shares
from quant.risk import overlay as risk_overlay


def _cents(value: float) -> float:
    return float(Decimal(repr(round(value, 10))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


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
    reference_price: float = 0.0  # 信号日收盘价（除权后按比例调整），用来算限价和做下单前检查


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
        return _cents(self.commission + self.stamp_duty + self.transfer_fee)


@dataclass
class Receivable:
    symbol: str
    amount: float
    ex_date: str
    booked: str  # 记账的交易日（除息生效日）。到账日由它往后数交易日得到，不存进账户


@dataclass
class Account:
    cash: float
    units: float  # 份额数。净值 = 总资产 ÷ 份额，资金进出只改变份额，不改变净值
    positions: dict[str, Position] = field(default_factory=dict)
    pending: list[Order] = field(default_factory=list)
    receivables: list[Receivable] = field(default_factory=list)  # 已宣告、尚未到账的现金分红
    last_day: str | None = None  # 最后处理完的交易日
    contributed: float = 0.0  # 累计投入的本金
    risk_state: dict = field(
        default_factory=dict
    )  # 风险覆盖层的状态（回撤规则的最高净值等）；没启用时为空

    @classmethod
    def open(cls, cash: float) -> Account:
        if cash <= 0:
            raise ValueError("初始资金必须为正")
        return cls(cash=_cents(cash), units=float(cash), contributed=_cents(cash))

    def shares(self, symbol: str) -> int:
        position = self.positions.get(symbol)
        return position.shares if position else 0

    def sellable(self, symbol: str) -> int:
        position = self.positions.get(symbol)
        return position.sellable if position else 0

    @property
    def receivable_total(self) -> float:
        return _cents(sum(r.amount for r in self.receivables))

    def release_t1(self) -> None:
        """新的一天开始：昨天及以前买入的全部可卖。"""
        for position in self.positions.values():
            position.sellable = position.shares

    def apply_fill(self, fill: Fill, t0: bool) -> None:
        position = self.positions.get(fill.symbol)
        if fill.side == "buy":
            cost = _cents(fill.amount + fill.fees)
            if cost > self.cash + 1e-6:
                raise ValueError(
                    f"现金不足：买入 {fill.symbol} 需要 {cost:.2f}，只有 {self.cash:.2f}"
                )
            self.cash = _cents(self.cash - cost)
            if position is None:
                position = self.positions[fill.symbol] = Position(0, 0, 0.0)
            position.shares += fill.quantity
            position.cost = _cents(position.cost + cost)
            if t0:
                position.sellable += fill.quantity
        else:
            if position is None or fill.quantity > position.sellable:
                have = position.sellable if position else 0
                raise ValueError(f"可卖数量不足：卖出 {fill.symbol} {fill.quantity}，可卖 {have}")
            position.cost = _cents(position.cost * (1 - fill.quantity / position.shares))
            position.shares -= fill.quantity
            position.sellable -= fill.quantity
            self.cash = _cents(self.cash + fill.amount - fill.fees)
            if position.shares == 0:
                del self.positions[fill.symbol]

    def declare_dividend(
        self, symbol: str, cash_per_share: float, ex_date: str, booked: str
    ) -> float:
        """除息生效：按持有份额记一笔应收，之后转入现金。返回金额。"""
        position = self.positions.get(symbol)
        if position is None or cash_per_share <= 0:
            return 0.0
        amount = _cents(position.shares * cash_per_share)
        if amount > 0:
            self.receivables.append(Receivable(symbol, amount, ex_date, booked))
        return amount

    def collect_receivables(self, booked_upto: str | None) -> float:
        """把记账日不晚于 booked_upto 的应收分红转入现金，返回合计。None 表示还没有到期的。"""
        if booked_upto is None:
            return 0.0
        due_now = [r for r in self.receivables if r.booked <= booked_upto]
        self.receivables = [r for r in self.receivables if r.booked > booked_upto]
        total = _cents(sum(r.amount for r in due_now))
        self.cash = _cents(self.cash + total)
        return total

    def collect_early(self, shortfall: float) -> float:
        """实盘：真实的买入用到了账面上还没到账的分红，说明这笔钱在券商那边已经到了。

        按记账先后把应收整笔转入现金，直到补上缺口；应收合计不够补时一笔都不动，返回 0。
        """
        if shortfall <= 0 or shortfall > self.receivable_total + 1e-6:
            return 0.0
        taken = 0.0
        waiting = sorted(self.receivables, key=lambda r: (r.booked, r.symbol))
        while waiting and taken < shortfall - 1e-6:
            taken = _cents(taken + waiting.pop(0).amount)
        self.receivables = waiting
        self.cash = _cents(self.cash + taken)
        return taken

    def adjust_position(self, symbol: str, delta: int) -> int:
        """持仓修正：账面份额与券商实际不符、并且查明了原因时，把账面改成实际的数。返回修正后的份额。

        不动现金；多出或少掉的份额按当天收盘价计入收益。
        """
        position = self.positions.get(symbol)
        after = (position.shares if position else 0) + delta
        if after < 0:
            raise ValueError(f"持仓修正后为负：{symbol} 现有 {after - delta}，修正 {delta:+d}")
        if position is None:
            position = self.positions[symbol] = Position(0, 0, 0.0)
        position.shares = after
        position.sellable = max(0, min(after, position.sellable + delta))
        if after == 0:
            del self.positions[symbol]
        for order in self.pending:
            if order.symbol == symbol and order.close_position:
                order.quantity = after
        self.pending = [o for o in self.pending if not (o.close_position and o.quantity <= 0)]
        return after

    def apply_split(self, symbol: str, ratio: float, lot: int) -> int:
        """份额拆分或合并。

        持仓：折算后不足 1 份的零头舍去。挂单：数量同比例折算，再向下取整到整手，为 0 的作废；
        清仓单卖的是全部持仓，数量跟着折算后的持仓走。返回折算后的持仓份额。
        """
        if ratio == 1.0:
            return self.shares(symbol)
        position = self.positions.get(symbol)
        if position is not None:
            fully_sellable = position.sellable == position.shares
            new_shares = scale_shares(position.shares, ratio)
            position.sellable = (
                new_shares if fully_sellable else scale_shares(position.sellable, ratio)
            )
            position.shares = new_shares
            if new_shares == 0:
                del self.positions[symbol]
        kept = []
        for order in self.pending:
            if order.symbol != symbol:
                kept.append(order)
                continue
            order.reference_price = order.reference_price / ratio
            if order.close_position:
                order.quantity = self.shares(symbol)
            else:
                order.quantity = scale_order_quantity(order.quantity, ratio, lot)
            if order.quantity > 0:
                kept.append(order)
        self.pending = kept
        return self.shares(symbol)

    def deposit(self, amount: float, nav: float) -> None:
        """资金转入（正数）或转出（负数），按给定净值折成份额。不允许转空。"""
        amount = _cents(amount)
        if self.cash + amount < -1e-6:
            raise ValueError(f"现金不足以转出：现金 {self.cash:.2f}，转出 {-amount:.2f}")
        if self.units + amount / nav <= 1e-9:
            raise ValueError("不能把账户全部转出；要结束账户请停止运行它")
        self.cash = _cents(self.cash + amount)
        self.units += amount / nav
        self.contributed = _cents(self.contributed + amount)

    def adjust_cash(self, amount: float) -> None:
        """现金修正（计入收益）。修正后现金不得为负。"""
        amount = _cents(amount)
        if self.cash + amount < -1e-6:
            raise ValueError(f"现金修正后为负：现金 {self.cash:.2f}，修正 {amount:+.2f}")
        self.cash = _cents(self.cash + amount)

    # ---- 存盘

    def to_dict(self) -> dict:
        data = {
            "cash": self.cash,
            "units": self.units,
            "contributed": self.contributed,
            "last_day": self.last_day,
            "positions": {s: asdict(p) for s, p in sorted(self.positions.items())},
            "pending": [asdict(o) for o in self.pending],
            "receivables": [asdict(r) for r in self.receivables],
        }
        if self.risk_state:  # 没启用风险覆盖层的账户不带这个字段，旧日志的状态照样对得上
            data["risk_state"] = dict(self.risk_state)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> Account:
        risk_state = dict(data.get("risk_state") or {})
        if risk_state:
            # 空表示「还没有起算点」，合法；非空但残缺必须当场炸，不能让最高净值被悄悄重置
            risk_overlay.read_state(risk_state, where="账户状态里的 risk_state")
        return cls(
            cash=float(data["cash"]),
            units=float(data["units"]),
            contributed=float(data.get("contributed", 0.0)),
            last_day=data.get("last_day"),
            positions={s: Position(**p) for s, p in data["positions"].items()},
            pending=[Order(**o) for o in data["pending"]],
            receivables=[Receivable(**r) for r in data.get("receivables", [])],
            risk_state=risk_state,
        )
