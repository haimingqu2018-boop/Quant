"""逐日推进账户。回测、模拟盘、实盘共用这一个 step。规则的文字说明见 docs/撮合规则.md。

每个交易日的顺序：

1. 解除 T+1 限制
2. 资金进出与现金修正（开盘前生效）
3. 到期的应收分红转入现金
4. 处理「今天生效」的除权除息（除权日停牌时推迟到复牌日）
5. 持仓修正（实盘：账面份额与券商实际不符、并且查明了原因时）
6. 执行挂起的委托：先卖后买，按开盘价加滑点成交，受涨跌停价和买入限价约束
7. 清理没有成交完的买单
8. 按收盘价估值，记下当日净值
9. 如果当天是信号日：策略用截至当天收盘的数据给出目标权重，生成下一个交易日的委托

第 9 步只能看到当天及以前的数据，第 6 步执行的是更早的信号日生成的委托，所以不存在用未来数据交易的路径。
实盘时第 6 步换成记入导入的真实成交，其余不变。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Protocol

import pandas as pd

from quant.backtest import rules
from quant.backtest.account import Account, Fill, Order
from quant.config import CostModel, Universe
from quant.market import DataView, MarketData
from quant.risk import overlay as risk_overlay

# ETF 买入保护拒绝买入时写进 rejected 的标记。daily 层的告警按这个常量匹配，
# 不再抄一遍文案——改了措辞会悄悄让"溢价保护拒绝了买入"这条告警变成哑巴。
PREMIUM_GUARD = "ETF 溢价率"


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
    price_band: float = 0.02  # 买入限价：开盘价高出参考价这么多就不追、顺延
    sell_band: float | None = None  # 卖出限价。None 表示不设：按开盘价卖，只有开盘跌停才卖不掉
    dividend_lag: int = 7  # 现金分红在除息生效日之后第几个交易日到账
    min_carry_fraction: float = 0.05  # 没买够的买单，剩余金额不到总资产的这个比例就放弃
    etf_buy_protection: bool = True  # ETF 买入保护：溢价率超过阈值时拒绝买入

    def __post_init__(self) -> None:
        """撮合设定逐项检查类型和范围。写进账户配置之前就拦住没法用的值，而不是等记账时出错。"""

        def number(name: str, low: float, high: float, low_open: bool = False) -> None:
            value = getattr(self, name)
            ok = isinstance(value, int | float) and not isinstance(value, bool)
            ok = (
                ok
                and value == value
                and (low < value if low_open else low <= value)
                and value <= high
            )
            if not ok:
                bound = "大于" if low_open else "不小于"
                raise ValueError(
                    f"sim.{name} 应是{bound} {low}、不大于 {high} 的数，实际为 {value!r}"
                )

        number("cash_buffer", 0.0, 0.5)
        number("rebalance_band", 0.0, 1.0)
        number("price_band", 0.0, 1.0, low_open=True)
        if self.sell_band is not None:
            number("sell_band", 0.0, 1.0, low_open=True)
        number("min_carry_fraction", 0.0, 1.0)
        lag = self.dividend_lag
        if isinstance(lag, bool) or not isinstance(lag, int) or not 1 <= lag <= 30:
            raise ValueError(f"sim.dividend_lag 应是 1 到 30 的整数，实际为 {lag!r}")
        if not isinstance(self.etf_buy_protection, bool):
            raise ValueError(
                f"sim.etf_buy_protection 应是 true 或 false，实际为 {self.etf_buy_protection!r}"
            )


@dataclass
class DayRecord:
    date: str
    cash: float
    equity: float
    units: float
    nav: float
    positions: dict[str, int]
    receivable: float = 0.0  # 已记账、尚未到账的分红
    fills: list[Fill] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)  # 没能成交的委托及原因
    events: list[dict] = field(default_factory=list)  # 分红、拆分、资金进出
    orders: list[Order] = field(
        default_factory=list
    )  # 信号日当天生成的委托；非信号日为空，顺延的委托看账户状态里的 pending
    signal: dict | None = None  # 信号日的目标权重（经过风险覆盖层之后的）
    risk: dict | None = None  # 风险覆盖层做了什么：策略原本的权重、每条规则的改动。没启用时为空
    stale: list[str] = field(default_factory=list)  # 当天没有行情、按上一个收盘价估值的持仓
    fingerprint: str = ""

    def to_dict(self) -> dict:
        data = asdict(self)
        for key in ("cash", "equity", "receivable"):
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
        overlay: risk_overlay.Overlay | None = None,
    ) -> None:
        self.market = market
        self.universe = universe
        self.costs = costs
        self.strategy = strategy
        self.config = config or SimConfig()
        self.overlay = overlay or risk_overlay.Overlay()

    # ---- 一天

    def step(
        self,
        account: Account,
        day: pd.Timestamp,
        broker_fills: list[Fill] | None = None,
        deposit: float = 0.0,
        adjustment: float = 0.0,
        allow_signal: bool = True,
        allow_execution: bool = True,
        position_adjustments: dict[str, int] | None = None,
        freeze: bool = False,
        skip_reason: str = "执行开关关闭",
        signal_day: bool | None = None,
    ) -> DayRecord:
        """推进一个交易日。broker_fills 不为 None 时用真实成交代替模拟撮合。

        allow_execution=False：今天不撮合，挂着的委托留着（skip_reason 写进记录）。
        allow_signal=False：不出新信号、风控也不减仓；今天收盘后还没成交的委托不再顺延。
        freeze=True：量化关闭。开盘前撤掉全部挂单，不撮合、不出信号，只做估值和记账。
        signal_day：今天是不是信号日。不给时问策略；重放账户日志时给的是当时记下的判断
        （「本周、本月剩余的开市安排」事后可能变，重放不能重新判断）。
        在账户的副本上算，全部成功之后才写回：中途出错时传进来的账户原样不动。
        """
        if account.last_day is not None and day <= pd.Timestamp(account.last_day):
            raise ValueError(f"{day:%Y-%m-%d} 不晚于账户已处理到的 {account.last_day}")
        trial = Account.from_dict(account.to_dict())
        record = self._step(
            trial, day, broker_fills, deposit, adjustment, allow_signal and not freeze,
            allow_execution and not freeze, position_adjustments or {}, freeze, skip_reason,
            signal_day,
        )  # fmt: skip
        account.__dict__.update(trial.__dict__)
        return record

    def _step(
        self,
        account: Account,
        day: pd.Timestamp,
        broker_fills: list[Fill] | None,
        deposit: float,
        adjustment: float,
        allow_signal: bool,
        allow_execution: bool,
        position_adjustments: dict[str, int],
        freeze: bool = False,
        skip_reason: str = "执行开关关闭",
        signal_day: bool | None = None,
    ) -> DayRecord:
        previous = pd.Timestamp(account.last_day) if account.last_day else None
        today = f"{day:%Y-%m-%d}"
        events: list[dict] = []

        account.release_t1()
        if deposit:
            # 按上一交易日收盘的净值折算份额：这笔钱当天开盘就能用，而净值要等收盘才有新的
            nav_before = self._nav_before(account, day)
            account.deposit(deposit, nav_before)
            events.append({"type": "deposit", "amount": deposit, "nav": nav_before})
        if adjustment:
            account.adjust_cash(adjustment)
            events.append({"type": "adjustment", "amount": adjustment})
        collected = account.collect_receivables(self._receivable_cutoff(day))
        if collected:
            events.append({"type": "dividend_received", "amount": collected})
        events += self._apply_actions(account, previous, day)
        for symbol, delta in sorted(position_adjustments.items()):
            if symbol not in self.universe.instruments:
                raise ValueError(f"持仓修正里的 {symbol} 不在标的池内")
            before = account.shares(symbol)
            after = account.adjust_position(symbol, int(delta))
            events.append({"type": "position_adjustment", "symbol": symbol, "delta": int(delta),
                           "before": before, "after": after})  # fmt: skip

        cancelled: list[dict] = []
        if freeze and account.pending:
            cancelled = [
                {"symbol": o.symbol, "side": o.side, "quantity": o.quantity,
                 "reason": "量化已关闭，撤销挂着的委托"}
                for o in account.pending
            ]  # fmt: skip
            account.pending = []
        if broker_fills is not None:
            fills, rejected, early = self._apply_broker_fills(account, broker_fills, day)
            if early:
                events.append({"type": "dividend_received", "amount": early, "early": True})
            self._prune_buys(account, day, rejected)
        elif allow_execution:
            fills, rejected = self._execute(account, day)
            self._prune_buys(account, day, rejected)
        else:
            # 今天不撮合，挂着的委托原样留着
            fills = []
            rejected = [
                {"symbol": o.symbol, "side": o.side, "quantity": o.quantity,
                 "reason": f"{skip_reason}，今天不撮合"}
                for o in account.pending
            ]  # fmt: skip
        rejected = cancelled + rejected
        if not allow_signal and not freeze and account.pending:
            # 信号开关关着：不会再有新信号来取代这些委托，没成交的到此为止
            rejected += [
                {"symbol": o.symbol, "side": o.side, "quantity": o.quantity,
                 "reason": "信号开关关闭，没成交的委托不再顺延"}
                for o in account.pending
            ]  # fmt: skip
            account.pending = []

        equity, stale = self.equity(account, day)
        nav = equity / account.units

        record = DayRecord(
            date=today,
            cash=account.cash,
            equity=equity,
            units=account.units,
            nav=nav,
            positions={s: p.shares for s, p in sorted(account.positions.items())},
            receivable=account.receivable_total,
            fills=fills,
            rejected=rejected,
            events=events,
            stale=stale,
            fingerprint=self.market.fingerprint(self.universe.symbols, day),
        )
        # 回撤规则的状态每天用收盘净值更新一次。没有启用回撤规则的账户不带这份状态
        drawdown = None
        if self.overlay.uses_drawdown:
            drawdown = risk_overlay.update_drawdown(account.risk_state, nav, self.overlay)
        if allow_signal and signal_day is None:
            signal_day = self.strategy.is_signal_day(day)
        if allow_signal and signal_day:
            view = self.market.view(day)
            weights = self.strategy.target_weights(view, sorted(account.positions))
            self._check_weights(weights)
            if self.overlay.active:
                tier = None
                if drawdown is not None:
                    tier = risk_overlay.drawdown_scale(drawdown, nav, self.overlay)
                    drawdown.scale = tier[1]
                raw = weights
                weights, steps = risk_overlay.apply(raw, view, self.universe, self.overlay, tier)
                record.risk = risk_overlay.RiskNote(raw, steps).to_dict()
            account.pending, notes = self.make_orders(account, weights, day, equity)
            record.rejected += notes
            record.signal = {s: round(w, 6) for s, w in sorted(weights.items()) if w > 0}
            record.orders = [Order(**asdict(o)) for o in account.pending]
        elif allow_signal and drawdown is not None and self.overlay.drawdown_check == "daily":
            self._derisk_off_schedule(account, day, equity, nav, drawdown, record)
        if drawdown is not None:
            account.risk_state = drawdown.to_dict()
        elif account.risk_state:
            account.risk_state = {}  # 规则被关掉之后不再保留旧状态，重新启用时从那天的净值起算
        account.last_day = today
        return record

    def _derisk_off_schedule(
        self,
        account: Account,
        day: pd.Timestamp,
        equity: float,
        nav: float,
        drawdown: risk_overlay.DrawdownState,
        record: DayRecord,
    ) -> None:
        """非信号日：回撤档位变深就减仓；档位放宽只留记录，不买回。

        `drawdown.scale` 记的是**上一次按规则定出的仓位系数**（信号日定仓和这里都写它），
        只有委托没完全成交时它才和账上敞口分开。三种结果都要看得见（评审 F7）：
        - 新系数更小：按比例 `新/旧` 减仓，只减不加、不换品种；当天没行情的持仓动不了，保持原样。
        - 新系数更大（中途 `account-reconfigure` 放宽档位，或净值回升后又落进浅档）：不买回——
          非信号日不加仓是规格写死的。但系数必须跟着新规则走，否则状态里留着旧的深档系数，
          下一次回撤拿它当基准，该减的仓反而减不掉；原先这里直接 return，调整被静默吞掉。
          现在同时记一条 `drawdown_pending`，把「规则允许的仓位」和「上次定仓的仓位」并列写出来。
        - 两者相等（含只有浮点差）：什么都不做。
        """
        depth, scale = risk_overlay.drawdown_scale(drawdown, nav, self.overlay)
        applied = drawdown.scale
        current = {}
        for symbol, position in sorted(account.positions.items()):
            bar = self.market.bar(symbol, day)
            if bar is not None and equity > 0:
                current[symbol] = position.shares * bar.close / equity
        if scale > applied + risk_overlay.EPS:
            drawdown.scale = scale
            record.risk = risk_overlay.RiskNote(
                current,
                [
                    {
                        "rule": "drawdown_pending",
                        "tier_scale": round(scale, 6),
                        "applied_scale": round(applied, 6),
                        "drawdown": round(depth, 6),
                        "note": f"这一档允许的仓位是 {scale:.0%}，上次定仓只用了 {applied:.0%}；"
                        "非信号日不加仓，等下一个信号日恢复。",
                    }
                ],  # fmt: skip
                trigger="drawdown_pending",
            ).to_dict()
            return
        if scale >= applied - risk_overlay.EPS:
            return
        if not current:
            record.rejected += [
                {"symbol": s, "side": "-", "quantity": p.shares,
                 "reason": f"回撤档位要求把仓位降到 {scale:.0%}，但当天没有行情，卖不掉"}
                for s, p in sorted(account.positions.items())
            ]  # fmt: skip
            return
        ratio = scale / applied if applied > risk_overlay.EPS else 0.0
        weights = {s: w * ratio for s, w in current.items()}
        account.pending, notes = self.make_orders(account, weights, day, equity)
        drawdown.scale = scale
        record.rejected += notes
        record.signal = {s: round(w, 6) for s, w in sorted(weights.items()) if w > 0}
        record.orders = [Order(**asdict(o)) for o in account.pending]
        step = {"rule": "drawdown", "scale": round(ratio, 6), "drawdown": round(depth, 6),
                "from": round(applied, 6), "to": round(scale, 6)}  # fmt: skip
        record.risk = risk_overlay.RiskNote(current, [step], trigger="drawdown").to_dict()

    # ---- 分步实现

    def _nav_before(self, account: Account, day: pd.Timestamp) -> float:
        """上一交易日收盘的净值。还没有处理过任何一天时为 1。"""
        if account.last_day is None:
            return 1.0
        equity, _ = self.equity(account, pd.Timestamp(account.last_day))
        return equity / account.units

    def _apply_actions(
        self, account: Account, previous: pd.Timestamp | None, day: pd.Timestamp
    ) -> list[dict]:
        out = []
        symbols = set(account.positions) | {o.symbol for o in account.pending}
        for symbol in sorted(symbols):
            instrument = self.universe.instruments[symbol]
            lot = rules.lot_size(instrument.kind, symbol[:6])
            for event in self.market.effective_actions(symbol, previous, day):
                ex_date = f"{event.ex_date:%Y-%m-%d}"
                # 先分红后折算：分红按折算前的份额发放
                if event.cash_per_share > 0:
                    booked = f"{day:%Y-%m-%d}"
                    amount = account.declare_dividend(symbol, event.cash_per_share, ex_date, booked)
                    if amount:
                        out.append({"type": "dividend", "symbol": symbol, "ex_date": ex_date,
                                    "per_share": event.cash_per_share, "amount": amount,
                                    "lag": self.config.dividend_lag})  # fmt: skip
                if event.split_ratio != 1.0:
                    before = account.shares(symbol)
                    after = account.apply_split(symbol, event.split_ratio, lot)
                    out.append({"type": "split", "symbol": symbol, "ex_date": ex_date,
                                "ratio": event.split_ratio, "before": before, "after": after})  # fmt: skip
        return out

    def _receivable_cutoff(self, day: pd.Timestamp) -> str | None:
        """今天到账的应收分红，其记账日最晚是哪一天：往回数 dividend_lag 个交易日。

        只用到今天及以前的交易日历。如果反过来在记账那天往后推算到账日，就要用到未来的日历，
        而日历只排到当年年底，年末记账的分红日后重算时会得到不同的到账日。
        """
        days = self.market.trading_days
        position = int(days.searchsorted(day, side="right")) - 1 - self.config.dividend_lag
        return f"{days[position]:%Y-%m-%d}" if position >= 0 else None

    def _reference(self, symbol: str, day: pd.Timestamp) -> float | None:
        """当天的参考价：上一个有行情日的收盘价，按今天生效的除权除息逐个调整。上市首日为 None。"""
        previous = self.market.last_close(symbol, day, inclusive=False)
        if previous is None:
            return None
        return rules.chained_reference(previous, self.market.effective_actions(symbol, None, day))

    def _price_window(self, symbol: str, day: pd.Timestamp) -> tuple[float, float, float, float]:
        """返回（跌停价，涨停价，卖出价下限，买入价上限）。上市首日没有参考价，都不限制。"""
        instrument = self.universe.instruments[symbol]
        reference = self._reference(symbol, day)
        if reference is None:
            return 0.0, float("inf"), 0.0, float("inf")

        # 股票使用新的 limit_rules 模块，ETF 维持原路径
        if instrument.kind == "stock":
            from quant.data import limit_rules
            # TODO: P0-2 完成后传入真实的 is_st 和 listing_days
            # 当前使用默认值：is_st=False, listing_days=100（安全值，不会触发新股不限规则）
            pct = limit_rules.limit_pct(symbol, day, is_st=False, listing_days=100)
            if pct is None:
                # 新股前 5 日不限
                return 0.0, float("inf"), 0.0, float("inf")
        else:
            pct = instrument.limit_pct(day.date())

        return rules.order_limits(
            reference, pct, instrument.kind,
            self.config.price_band, self.config.sell_band,
        )  # fmt: skip

    def _execute(self, account: Account, day: pd.Timestamp) -> tuple[list[Fill], list[dict]]:
        fills: list[Fill] = []
        rejected: list[dict] = []
        remaining: list[Order] = []
        ordered = sorted(account.pending, key=lambda o: (o.side != rules.SELL, o.symbol))
        for order in ordered:
            instrument = self.universe.instruments[order.symbol]
            lot = rules.lot_size(instrument.kind, order.symbol[:6])
            tick = rules.tick_size(instrument.kind)
            bar = self.market.bar(order.symbol, day)

            def defer(reason: str, _order: Order = order, quantity: int | None = None) -> None:
                rejected.append({"symbol": _order.symbol, "side": _order.side,
                                 "quantity": quantity or _order.quantity, "reason": reason})  # fmt: skip
                remaining.append(_order)

            if bar is None:
                defer("当日没有行情（停牌或数据未确认）")
                continue
            limit_low, limit_high, sell_floor, buy_cap = self._price_window(order.symbol, day)
            if order.side == rules.BUY:
                if bar.open >= limit_high - 1e-9:
                    defer(f"开盘即涨停（{bar.open}）")
                    continue
                if bar.open > buy_cap + 1e-9:
                    defer(f"开盘价 {bar.open} 高于限价 {buy_cap}")
                    continue
                # ETF 买入保护：溢价率超过阈值时拒绝买入
                if self.config.etf_buy_protection and instrument.kind == "fund":
                    try:
                        from quant.data import etf_nav

                        nav_data = etf_nav.load_nav(order.symbol)
                        if nav_data is not None:
                            day_data = nav_data.on(day.date())
                            if day_data is not None:
                                iopv = day_data.get("iopv")
                                if iopv is not None and iopv > 0:
                                    premium = (bar.open - iopv) / iopv
                                    if premium > 0.02:
                                        defer(f"{PREMIUM_GUARD} {premium:.2%} 超过 2%，拒绝买入")
                                        continue
                    except Exception:  # noqa: BLE001 保护检查失败不阻断交易
                        pass
            else:
                if bar.open <= limit_low + 1e-9:
                    defer(f"开盘即跌停（{bar.open}）")
                    continue
                if bar.open < sell_floor - 1e-9:
                    defer(f"开盘价 {bar.open} 低于限价 {sell_floor}")
                    continue
            price = rules.fill_price(
                order.side, bar.open, self.costs.slippage_rate, sell_floor, buy_cap, tick
            )
            cap = bar.volume * self.costs.max_participation
            short_of_cash = False
            if order.side == rules.SELL:
                sellable = account.sellable(order.symbol)
                wanted = sellable if order.close_position else min(order.quantity, sellable)
                # 不足一手的零头只能在清仓时一次卖出
                whole = order.close_position and wanted == account.shares(order.symbol)
                quantity = (
                    wanted if whole and wanted <= cap else rules.floor_to_lot(min(wanted, cap), lot)
                )
            else:
                wanted = order.quantity
                within_volume = rules.floor_to_lot(min(wanted, cap), lot)
                quantity = rules.affordable_quantity(
                    account.cash, price, within_volume, lot, instrument.kind, self.costs
                )
                short_of_cash = quantity < within_volume
            if quantity <= 0:
                reason = "现金不足" if short_of_cash else "可卖数量或成交量不足"
                defer(f"可成交数量为 0（{reason}）")
                continue

            amount = rules.round_money(quantity * price)
            cost = rules.fees(instrument.kind, order.side, amount, self.costs)
            fill = Fill(
                date=f"{day:%Y-%m-%d}", symbol=order.symbol, side=order.side, quantity=quantity,
                price=price, amount=amount, commission=cost.commission,
                stamp_duty=cost.stamp_duty, transfer_fee=cost.transfer_fee,
                reference_price=order.reference_price, open_price=bar.open,
            )  # fmt: skip
            account.apply_fill(fill, instrument.same_day_sellable(day.date()))
            fills.append(fill)
            carry = wanted - quantity
            if carry > 0:
                left = Order(**{**asdict(order), "quantity": carry})
                why = "现金不足" if short_of_cash else "受成交量或可卖数量限制"
                rejected.append({"symbol": order.symbol, "side": order.side, "quantity": carry,
                                 "reason": f"只成交了一部分（{why}），其余顺延"})  # fmt: skip
                remaining.append(left)
        account.pending = remaining
        return fills, rejected

    def _apply_broker_fills(
        self, account: Account, broker_fills: list[Fill], day: pd.Timestamp
    ) -> tuple[list[Fill], list[dict], float]:
        """记入真实成交。返回（记入的成交，说明记录，为了付买入款而提前转入现金的应收分红）。

        顺序：先记卖出里当时可卖的部分，再记买入，最后记其余的卖出。当天可卖的品种先买后卖、
        卖了买回再卖，合并成一买一卖之后都能按这个顺序记进去。
        """
        fills = []
        for fill in broker_fills:
            if self.universe.instruments.get(fill.symbol) is None:
                raise ValueError(f"成交记录里的 {fill.symbol} 不在标的池内")
            bar = self.market.bar(fill.symbol, day)
            waiting = self.market.pending_actions(fill.symbol, day, day)
            if bar is None and waiting:
                # 行情没确认时除权除息不会生效，账面还是除权前的份额，这笔成交记进去一定是错的
                dates = "、".join(f"{e.ex_date:%Y-%m-%d}" for e in waiting)
                raise ValueError(
                    f"{fill.symbol} 在 {day:%Y-%m-%d} 有成交，但当天的行情还没有被确认，"
                    f"而它有除权除息（除权日 {dates}）要等行情确认才能生效。等数据确认后再记账"
                )
            # 导入时当天的行情可能还没更新，开盘价在记账这一刻补上
            if bar is not None and not fill.open_price:
                fill = replace(fill, open_price=bar.open)
            fills.append(fill)
        sells = sorted((f for f in fills if f.side == rules.SELL), key=lambda f: f.symbol)
        buys = sorted((f for f in fills if f.side == rules.BUY), key=lambda f: f.symbol)

        later: list[tuple[Fill, int]] = []
        for fill in sells:
            now = min(fill.quantity, account.sellable(fill.symbol))
            if now > 0:
                self._book(account, fill, day, now, 0)
            if now < fill.quantity:
                later.append((fill, now))
        early = 0.0
        for fill in buys:
            # 清单的数量是按含应收分红的总资产算的，而分红实际到账比账面早（除息后 3 至 7 个交易日）。
            # 真实的买入用到了这笔钱，就说明它已经到了：把应收提前转入现金，不会重复入账
            shortfall = rules.round_money(fill.amount + fill.fees - account.cash)
            early = rules.round_money(early + account.collect_early(shortfall))
            self._book(account, fill, day, fill.quantity, 0)
        for fill, done in later:
            self._book(account, fill, day, fill.quantity - done, done)
        applied = [*sells, *buys]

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
        return applied, notes, early

    def _book(
        self, account: Account, fill: Fill, day: pd.Timestamp, quantity: int, already: int
    ) -> None:
        """把一笔成交里的 quantity 份记进账户。already 是这笔成交此前已经记过的数量。

        一笔成交分两次记时，金额和费用按数量比例拆开，后一次取余数，两次合计与原数分毫不差。
        """
        instrument = self.universe.instruments[fill.symbol]
        part = fill
        if quantity != fill.quantity:

            def share(value: float) -> float:
                first = rules.round_money(value * (already or quantity) / fill.quantity)
                return rules.round_money(value - first) if already else first

            part = replace(
                fill, quantity=quantity, amount=share(fill.amount),
                commission=share(fill.commission), stamp_duty=share(fill.stamp_duty),
                transfer_fee=share(fill.transfer_fee),
            )  # fmt: skip
        account.apply_fill(part, instrument.same_day_sellable(day.date()))

    def _prune_buys(self, account: Account, day: pd.Timestamp, rejected: list[dict]) -> None:
        """没有成交完的买单：剩余金额太小、或者没有卖单在等待且现金连一手都买不起，就放弃。

        放弃的原因写进 rejected 里这笔委托已有的那条记录，一笔委托只留一条说明。
        """
        if not account.pending:
            return
        equity, _ = self.equity(account, day)
        sells_waiting = any(o.side == rules.SELL for o in account.pending)
        kept = []
        for order in account.pending:
            if order.side == rules.BUY:
                instrument = self.universe.instruments[order.symbol]
                lot = rules.lot_size(instrument.kind, order.symbol[:6])
                price = self.market.last_close(order.symbol, day) or order.reference_price
                remaining_value = order.quantity * price
                too_small = remaining_value < self.config.min_carry_fraction * equity
                # 「买不起」与成交时用同一个条件：一手的金额加上佣金超过现金
                one_lot = rules.affordable_quantity(
                    account.cash, price, lot, lot, instrument.kind, self.costs
                )
                unaffordable = not sells_waiting and one_lot == 0
                if too_small or unaffordable:
                    why = (
                        "剩余金额太小，放弃"
                        if too_small
                        else "现金不够一手且没有待成交的卖单，放弃"
                    )
                    note = next(
                        (r for r in rejected
                         if r["symbol"] == order.symbol and r["side"] == rules.BUY),
                        None,
                    )  # fmt: skip
                    if note is None:
                        rejected.append({"symbol": order.symbol, "side": order.side,
                                         "quantity": order.quantity, "reason": why})  # fmt: skip
                    else:
                        note["reason"] = note["reason"].replace("，其余顺延", "") + "；" + why
                    continue
            kept.append(order)
        account.pending = kept

    def equity(self, account: Account, day: pd.Timestamp) -> tuple[float, list[str]]:
        """总资产（含应收分红），以及当天没有行情、只能按上一个收盘价估值的持仓。"""
        total, stale = account.cash + account.receivable_total, []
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
    ) -> tuple[list[Order], list[dict]]:
        """把目标权重换算成委托。数量按信号日收盘价计算，下一个交易日执行。

        返回（新的委托列表，说明记录）。当天没有行情的持仓保持不动，它原有的委托被保留。
        """
        investable = equity * (1 - self.config.cash_buffer)
        created = f"{day:%Y-%m-%d}"
        orders: list[Order] = []
        notes: list[dict] = []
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
                orders += [o for o in account.pending if o.symbol == symbol]
                notes.append({"symbol": symbol, "side": "-", "quantity": held,
                              "reason": "信号日没有行情，持仓和原有委托保持不动"})  # fmt: skip
                continue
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
            if target == 0:
                # 目标金额买不起一手。没有持仓：不买。已经持有：留一手（不足一手的零头原样留着），
                # 这是离目标最近的持仓；全部卖掉反而离目标更远
                keep = min(held, lot)
                state = "留作现金" if held == 0 else f"持仓保留 {keep} 份"
                notes.append({"symbol": symbol, "side": rules.BUY, "quantity": 0,
                              "reason": f"目标金额 {investable * weight:,.0f} 元不足一手"
                                        f"（{lot} 份 × {bar.close}），{state}"})  # fmt: skip
                target = keep
            # 买卖都按整手下单。持仓带着折算留下的零头时，差额不是整手，零头部分不下单
            quantity = rules.floor_to_lot(abs(target - held), lot)
            if quantity > 0:
                side = rules.BUY if target > held else rules.SELL
                orders.append(Order(symbol, side, quantity, created, False, bar.close))
        return orders, notes
