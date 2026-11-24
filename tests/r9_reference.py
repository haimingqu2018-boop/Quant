"""第 9 轮的独立参考实现：只用标准库 + pandas，**不 import 任何 quant 的代码**。

为什么要单独写一份：撮合与账本的那套实现（`quant/backtest/rules.py`、`simulator.py`、`account.py`）
写的时候有 docs/撮合规则.md 当依据，但它自己既是实现又是唯一的裁判——规则读错了、实现就错，
测试也是照着实现写的，永远发现不了。这一份按同一套文字规则**独立**再实现一遍，
用同样的输入算同样的结果，两边逐位对比（容差 0）。不一致只有两种可能：
要么撮合/账本算错了，要么这份参考实现读错了规则——两边都得回到文档去核。

它照着的是文档，不是源码：

- 每手 100 份、最小报价单位 0.001（基金）；数量向下取整到整手；
- 金额与费用四舍五入到分（十进制 ROUND_HALF_UP）；佣金 = max(成交额 × 费率, 最低佣金)，
  印花税只在卖出收，过户费买卖都收，逐项到分后再相加；
- 信号日收盘出信号，**下一个交易日开盘**成交：成交价 = 开盘价往不利方向取整到报价单位，
  不超出当天能成交的价格区间（涨跌停价与限价取较紧的那个）；
- 开盘即涨停买不到、开盘即跌停卖不掉；买入不追高于参考价 ×（1 + price_band）；
- T+1：当天买入的次日才可卖（t0 品种当天就能卖）；
- 先卖后买（同一天多笔委托时，卖单先撮合，回款给买单用）；
- 现金分红：除息生效日按持有份额记应收，之后第 dividend_lag 个交易日到账；
  份额折算：持仓向下取整到 1 份，挂单同比例折算后向下取整到整手；
- 停牌（当天没有行情）：委托顺延，持仓按上一个收盘价估值；
- 净值 = 总资产 ÷ 份额，总资产 = 现金 + 应收分红 + Σ 持仓 × 收盘价（保留到 0.0001 元）；
- 实盘记账（第 5 节）：成交数量、价格、金额、费用都以导入的为准；先记每笔卖出里当时可卖的部分，
  再记买入，最后记卖出剩下的部分；分两段记的成交按数量拆金额与费用、后一段取余数；
  买入缺的钱不超过应收分红时，按记账先后把应收整笔提前转入现金；没成交完的部分回落到第 4 节。

这一份**故意不复刻**的边角（对比时把场景设计成碰不到它们，碰到了就是要报出来的分歧）：
ETF 溢价保护（需要净值数据）、风险覆盖层减仓。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

_CENT = Decimal("0.01")
BUY, SELL = "buy", "sell"


def cents(value: float) -> float:
    """四舍五入到分，用十进制算，不靠 float 的 round。"""
    return float(Decimal(repr(round(value, 10))).quantize(_CENT, rounding=ROUND_HALF_UP))


def fee_parts(rule: Rule, side: str, amount: float) -> tuple[float, float, float]:
    """一笔成交的逐项费用：（佣金、印花税、过户费），各自四舍五入到分。"""
    if amount <= 0:
        return 0.0, 0.0, 0.0
    commission = cents(max(amount * rule.commission_rate, rule.commission_min))
    stamp = cents(amount * rule.stamp_duty_rate) if side == SELL else 0.0
    transfer = cents(amount * rule.transfer_fee_rate)
    return commission, stamp, transfer


def fee_total(rule: Rule, side: str, amount: float) -> float:
    """一笔成交的费用合计。

    写成模块函数而不是只给 `Reference` 当方法，是为了让**实盘导入那一段的输入**也走这份算法：
    用例按券商口吻报进成交时，成交额与费用必须由参考实现自己算，不能反过来借引擎的
    `rules.fees`（规格 §3：不许 import 被测的撮合与记账代码）。费率**数值**仍然来自
    `CostModel` 那份配置——那是两边共享的输入，不是任何一侧算出来的结果。
    """
    return round(sum(fee_parts(rule, side, amount)), 2)


def floor_lot(quantity: float, lot: int) -> int:
    if quantity <= 0:
        return 0
    return int(math.floor(quantity / lot + 1e-9)) * lot


def round_price(price: float, tick: float, mode: str = "nearest") -> float:
    rounding = {"nearest": ROUND_HALF_UP, "up": ROUND_CEILING, "down": ROUND_FLOOR}[mode]
    return float(Decimal(repr(round(price, 10))).quantize(Decimal(str(tick)), rounding=rounding))


@dataclass(frozen=True)
class Rule:
    """费率与撮合设定，全部是显式数字，没有默认值可猜。"""

    lot: int = 100
    tick: float = 0.001
    commission_rate: float = 0.00025
    commission_min: float = 5.0
    stamp_duty_rate: float = 0.0  # 只有卖出收
    transfer_fee_rate: float = 0.0
    slippage_rate: float = 0.0
    max_participation: float = 1.0
    limit_pct: float = 0.10
    cash_buffer: float = 0.0
    rebalance_band: float = 0.0
    price_band: float = 0.02
    sell_band: float | None = None
    dividend_lag: int = 7
    min_carry_fraction: float = 0.0


@dataclass(frozen=True)
class Event:
    """一个除权除息事件：除息日、每份现金、拆分比例。"""

    ex_date: object
    cash_per_share: float = 0.0
    split_ratio: float = 1.0


@dataclass
class Fill:
    date: str
    symbol: str
    side: str
    quantity: int
    price: float
    amount: float
    fees: float


@dataclass
class Day:
    date: str
    cash: float
    equity: float
    nav: float
    units: float
    receivable: float
    positions: dict[str, int] = field(default_factory=dict)
    cost: dict[str, float] = field(default_factory=dict)  # 持仓总成本（含买入费用）
    fills: list[Fill] = field(default_factory=list)
    deferred: list[str] = field(default_factory=list)  # 顺延/放弃的委托说明里的 key
    signal: dict[str, float] | None = None  # 非信号日为 None；信号日即使全现金也是 {}


class Reference:
    """按文档规则把一段合成行情跑成逐日的账。

    `bars[symbol][day] = (open, high, low, close, volume)`，缺那天就是停牌（键不存在）。
    `events[symbol]` 是除权除息列表。`days` 是完整交易日历（升序），`run` 在其子区间上推进。
    """

    def __init__(self, bars: dict, events: dict, days, rule: Rule, t0=(), lookback=None) -> None:
        self.bars = bars
        self.events = {s: sorted(v, key=lambda e: e.ex_date) for s, v in events.items()}
        self.days = list(days)
        self.rule = rule
        self.t0 = set(t0)  # 当天买入当天可卖（跨境 ETF）
        # 策略要求的历史长度：行情不足 lookback + 1 根时不入选。None 表示不设门槛。
        self.lookback = lookback
        self.held: set[str] = set()  # run 期间每天收盘刷新，供 momentum_weights 判断停牌占名额
        self.pending: list[dict] = []  # 挂着的委托；测试用 Scripted 时可以直接往里塞订单

    # ---- 行情与除权

    def bar(self, symbol: str, day):
        return self.bars.get(symbol, {}).get(day)

    def closes(self, symbol: str):
        out = {}
        for day in self.days:
            row = self.bar(symbol, day)
            if row is not None:
                out[day] = float(row[3])
        return out

    def last_close(self, symbol: str, day, inclusive: bool = True):
        closes = self.closes(symbol)
        seen = [d for d in self.days if (d <= day if inclusive else d < day) and d in closes]
        return closes[seen[-1]] if seen else None

    def effective(self, symbol: str, previous, day) -> list[Event]:
        """在 (previous, day] 这个区间里**生效**的除权除息事件。

        生效日 = 除权日当天或之后、这只证券第一个有行情的交易日（文档第 2 节）。除权日停牌时
        推迟到复牌那天一起调整，所以这里不能直接比 ex_date ≤ day：那样会在停牌那天就发分红、
        而价格还是折算前的，净值翻倍。参考实现原来正是这样读的，已按文档改过来。
        `previous` 是上一个交易日：只取在这一步**新**生效的事件，未来的事件一个字都不能掺进来
        （`previous is None` 只表示「没有更早的一天」，日期上界仍然要查——写成
        `previous is None or previous < when <= day` 会被短路掉，第 9 轮对账撞上的就是这里）。
        """
        rows = self.bars.get(symbol, {})
        hit = []
        for event in self.events.get(symbol, []):
            when = next((d for d in self.days if d >= event.ex_date and d in rows), None)
            if when is not None and when <= day and (previous is None or previous < when):
                hit.append((when, event.ex_date, event))
        hit.sort(key=lambda item: (item[0], item[1]))
        return [event for _, _, event in hit]

    def reference_price(self, symbol: str, day) -> float | None:
        """当天参考价：上一个有行情日的收盘价，按**今天**生效的事件逐个递推。

        只递推今天生效的事件：更早生效的那些已经体现在真实成交价里了，再套一次就把参考价
        算成了未来除权之后的价格（对账撞出来的第二处，同上一条一个毛病——日期上界没查）。
        """
        base = self.last_close(symbol, day, inclusive=False)
        if base is None:
            return None
        previous = self.days[self._index(day) - 1] if self._index(day) else None
        for event in self.effective(symbol, previous, day):
            base = (base - event.cash_per_share) / event.split_ratio
        return base

    def price_window(self, symbol: str, day) -> tuple[float, float, float, float]:
        """（跌停价，涨停价，卖价下限，买价上限）。上市首日不限制。"""
        rule = self.rule
        ref = self.reference_price(symbol, day)
        if ref is None:
            return 0.0, math.inf, 0.0, math.inf
        base = round_price(ref, rule.tick)
        low = min(
            round_price(ref * (1 - rule.limit_pct), rule.tick),
            round_price(base - rule.tick, rule.tick),
        )
        high = max(
            round_price(ref * (1 + rule.limit_pct), rule.tick),
            round_price(base + rule.tick, rule.tick),
        )
        low = max(low, rule.tick)
        sell_floor = low
        if rule.sell_band is not None:
            sell_floor = max(low, round_price(ref * (1 - rule.sell_band), rule.tick))
        buy_cap = min(high, round_price(ref * (1 + rule.price_band), rule.tick))
        return low, high, sell_floor, buy_cap

    # ---- 复权与动量（策略那一半）

    def adjusted(self, symbol: str):
        """向后复权收盘序列：除权除息日（含）及以后的价格按累计因子放大。

        口径与文档一致（`docs/撮合规则.md` 第 2 节「复权因子用同样的递推」、`方案.md`
        「算收益用后复权」）：这是**后复权**，因子从除权日（含）往后累计，除权日之前的价格一个字不改。
        现金分红约定在除权日按除权参考价再投资，所以那天的因子是 `上一收盘价 ÷（上一收盘价 − 每份分红）`；
        份额折算把 1 份变成 `ratio` 份，价格按比例掉下来、份额按比例涨上去，因子得 `× ratio`
        才能把这条价格线接回原来的总收益。多个事件同一天生效时按除权日先后逐个递推，
        每处理一个就把基准价换成它之后的参考价（`(基准 − 分红) ÷ 比例`），不能合并算一次。
        没有行情的那些天不参与（引擎同样只在有行情的根上计因子）。
        """
        closes = self.closes(symbol)
        dates = sorted(closes)
        step = {day: 1.0 for day in dates}
        bases: dict = {}
        for event in sorted(self.events.get(symbol, []), key=lambda item: item.ex_date):
            hit = [d for d in dates if d >= event.ex_date]
            if not hit or hit[0] == dates[0]:
                continue  # 还没有复牌的那根行情，事件尚未生效；首日是上市首日，跳过
            day = hit[0]
            base = bases.get(day, closes[dates[dates.index(day) - 1]])
            if not math.isfinite(base) or base <= 0 or base <= event.cash_per_share:
                continue
            step[day] *= event.split_ratio * base / (base - event.cash_per_share)
            bases[day] = (base - event.cash_per_share) / event.split_ratio
        out = {}
        cumulative = 1.0
        for day in dates:
            cumulative *= step[day]
            out[day] = closes[day] * cumulative
        return out

    def momentum(self, symbol: str, day, lookback: int) -> float | None:
        """过去 lookback 个交易日的复权涨幅：今天 ÷ lookback 个交易日前 − 1。

        起点取「信号日往前第 lookback 根**有行情**的收盘」（停牌的日子不算一根），
        与引擎在 DataView 上的口径一致；当天没有行情时不入选。
        """
        adj = self.adjusted(symbol)
        if day not in adj:
            return None
        seen = [d for d in self.days if d in adj and d <= day]
        if len(seen) < lookback + 1:
            return None
        start, now = seen[-1 - lookback], seen[-1]
        if adj[start] == 0:
            return None
        return adj[now] / adj[start] - 1.0

    def bars_available(self, symbol: str, day) -> int:
        """到 day 为止这只证券有几根行情。"""
        rows = self.bars.get(symbol, {})
        return len([d for d in self.days if d <= day and d in rows])

    def momentum_weights(self, day, lookback: int, top_k: int, min_momentum: float = 0.0):
        """信号日的目标权重：合格里取得分最高的 top_k 只，每只 1/top_k。

        行情不足 lookback + 1 根的跳过（引擎口径一致）；取得分相同的按代码升序取前面的。
        与引擎的 `EtfRotation.target_weights` 一样：**已持有且当天没有行情的品种继续占名额**
        （停牌卖不掉，若仍按 top_k 只满额再买，实际持仓和仓位都会超出设定）。
        """
        frozen = [s for s in self.bars if self.bar(s, day) is None and s in self.held]
        scored = []
        for symbol in self.bars:
            score = self.momentum(symbol, day, lookback)
            if score is None or score <= min_momentum:
                continue
            if self.lookback is not None and self.bars_available(symbol, day) < self.lookback + 1:
                continue
            scored.append((score, symbol))
        scored.sort(key=lambda item: (-item[0], item[1]))
        slots = max(top_k - len(frozen), 0)
        winners = [symbol for _, symbol in scored[:slots]]
        weight = 1.0 / top_k if top_k else 0.0
        out = {symbol: weight for symbol in winners}
        for symbol in frozen:
            out[symbol] = weight
        return out

    # ---- 账户

    def run(self, start, end, initial_cash: float, weights_for, fills_for=None):
        """weights_for(day) 返回目标权重（None 表示这天不是信号日）。逐日推进。

        fills_for(day) 给了就是**实盘模式**（撮合规则.md 第 5 节）：成交不再由本实现模拟，
        而是把外面喂进来的成交按文档顺序记进账。每一项是
        `{"symbol", "side", "quantity", "price", "amount", "fees"}`，金额与费用以喂进来的为准。
        """
        rule = self.rule
        span = [d for d in self.days if start <= d <= end]
        cash = cents(initial_cash)
        units = float(initial_cash)
        positions: dict[str, list] = {}  # symbol -> [shares, sellable, cost]
        pending: list[dict] = []
        receivable: list[list] = []  # [amount, booked_index, symbol]
        records: list[Day] = []
        previous = None

        for day in span:
            # 0) 外部注入的委托（引擎侧对应 account.pending 直接赋值）：先并进挂单列表，
            #    这样第 3 步的除权除息才会把它们一起折算（引擎在 _apply_actions 里读 pending）。
            if self.pending:
                known = {(o["symbol"], o["side"]) for o in pending}
                pending += [o for o in self.pending if (o["symbol"], o["side"]) not in known]
                self.pending = []
            # 1) 新的一天：昨天及以前买入的都可卖
            for state in positions.values():
                state[1] = state[0]
            # 2) 到期分红到账（记账日往回数 dividend_lag 个交易日）
            index = self._index(day)
            due = index - rule.dividend_lag
            for item in list(receivable):
                if item[1] <= due:
                    cash = cents(cash + item[0])
                    receivable.remove(item)
            # 3) 除权除息：先按折算前的份额发分红，再折算份额
            for symbol in sorted(set(positions) | {o["symbol"] for o in pending}):
                for event in self.effective(symbol, previous, day):
                    held = positions.get(symbol, [0, 0, 0.0])
                    if event.cash_per_share > 0 and held[0] > 0:
                        amount = cents(held[0] * event.cash_per_share)
                        if amount:
                            receivable.append([amount, index, symbol])
                    if event.split_ratio != 1.0:
                        state = positions.get(symbol)
                        if state is not None:
                            fully = state[1] == state[0]
                            state[0] = int(math.floor(state[0] * event.split_ratio + 1e-9))
                            state[1] = (
                                state[0]
                                if fully
                                else int(math.floor(state[1] * event.split_ratio + 1e-9))
                            )
                            if state[0] == 0:
                                positions.pop(symbol)
                        for order in pending:
                            if order["symbol"] != symbol:
                                continue
                            order["reference"] /= event.split_ratio
                            if order["close"]:
                                order["quantity"] = positions.get(symbol, [0, 0, 0.0])[0]
                            else:
                                scaled = int(
                                    math.floor(order["quantity"] * event.split_ratio + 1e-9)
                                )
                                order["quantity"] = floor_lot(scaled, rule.lot)
                        pending = [o for o in pending if o["quantity"] > 0]
            day_fills: list[Fill] = []
            deferred: list[str] = []
            # 4) 撮合：先卖后买，同类按代码升序。给了 fills_for 就是实盘模式，这一步不模拟撮合，
            #    改成把导入的成交按第 5 节的顺序记进账；没成交完的部分照样落到第 4 节顺延或放弃。
            remaining: list[dict] = []
            if fills_for is not None:
                cash, receivable, remaining, day_fills, outside = self._book_live(
                    list(fills_for(day) or []), day, cash, receivable, positions, pending
                )
                deferred += [f"unfilled/{order['symbol']}" for order in remaining]
                # 清单外成交：引擎在 `rejected` 里写中文，参考实现这里给同一口径的机器可读码
                # （撮合规则.md 第 5 节末句）。码里带上数量，对账才不是只比"有没有发生"。
                deferred += [f"outside/{symbol}/{side}/{extra}" for symbol, side, extra in outside]
                queue: list[dict] = []
            else:
                queue = pending
            for order in sorted(queue, key=lambda o: (o["side"] != SELL, o["symbol"])):
                row = self.bar(order["symbol"], day)
                if row is None:
                    deferred.append(f"no_bar/{order['symbol']}")
                    remaining.append(order)
                    continue
                low, high, sell_floor, buy_cap = self.price_window(order["symbol"], day)
                open_price = float(row[0])
                if order["side"] == BUY:
                    if open_price >= high - 1e-9:
                        deferred.append(f"limit_up/{order['symbol']}")
                        remaining.append(order)
                        continue
                    if open_price > buy_cap + 1e-9:
                        deferred.append(f"above_cap/{order['symbol']}")
                        remaining.append(order)
                        continue
                else:
                    if open_price <= low + 1e-9:
                        deferred.append(f"limit_down/{order['symbol']}")
                        remaining.append(order)
                        continue
                    if open_price < sell_floor - 1e-9:
                        deferred.append(f"below_floor/{order['symbol']}")
                        remaining.append(order)
                        continue
                if order["side"] == BUY:
                    price = min(
                        round_price(open_price * (1 + rule.slippage_rate), rule.tick, "up"), buy_cap
                    )
                else:
                    price = max(
                        round_price(open_price * (1 - rule.slippage_rate), rule.tick, "down"),
                        sell_floor,
                    )
                state = positions.setdefault(order["symbol"], [0, 0, 0.0])
                cap = float(row[4]) * rule.max_participation
                if order["side"] == SELL:
                    # 引擎的可卖数量在成交之后被抬成剩余持仓（`account.apply_fill` 只把 sellable
                    # 减去成交量、而 shares 减得更多），于是同一只证券当天可以再卖一笔。
                    # 文档第 3 节只写了「卖出不超过可卖数量」，没规定当天第二笔怎么处理；以引擎为准。
                    sellable = state[1] if order["close"] else min(order["quantity"], state[1])
                    whole = order["close"] and sellable == state[0]
                    wanted = sellable
                    quantity = (
                        wanted if whole and wanted <= cap else floor_lot(min(wanted, cap), rule.lot)
                    )
                else:
                    within = floor_lot(min(order["quantity"], cap), rule.lot)
                    quantity = self._affordable(cash, price, within)
                if quantity <= 0:
                    deferred.append(f"zero/{order['symbol']}")
                    remaining.append(order)
                    continue
                amount = cents(quantity * price)
                fee = cents(self._fee_total(order["side"], amount))
                if order["side"] == BUY:
                    cost = cents(amount + fee)
                    cash = cents(cash - cost)
                    state[0] += quantity
                    state[2] = cents(state[2] + cost)
                    if order["symbol"] in self.t0:
                        state[1] += quantity
                else:
                    if quantity > sellable:
                        raise AssertionError(
                            f"{day} 卖出 {order['symbol']} {quantity} 份，可卖只有 {sellable}"
                        )
                    state[2] = cents(state[2] * (1 - quantity / state[0]))
                    state[0] -= quantity
                    state[1] = state[0]  # 引擎的口径：卖出之后可卖数量跟着剩余持仓走
                    cash = cents(cash + amount - fee)
                    if state[0] == 0:
                        positions.pop(order["symbol"])
                day_fills.append(
                    Fill(f"{day:%Y-%m-%d}", order["symbol"], order["side"], quantity, price,
                         amount, fee)
                )  # fmt: skip
                left = order["quantity"] - quantity
                if left > 0:
                    clone = dict(order)
                    clone["quantity"] = left
                    remaining.append(clone)
            # 5) 没买完的买单：剩余金额太小或现金连一手都买不起（且没有卖单在等）就放弃。
            #    顺序对齐引擎 `_step`：第 6 步撮合 → 第 7 步清理买单 → 第 8 步估值 → 第 9 步信号日。
            #    判断用的总资产是这一步自己现算的（引擎 `_prune_buys` 里再调一次 equity）。
            total_now = self._equity(cash, receivable, positions, day)
            waiting_sells = any(o["side"] == SELL for o in remaining)
            kept: list[dict] = []
            for order in remaining:
                price = self.last_close(order["symbol"], day) or order["reference"]
                too_small = order["quantity"] * price < rule.min_carry_fraction * total_now
                unaffordable = not waiting_sells and self._affordable(cash, price, rule.lot) == 0
                if order["side"] == BUY and (too_small or unaffordable):
                    deferred.append(f"giveup/{order['symbol']}")
                    continue
                kept.append(order)
            pending = kept
            # 6) 收盘估值。引擎第 9 步换算委托用的 equity 就是第 8 步这一个数
            #    （`_step` 里 `equity, stale = self.equity(...)` 同时喂给 DayRecord 和
            #     make_orders；`_prune_buys` 内部另算的那次只用于判断尾单）。
            equity = self._equity(cash, receivable, positions, day)
            record = Day(
                date=f"{day:%Y-%m-%d}",
                cash=cash,
                equity=equity,
                nav=equity / units,
                units=units,
                receivable=cents(sum(item[0] for item in receivable)),
                positions={s: state[0] for s, state in sorted(positions.items())},
                cost={s: state[2] for s, state in sorted(positions.items())},
                fills=day_fills,
                deferred=deferred,
            )
            # 7) 信号日：按收盘权重下单，第二天开盘执行
            self.held = set(positions)
            weights = weights_for(day)
            if weights is not None:
                record.signal = {s: round(w, 6) for s, w in sorted(weights.items()) if w > 0}
                pending = self._orders(positions, pending, cash, receivable, equity, weights, day)
            else:
                # 引擎在非信号日既不碰挂起的委托（顺延的委托原样留着），也不写 signal 字段。
                # 参考实现过去把 signal 留成 {}，那是把「没有信号」和「信号是全现金」
                # 混成了一个值——已按引擎口径改成 None。
                record.signal = None
            self.pending = pending
            records.append(record)
            previous = day
        return records

    def _book_live(self, fills, day, cash, receivable, positions, pending):
        """实盘记账（撮合规则.md 第 5 节）：数量、价格、金额、费用都以导入的成交为准。

        顺序按文档那句话来：先每笔卖出里**当时可卖**的部分，再买入，最后记卖出剩下的部分。
        一笔成交分两段记时，金额与费用按数量拆、后一段取余数，两段合计与导入的那一个数分毫不差。
        真实的买入缺的钱不超过应收分红时，说明那笔钱在券商那边已经到了：按记账先后把应收整笔
        提前转入现金（撮合规则.md 第 5 节「分红先到的情况」）。记完之后回到第 4 节：
        没成交完的委托该顺延顺延、该放弃放弃，超出现象（清单外多出来的成交）单独记一条。

        第五个返回值 `outside` 就是"超出现象"那一条：核销完所有挂单之后仍然多出来的
        `(标的, 方向, 份数)`。引擎在 `rejected` 里用中文写同一件事
        （`simulator.py` 那句「计划外的成交（不在调仓清单里，或数量超出）」），
        第 9 轮时这一支只有引擎单边断言、没有参与对账（矩阵 §8.7 第 7 条），本轮补上。
        """

        def book(fill: dict, quantity: int, already: int) -> None:
            nonlocal cash
            if quantity == fill["quantity"]:
                amount, fees = cents(fill["amount"]), cents(fill["fees"])
            else:

                def share(value: float) -> float:
                    first = cents(value * (already or quantity) / fill["quantity"])
                    return cents(value - first) if already else first

                amount, fees = share(fill["amount"]), share(fill["fees"])
            held = positions.setdefault(fill["symbol"], [0, 0, 0.0])
            if fill["side"] == BUY:
                cost = cents(amount + fees)
                if cost > cash + 1e-6:
                    raise AssertionError(
                        f"{day} 买入 {fill['symbol']} 要用 {cost:.2f}，现金只有 {cash:.2f}"
                    )
                cash = cents(cash - cost)
                held[0] += quantity
                held[2] = cents(held[2] + cost)
                if fill["symbol"] in self.t0:
                    held[1] += quantity
            else:
                if quantity > held[1] or quantity > held[0]:
                    raise AssertionError(
                        f"{day} 卖出 {fill['symbol']} {quantity} 份，可卖只有 {held[1]}"
                    )
                held[2] = cents(held[2] * (1 - quantity / held[0]))
                held[0] -= quantity
                held[1] -= quantity
                cash = cents(cash + amount - fees)

        def pull_forward(shortfall: float) -> None:
            """应收整笔提前转入现金：合计不够补缺口时一笔都不动（文档第 5 节）。"""
            nonlocal cash, receivable
            total = cents(sum(item[0] for item in receivable))
            if shortfall <= 0 or shortfall > total + 1e-6:
                return
            waiting = sorted(receivable, key=lambda item: (item[1], item[2]))
            taken = 0.0
            while waiting and taken < shortfall - 1e-6:
                taken = cents(taken + waiting.pop(0)[0])
            receivable = waiting
            cash = cents(cash + taken)

        sells = sorted((f for f in fills if f["side"] == SELL), key=lambda f: f["symbol"])
        buys = sorted((f for f in fills if f["side"] == BUY), key=lambda f: f["symbol"])
        later: list[tuple[dict, int]] = []
        for fill in sells:
            now = min(fill["quantity"], positions.get(fill["symbol"], [0, 0, 0.0])[1])
            if now > 0:
                book(fill, now, 0)
            if now < fill["quantity"]:
                later.append((fill, now))
        for fill in buys:
            pull_forward(cents(fill["amount"] + fill["fees"] - cash))
            book(fill, fill["quantity"], 0)
        for fill, done in later:
            book(fill, fill["quantity"] - done, done)
        for symbol in [s for s, state in positions.items() if state[0] == 0]:
            positions.pop(symbol)

        done: dict[tuple[str, str], int] = {}
        for fill in [*sells, *buys]:
            key = (fill["symbol"], fill["side"])
            done[key] = done.get(key, 0) + fill["quantity"]
        remaining: list[dict] = []
        for order in pending:
            key = (order["symbol"], order["side"])
            filled = min(done.get(key, 0), order["quantity"])
            done[key] = done.get(key, 0) - filled
            held = positions.get(order["symbol"], [0, 0, 0.0])[0]
            if order["side"] == SELL and order["close"]:
                left = held  # 清仓单卖的是全部持仓，剩下的就是还没卖掉的那部分
            else:
                left = order["quantity"] - filled
                if order["side"] == SELL:
                    left = min(left, held)
            if left > 0:
                clone = dict(order)
                clone["quantity"] = left
                remaining.append(clone)
        booked = [
            Fill(
                f"{day:%Y-%m-%d}",
                fill["symbol"],
                fill["side"],
                fill["quantity"],
                float(fill["price"]),
                cents(fill["amount"]),
                cents(fill["fees"]),
            )  # fmt: skip
            for fill in [*sells, *buys]
        ]
        # 核销完所有挂单之后还剩下的份数 = 清单外的成交（第 5 节末句"超出现象"）
        outside = [
            (symbol, side, extra) for (symbol, side), extra in sorted(done.items()) if extra > 0
        ]
        return cash, receivable, remaining, booked, outside

    def _orders(self, positions, pending, cash, receivable, equity, weights, day):
        """把目标权重换算成委托。当天没有行情的持仓原样留着，它的委托继续挂。

        新信号日：旧的挂单一律被取代（文档第 4 节末句），只有「当天没有行情的持仓」的旧委托保留。
        非信号日：引擎不碰 account.pending，顺延的委托原样留着——所以这里也照做。
        """
        if weights is None:
            return list(pending)
        rule = self.rule
        investable = equity * (1 - rule.cash_buffer)
        out: list[dict] = []
        for symbol in sorted(set(weights) | set(positions)):
            weight = weights.get(symbol, 0.0)
            held = positions.get(symbol, [0, 0, 0.0])[0]
            row = self.bar(symbol, day)
            if row is None:
                out += [o for o in pending if o["symbol"] == symbol]
                continue
            close = float(row[3])
            if weight <= 0:
                if held > 0:
                    out.append(
                        {
                            "symbol": symbol,
                            "side": SELL,
                            "quantity": held,
                            "close": True,
                            "reference": close,
                        }
                    )
                continue
            if held > 0 and abs(held * close / equity - weight) < rule.rebalance_band:
                continue
            target = floor_lot(investable * weight / close, rule.lot)
            if target == 0:
                target = min(held, rule.lot)
            quantity = floor_lot(abs(target - held), rule.lot)
            if quantity > 0:
                out.append(
                    {
                        "symbol": symbol,
                        "side": BUY if target > held else SELL,
                        "quantity": quantity,
                        "close": False,
                        "reference": close,
                    }
                )
        return out

    def _equity(self, cash, receivable, positions, day) -> float:
        """总资产 = 现金 + 应收 + Σ 份额 × 收盘价；当天没有行情就按上一个收盘价估。"""
        total = cents(cash) + cents(sum(item[0] for item in receivable))
        for symbol, state in sorted(positions.items()):
            row = self.bar(symbol, day)
            close = float(row[3]) if row is not None else self.last_close(symbol, day)
            if close is None:
                raise AssertionError(f"{symbol} 在 {day} 及以前没有行情，无法估值")
            total += state[0] * close
        return round(total, 4)

    def _fee_total(self, side: str, amount: float) -> float:
        return fee_total(self.rule, side, amount)

    def _affordable(self, cash: float, price: float, wanted: int) -> int:
        """现金够买多少整手：不超过 wanted，按整手递减，直到「成交金额 + 费用 ≤ 现金」。

        一手都买不起就是 0 份，**不许**买零头：文档第 3 节写得很清楚
        （`docs/撮合规则.md`「买入必须是整手（100 份）。再按现金逐手减少，直到…」），
        引擎 `rules.affordable_quantity` 也是这么返回 0 的。文档第 6 节的「留一手」讲的是
        **下单数量**怎么定，不是成交时允许零股；参考实现原来在这里另开了一条「花光现金买零头」
        的路，是它自己读错了规则，对账第一次把它撞了出来。
        """
        rule = self.rule
        quantity = min(floor_lot(wanted, rule.lot), floor_lot(cash / price, rule.lot))
        while quantity > 0:
            amount = cents(quantity * price)
            if amount + self._fee_total(BUY, amount) <= cash + 1e-9:
                return quantity
            quantity -= rule.lot
        return 0

    def _index(self, day) -> int:
        return self.days.index(day)


def bars_from_frame(frame):
    """DataFrame（索引为交易日，列 open/high/low/close/volume）→ 参考实现用的 dict。"""
    import pandas as pd

    out = {}
    for day, row in frame.iterrows():
        out[pd.Timestamp(day)] = (
            float(row["open"]),
            float(row["high"]),
            float(row["low"]),
            float(row["close"]),
            float(row["volume"]),
        )
    return out


def bars_without(bars, day):
    """把某天去掉，造一个停牌日。"""
    out = {symbol: dict(rows) for symbol, rows in bars.items()}
    for rows in out.values():
        rows.pop(day, None)
    return out
