"""逐日推进账户。回测、模拟盘、实盘共用这一个 step。

每个交易日的顺序是固定的：

1. 解除 T+1 限制
2. 处理当日的除权除息（分红入现金、份额按比例折算）
3. 执行挂起的委托：先卖后买，按开盘价加滑点成交
4. 按收盘价估值，记下当日净值
5. 如果当天是信号日：让策略用截至当天收盘的数据给出目标权重，生成下一个交易日的委托

第 5 步只能看到当天及以前的数据，第 3 步执行的是更早的信号日生成的委托，所以不存在用未来数据交易的路径。
实盘时第 3 步换成导入的真实成交，其余不变。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Protocol

import pandas as pd

from quant.backtest import rules
from quant.backtest.account import Account, Fill, Order
from quant.config import CostModel, Universe
from quant.market import DataView, MarketData


class Strategy(Protocol):
    name: str

    def is_signal_day(self, day: pd.Timestamp) -> bool: ...

    def target_weights(self, view: DataView, held: list[str]) -> dict[str, float]:
        """返回各证券的目标权重，合计不超过 1；没列出的证券目标为 0。

        held 是当前持有的证券。策略自己不保存状态，同样的输入永远得到同样的输出。
        """
        ...


@dataclass(frozen=True)
class SimConfig:
    cash_buffer: float = 0.01  # 留作现金的比例，应对次日开盘高开和费用
    rebalance_band: float = 0.05  # 已持有的证券，权重偏离不到这个比例就不调整，省掉不必要的佣金
    carry_unfilled: bool = True  # 没成交的委托留到下一个交易日，直到成交或被新的信号取代


@dataclass
class DayRecord:
    date: str
    cash: float
    equity: float
    units: float
    nav: float
    positions: dict[str, int]
    fills: list[Fill] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)  # 没能成交的委托及原因
    events: list[dict] = field(default_factory=list)  # 分红、拆分
    orders: list[Order] = field(default_factory=list)  # 当日生成、下一个交易日执行的委托
    signal: dict | None = None  # 信号日的目标权重
    stale: list[str] = field(default_factory=list)  # 当天没有行情、按上一个收盘价估值的持仓
    fingerprint: str = ""

    def to_dict(self) -> dict:
        data = asdict(self)
        for key in ("cash", "equity"):
            data[key] = round(data[key], 4)
        return data


class Simulator:
    def __init__(
        self,
        market: MarketData,
        universe: Universe,
        costs: CostModel,
        strategy: Strategy,
        config: SimConfig | None = None,
    ) -> None:
        self.market = market
        self.universe = universe
        self.costs = costs
        self.strategy = strategy
        self.config = config or SimConfig()

    # ---- 一天

    def step(
        self,
        account: Account,
        day: pd.Timestamp,
        broker_fills: list[Fill] | None = None,
        deposit: float = 0.0,
        adjustment: float = 0.0,
        allow_signal: bool = True,
    ) -> DayRecord:
        """推进一个交易日。broker_fills 不为 None 时用真实成交代替模拟撮合。"""
        if account.last_day is not None and day <= pd.Timestamp(account.last_day):
            raise ValueError(f"{day:%Y-%m-%d} 不晚于账户已处理到的 {account.last_day}")
        previous = pd.Timestamp(account.last_day) if account.last_day else None

        account.release_t1()
        events = self._apply_actions(account, previous, day)

        if broker_fills is None:
            fills, rejected = self._execute(account, day)
        else:
            fills, rejected = self._apply_broker_fills(account, broker_fills)

        if adjustment:
            # 账面现金与券商实际现金的差额修正（分红到账时间、利息、费用差异等）。
            # 它改变净值，不改变份额：这些钱是账户自己挣到或花掉的，不是外部投入
            account.cash = round(account.cash + adjustment, 2)
            events.append({"type": "adjustment", "amount": adjustment})
        equity, stale = self.equity(account, day)
        nav = equity / account.units
        if deposit:
            account.deposit(deposit, nav)
            equity = round(equity + deposit, 4)
            events.append({"type": "deposit", "amount": deposit})

        record = DayRecord(
            date=f"{day:%Y-%m-%d}",
            cash=account.cash,
            equity=equity,
            units=account.units,
            nav=nav,
            positions={s: p.shares for s, p in sorted(account.positions.items())},
            fills=fills,
            rejected=rejected,
            events=events,
            stale=stale,
            fingerprint=self.market.fingerprint(self.universe.symbols, day),
        )
        if allow_signal and self.strategy.is_signal_day(day):
            weights = self.strategy.target_weights(self.market.view(day), sorted(account.positions))
            self._check_weights(weights)
            account.pending = self.make_orders(account, weights, day, equity)
            record.signal = {s: round(w, 6) for s, w in sorted(weights.items()) if w > 0}
            record.orders = [Order(**asdict(o)) for o in account.pending]
        elif not self.config.carry_unfilled:
            account.pending = []
        account.last_day = record.date
        return record

    # ---- 分步实现

    def _apply_actions(
        self, account: Account, previous: pd.Timestamp | None, day: pd.Timestamp
    ) -> list[dict]:
        out = []
        symbols = set(account.positions) | {o.symbol for o in account.pending}
        for symbol in sorted(symbols):
            for event in self.market.actions_between(symbol, previous, day):
                # 先分红后折算：分红按折算前的份额发放
                if event.cash_per_share > 0:
                    amount = account.apply_dividend(symbol, float(event.cash_per_share))
                    if amount:
                        out.append(
                            {
                                "type": "dividend",
                                "symbol": symbol,
                                "per_share": float(event.cash_per_share),
                                "amount": amount,
                            }
                        )
                if event.split_ratio != 1.0:
                    before = account.shares(symbol)
                    after = account.apply_split(symbol, float(event.split_ratio))
                    out.append(
                        {
                            "type": "split",
                            "symbol": symbol,
                            "ratio": float(event.split_ratio),
                            "before": before,
                            "after": after,
                        }
                    )
        return out

    def _limits(self, symbol: str, day: pd.Timestamp) -> tuple[float, float] | None:
        """当日的跌停价、涨停价。拿不到前收盘价（上市首日）时返回 None，不做限制。"""
        previous = self.market.last_close(symbol, day, inclusive=False)
        if previous is None:
            return None
        cash, ratio = 0.0, 1.0
        for event in self.market.actions_between(symbol, None, day):
            cash += float(event.cash_per_share)
            ratio *= float(event.split_ratio)
        instrument = self.universe.instruments[symbol]
        reference = rules.reference_price(previous, cash, ratio)
        return rules.limit_prices(reference, instrument.limit_pct(day.date()), instrument.kind)

    def _execute(self, account: Account, day: pd.Timestamp) -> tuple[list[Fill], list[dict]]:
        fills: list[Fill] = []
        rejected: list[dict] = []
        remaining: list[Order] = []
        ordered = sorted(account.pending, key=lambda o: (o.side != rules.SELL, o.symbol))
        for order in ordered:
            instrument = self.universe.instruments[order.symbol]
            lot = rules.lot_size(instrument.kind, order.symbol[:6])
            bar = self.market.bar(order.symbol, day)

            def reject(reason: str, _order: Order = order) -> None:
                rejected.append({"symbol": _order.symbol, "side": _order.side,
                                 "quantity": _order.quantity, "reason": reason})  # fmt: skip
                remaining.append(_order)

            if bar is None:
                reject("当日没有行情（停牌或数据未确认）")
                continue
            limits = self._limits(order.symbol, day)
            low, high = limits if limits else (0.0, float("inf"))
            if order.side == rules.BUY and bar.open >= high - 1e-9:
                reject(f"开盘即涨停（{bar.open}）")
                continue
            if order.side == rules.SELL and bar.open <= low + 1e-9:
                reject(f"开盘即跌停（{bar.open}）")
                continue

            price = rules.fill_price(order.side, bar.open, self.costs.slippage_rate, low, high)
            cap = bar.volume * self.costs.max_participation
            note = ""
            if order.side == rules.SELL:
                sellable = account.sellable(order.symbol)
                wanted = sellable if order.close_position else min(order.quantity, sellable)
                # 不足一手的零头只能在清仓时一次卖出
                whole = order.close_position and wanted == account.shares(order.symbol)
                quantity = (
                    wanted if whole and wanted <= cap else rules.floor_to_lot(min(wanted, cap), lot)
                )
                carry = wanted - quantity
            else:
                wanted = order.quantity
                within_volume = rules.floor_to_lot(min(wanted, cap), lot)
                quantity = rules.affordable_quantity(
                    account.cash, price, within_volume, lot, instrument.kind, self.costs
                )
                # 受成交量限制没买到的部分留到下一个交易日；因为现金不够而少买的部分不留，
                # 否则这笔委托会一直挂着、每天都失败
                carry = wanted - within_volume
                if quantity < within_volume:
                    note = f"现金不足，少买 {within_volume - quantity}"
            if quantity <= 0:
                if order.side == rules.BUY and carry == 0:
                    rejected.append({"symbol": order.symbol, "side": order.side,
                                     "quantity": order.quantity, "reason": "现金不足，未买入"})  # fmt: skip
                else:
                    reject("可成交数量为 0（可卖数量或成交量不足）")
                continue

            amount = round(quantity * price, 2)
            cost = rules.fees(instrument.kind, order.side, amount, self.costs)
            fill = Fill(
                date=f"{day:%Y-%m-%d}", symbol=order.symbol, side=order.side, quantity=quantity,
                price=price, amount=amount, commission=cost.commission,
                stamp_duty=cost.stamp_duty, transfer_fee=cost.transfer_fee,
                reference_price=order.reference_price, open_price=bar.open,
            )  # fmt: skip
            account.apply_fill(fill, instrument.t0)
            fills.append(fill)
            if note:
                rejected.append({"symbol": order.symbol, "side": order.side,
                                 "quantity": within_volume - quantity, "reason": note})  # fmt: skip
            if carry > 0:
                left = Order(**{**asdict(order), "quantity": carry})
                rejected.append({"symbol": order.symbol, "side": order.side,
                                 "quantity": carry, "reason": "只成交了一部分，其余顺延"})  # fmt: skip
                remaining.append(left)
        account.pending = remaining
        return fills, rejected

    def _apply_broker_fills(
        self, account: Account, broker_fills: list[Fill]
    ) -> tuple[list[Fill], list[dict]]:
        """记入真实成交。没有成交完的委托按剩余数量顺延，与模拟撮合的做法一致。"""
        applied = []
        for fill in sorted(broker_fills, key=lambda f: (f.side != rules.SELL, f.symbol)):
            instrument = self.universe.instruments.get(fill.symbol)
            if instrument is None:
                raise ValueError(f"成交记录里的 {fill.symbol} 不在标的池内")
            account.apply_fill(fill, instrument.t0)
            applied.append(fill)
        done: dict[tuple[str, str], int] = {}
        for fill in applied:
            done[(fill.symbol, fill.side)] = done.get((fill.symbol, fill.side), 0) + fill.quantity
        remaining, notes = [], []
        for order in account.pending:
            filled = min(done.get((order.symbol, order.side), 0), order.quantity)
            done[(order.symbol, order.side)] = done.get((order.symbol, order.side), 0) - filled
            if order.side == rules.SELL and order.close_position:
                left = account.shares(order.symbol)
            else:
                left = order.quantity - filled
                if order.side == rules.SELL:
                    left = min(left, account.shares(order.symbol))
            if left > 0:
                remaining.append(Order(**{**asdict(order), "quantity": left}))
                notes.append({"symbol": order.symbol, "side": order.side, "quantity": left,
                              "reason": "实际没有成交完，其余顺延"})  # fmt: skip
        for (symbol, side), extra in sorted(done.items()):
            if extra > 0:
                notes.append({"symbol": symbol, "side": side, "quantity": extra,
                              "reason": "计划外的成交（不在调仓清单里，或数量超出）"})  # fmt: skip
        account.pending = remaining
        return applied, notes

    def equity(self, account: Account, day: pd.Timestamp) -> tuple[float, list[str]]:
        """总资产，以及当天没有行情、只能按上一个收盘价估值的持仓。"""
        total, stale = account.cash, []
        for symbol, position in sorted(account.positions.items()):
            bar = self.market.bar(symbol, day)
            if bar is not None:
                price = bar.close
            else:
                price = self.market.last_close(symbol, day)
                stale.append(symbol)
                if price is None:
                    raise ValueError(f"{symbol} 在 {day:%Y-%m-%d} 及以前没有任何行情，无法估值")
            total += position.shares * price
        return round(total, 4), sorted(stale)  # 固定求和顺序并保留到 0.0001 元，结果才能逐位复现

    @staticmethod
    def _check_weights(weights: dict[str, float]) -> None:
        if any(w < -1e-12 or w != w for w in weights.values()):
            raise ValueError(f"目标权重不能为负或空值：{weights}")
        if sum(weights.values()) > 1 + 1e-9:
            raise ValueError(f"目标权重合计超过 1：{sum(weights.values()):.6f}")

    def make_orders(
        self, account: Account, weights: dict[str, float], day: pd.Timestamp, equity: float
    ) -> list[Order]:
        """把目标权重换算成委托。数量按信号日收盘价计算，下一个交易日执行。"""
        investable = equity * (1 - self.config.cash_buffer)
        created = f"{day:%Y-%m-%d}"
        orders: list[Order] = []
        for symbol in sorted(set(weights) | set(account.positions)):
            instrument = self.universe.instruments.get(symbol)
            if instrument is None:
                raise ValueError(f"策略给出了标的池以外的证券：{symbol}")
            weight = weights.get(symbol, 0.0)
            held = account.shares(symbol)
            bar = self.market.bar(symbol, day)
            if bar is None:
                if weight > 0 and held == 0:
                    raise ValueError(f"{symbol} 在信号日 {created} 没有行情，策略不应选中它")
                continue  # 持有但当天没有行情：无法定数量，保持不动
            lot = rules.lot_size(instrument.kind, symbol[:6])
            if weight <= 0:
                if held > 0:
                    orders.append(Order(symbol, rules.SELL, held, created, True, bar.close))
                continue
            # 已持有且仍在目标里：只有实际权重偏离目标超过阈值才调整。
            # 这里比的是权重而不是「按整手取整后的目标数量」：单价高的品种一手就占资金的三分之一，
            # 用取整后的数量比较，会仅仅因为预留现金就卖掉一手、下周再买回来。
            if held > 0 and abs(held * bar.close / equity - weight) < self.config.rebalance_band:
                continue
            target = rules.floor_to_lot(investable * weight / bar.close, lot)
            delta = target - held
            if delta > 0:
                orders.append(Order(symbol, rules.BUY, delta, created, False, bar.close))
            elif delta < 0:
                quantity = rules.floor_to_lot(-delta, lot)
                if quantity > 0:
                    orders.append(Order(symbol, rules.SELL, quantity, created, False, bar.close))
        return orders
