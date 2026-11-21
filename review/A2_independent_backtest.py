"""评审 A2：只按 docs/撮合规则.md（第二版）独立重写的逐日撮合，并与项目引擎逐笔核对。

独立性与经过（按时间先后）
1. 第一部分（Indep 类）是在没有读 simulator.py / account.py / rules.py / runner.py 的情况下，只按规则文字
   写出来的。规则文字没有说清的地方用 Reading 里的开关表示，默认值（V0）就是我第一次的理解，
   第一次对比用的就是这些默认值。
2. 第一次对比之后才读了引擎源码，然后做了三件事，都不改变 V0 的撮合逻辑：
   (a) 对比脚本改为逐日调用 Simulator.step，以便拿到每天收盘后真正挂着的委托（DayRecord.orders 只在
       信号日有值）；(b) Reading 增加了几个开关，用来表达引擎的做法；(c) 增加合成行情的定点场景和
       随机场景，去触发真实行情里没有出现的分支。
3. 评审进行到一半，被核对的对象变了两次（都不是我改的，我没有动过 src/ 和 docs/）：
   - 2026-11-22 00:43 至 00:52，引擎源码被改了一批。改动前的版本下文叫「快照 A」，改动后的叫「快照 B」。
     快照 A 的全部对比结果另存在 review/A2_results_snapshotA.json。
   - 01:02，docs/撮合规则.md 从第二版换成了第三版（卖出不设限价；多事件逐个递推；清仓单数量跟着持仓走）。
   本脚本现在同时核对两组：引擎默认配置 对 第三版文字（V3），引擎 SimConfig(sell_band=0.02) 对 第二版文字（V0）。
   每次运行都会把被核对文件的摘要写进结果。

数据
- 真实行情与除权除息只通过 MarketData.load(universe, until=2023-12-29) 读入，之后只用它的原始表
  （market.bars、market.action_frames）和交易日历；生效日、参考价、涨跌停、限价都在这里自己算。
- 封存期：回测区间 2014-01-02 至 2023-12-29，脚本里有断言。
- 合成场景的价格是编的或随机生成的，只借用 2014-10 至 2015-06 的交易日历，不读任何真实行情。
- 策略不是核对对象，直接复用 EtfRotation.target_weights。

运行（全部，约 15 分钟）：
    cd /d/workspace/claude/quant && PYTHONUTF8=1 .venv/Scripts/python.exe review/A2_independent_backtest.py
也可以只跑一部分：在命令后面加 real、grid、targeted、fuzz 中的一个或几个。
"""

from __future__ import annotations

import bisect
import json
import math
import random
import sys
from collections import Counter
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant.config import load_costs, load_universe  # noqa: E402
from quant.market import MarketData  # noqa: E402
from quant.strategy.etf_rotation import EtfRotation  # noqa: E402

START = pd.Timestamp("2014-01-02")
END = pd.Timestamp("2023-12-29")  # 封存期之前的最后一个交易日，任何计算都不越过它
INITIAL_CASH = 20000.0
PARAM_SETS = [(20, 2), (60, 1), (120, 2)]

D = Decimal
TICK = D("0.001")
CENT = D("0.01")
LOT = 100


def dec(x: object) -> Decimal:
    """浮点数按它的最短十进制写法转成 Decimal（2.175 -> Decimal('2.175')）。"""
    return D(repr(float(x)))


def round_tick(x: Decimal) -> Decimal:
    return x.quantize(TICK, rounding=ROUND_HALF_UP)


def ceil_tick(x: Decimal) -> Decimal:
    return x.quantize(TICK, rounding=ROUND_CEILING)


def floor_tick(x: Decimal) -> Decimal:
    return x.quantize(TICK, rounding=ROUND_FLOOR)


def round_cent(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def floor_lot(x: Decimal | int) -> int:
    return int(D(x) // LOT) * LOT


# ==================================================================== 第一部分：独立实现


@dataclass(frozen=True)
class Reading:
    """规则文字没有说死的地方。默认值是我读完规则后、看到引擎结果之前的理解（V0）。"""

    # 「第 7 个交易日转入现金」：生效日之后第 7 个交易日（生效日算第 0 天）= 7；生效日算第 1 天 = 6
    dividend_lag: int = 7
    # 第 4 节第 2 条「现金按收盘价连一手也买不起」：是否把最低佣金算进去
    one_lot_includes_fee: bool = True
    # 信号日：差额不是整手时买单是否在下单时就向下取整到整手
    signal_buy_floor_lot: bool = True
    # 目标权重 > 0、目标数量不足一手、但已经持有且偏离超过阈值：
    # "keep" = 字面理解（不下单）；"sell_lots" = 按差额卖出整手（读源码后加的，引擎的做法）
    below_lot_held: str = "keep"
    # 份额折算时清仓单的数量是否同比例折算（规则文字说「挂着的委托数量同比例折算」；
    # False 是引擎快照 A 的做法，读源码后加的开关）
    split_scales_clear_orders: bool = True
    # 同一天有多个事件生效时的参考价："sequential" = 按除权日先后逐个套公式；
    # "sum_product" =（收盘价 − 分红之和）÷ 比例之积（引擎快照 A 的做法，读源码后加的）
    multi_event_ref: str = "sequential"
    # 目标数量取整到整手之前加的容差（份）。V0 用精确的十进制运算、不加容差；引擎用浮点数并在
    # 「数量 ÷ 100」上加 1e-9。只有权重不能用有限小数表示（例如 1/3）时两者才会不同（读源码后加的）
    lot_tolerance: Decimal = D(0)
    # 卖单是否受 2% 限价约束（规则文字第 3 节：是）。False 是引擎快照 B 默认配置的做法：
    # 卖单只在开盘跌停时顺延，成交价只以跌停价托底（快照 B 出现后加的开关）
    sell_band: bool = True
    # ---- 下面三项不是歧义，是故意写错的「对照读法」，只用来检验对比本身有没有分辨力
    abandon_price: str = "close"  # "open"：放弃条件改用当天开盘价
    abandon_equity: str = "close"  # "prev_close"：放弃条件改用上一交易日收盘后的总资产
    ignore_t0_from: bool = False  # True：跨境 ETF 一直按当天可卖（第一版的做法）


V0 = Reading()
# 引擎快照 A（2026-11-22 00:43 之前）的做法
ENGINE_A = Reading(
    one_lot_includes_fee=False,
    signal_buy_floor_lot=False,
    below_lot_held="sell_lots",
    split_scales_clear_orders=False,
    multi_event_ref="sum_product",
    lot_tolerance=D("0.0000001"),
)
# 引擎快照 B：SimConfig(sell_band=0.02) 时的做法，以及默认配置（sell_band=None）时的做法
ENGINE_B_BAND = Reading(
    one_lot_includes_fee=False,
    signal_buy_floor_lot=False,
    below_lot_held="sell_lots",
    lot_tolerance=D("0.0000001"),
)
ENGINE_B = replace(ENGINE_B_BAND, sell_band=False)
# 规则文字在评审期间也改了一次：2026-11-22 01:02 起 docs/撮合规则.md 是第三版，卖出不再设限价，
# 并写明了多事件逐个递推、清仓单数量跟着持仓走（这两条与 V0 原本的读法相同）。
# 所以第三版文字的读法 = V0 去掉卖出限价。V0 本身保持不动，仍是我对第二版文字的第一次理解。
V3 = replace(V0, sell_band=False)


def doc_reading(base: Reading) -> Reading:
    """与某个引擎配置对应的规则文字：卖单不设限价的配置对第三版，设限价的对第二版。"""
    return V0 if base.sell_band else V3


def doc_name(base: Reading) -> str:
    return "第二版文字(V0)" if base.sell_band else "第三版文字(V3)"


FLAG_LABELS = {
    "sell_band": "卖单受 2% 限价约束",
    "one_lot_includes_fee": "「买不起一手」含最低佣金",
    "signal_buy_floor_lot": "买单下单时取整到整手",
    "below_lot_held": "目标不足一手且已持有时不下单",
    "split_scales_clear_orders": "清仓单数量随折算调整",
    "multi_event_ref": "多事件参考价逐个套公式",
    "lot_tolerance": "目标数量不加浮点容差",
}


def single_flag_variants(base: Reading, doc: Reading) -> dict[str, Reading]:
    """逐项归因用：在引擎读法的基础上，只把一项换回规则文字的读法。"""
    return {
        f"仅「{label}」按规则文字": replace(base, **{flag: getattr(doc, flag)})
        for flag, label in FLAG_LABELS.items()
        if getattr(base, flag) != getattr(doc, flag)
    }


def mutants(base: Reading) -> dict[str, Reading]:
    """故意写错的对照读法：把规则里某一条换成别的写法，看对比能不能发现。"""
    out = {
        "对照：分红第6个交易日到账": replace(base, dividend_lag=6),
        "对照：放弃条件用开盘价": replace(base, abandon_price="open"),
        "对照：放弃条件用上一日收盘后的总资产": replace(base, abandon_equity="prev_close"),
        "对照：跨境ETF一直按当天可卖": replace(base, ignore_t0_from=True),
    }
    if base.split_scales_clear_orders:
        out["对照：清仓单数量不随折算调整（快照A）"] = replace(base, split_scales_clear_orders=False)
    if base.multi_event_ref == "sequential":
        out["对照：多事件参考价用和与积（快照A）"] = replace(base, multi_event_ref="sum_product")
    return out


@dataclass(frozen=True)
class Params:
    cash_buffer: Decimal = D("0.01")
    rebalance_band: Decimal = D("0.05")
    price_band: Decimal = D("0.02")
    abandon_ratio: Decimal = D("0.05")


class Indep:
    """按规则文字逐日推进的账户 + 撮合。金额、价格全部用 Decimal。"""

    def __init__(self, market, universe, costs, strategy, start, end, initial_cash, reading=None):
        assert end <= END, "封存期不能碰"
        assert market.until is not None and market.until <= END, "行情必须截到 2023-12-29"
        self.market = market
        self.universe = universe
        self.strategy = strategy
        self.reading = reading or V0
        self.p = Params()
        fund = costs.fees["fund"]
        self.commission_rate = dec(fund.commission_rate)
        self.commission_min = dec(fund.commission_min)
        assert fund.stamp_duty_rate == 0 and fund.transfer_fee_rate == 0
        self.slippage = dec(costs.slippage_rate)
        self.max_part = dec(costs.max_participation)

        self.all_days = [d for d in market.trading_days]
        self.day_index = {d: i for i, d in enumerate(self.all_days)}
        self.days = [d for d in self.all_days if start <= d <= end]

        # 行情：每只证券自己的日期列表和逐日数据（Decimal）
        self.dates: dict[str, list[pd.Timestamp]] = {}
        self.rows: dict[str, dict[pd.Timestamp, tuple]] = {}
        self.closes: dict[str, list[Decimal]] = {}
        self.eff: dict[str, dict[pd.Timestamp, list[tuple]]] = {}
        for s in universe.symbols:
            frame = market.bars.get(s)
            if frame is None:
                continue
            frame = frame.sort_index()
            assert frame.index.max() <= END
            self.dates[s] = list(frame.index)
            rows = {}
            closes = []
            for day, o, h, lo, c, v in zip(
                frame.index, frame["open"], frame["high"], frame["low"], frame["close"], frame["volume"]
            ):
                vol = D(0) if (v is None or (isinstance(v, float) and math.isnan(v))) else dec(v)
                assert not math.isnan(float(o)) and not math.isnan(float(c)), (s, day)
                rows[day] = (dec(o), dec(h), dec(lo), dec(c), vol)
                closes.append(dec(c))
            self.rows[s] = rows
            self.closes[s] = closes
            # 生效日 = 除权日当天或之后第一个有行情的交易日；自己算，不用 MarketData.effective_date
            acts = market.action_frames.get(s)
            by_day: dict[pd.Timestamp, list[tuple]] = {}
            if acts is not None and len(acts):
                acts = acts.sort_values("ex_date")
                assert acts["ex_date"].max() <= END
                for ex, cps, ratio in zip(acts["ex_date"], acts["cash_per_share"], acts["split_ratio"]):
                    ex = pd.Timestamp(ex)
                    pos = bisect.bisect_left(self.dates[s], ex)
                    if pos >= len(self.dates[s]):
                        continue  # 还没有等到行情
                    by_day.setdefault(self.dates[s][pos], []).append((ex, dec(cps), dec(ratio)))
            self.eff[s] = by_day

        self.initial = dec(initial_cash)
        self.cash = dec(initial_cash)
        self.shares: dict[str, int] = {}
        self.locked: dict[str, int] = {}  # 当天买入、当天不可卖的份额
        self.receivables: list[dict] = []
        self.orders: list[dict] = []  # {"symbol","side","qty","clear"}
        self.fills: list[dict] = []
        self.events: list[dict] = []
        self.records: list[dict] = []

    # ---------------------------------------------------------------- 行情

    def bar(self, s, day):
        return self.rows[s].get(day)

    def last_close(self, s, day, inclusive=True):
        dates = self.dates[s]
        pos = bisect.bisect_right(dates, day) if inclusive else bisect.bisect_left(dates, day)
        return self.closes[s][pos - 1] if pos > 0 else None

    def ref_price(self, s, day):
        """参考价：上一个有行情的交易日的收盘价；今天有事件生效时为（收盘价 − 每份分红）÷ 折算比例。"""
        ref = self.last_close(s, day, inclusive=False)
        if ref is None:
            return None
        events = self.eff[s].get(day, [])
        if self.reading.multi_event_ref == "sequential":
            for _ex, cps, ratio in events:
                ref = (ref - cps) / ratio
        elif events:
            cash, product = D(0), D(1)
            for _ex, cps, ratio in events:
                cash += cps
                product *= ratio
            ref = (ref - cash) / product
        return ref

    def prices(self, s, day):
        """(参考价, 涨停价, 跌停价, 买入限价, 卖出限价)；上市首日没有参考价，全部为 None。

        卖出限价在「卖单不受限价约束」的读法下为 None。
        """
        ref = self.ref_price(s, day)
        if ref is None:
            return None, None, None, None, None
        pct = dec(self.universe.instruments[s].limit_pct(day.date()))
        up = round_tick(ref * (1 + pct))
        down = round_tick(ref * (1 - pct))
        if up - ref < TICK:
            up = ref + TICK
        if ref - down < TICK:
            down = ref - TICK
        buy_limit = round_tick(ref * (1 + self.p.price_band))
        sell_limit = round_tick(ref * (1 - self.p.price_band)) if self.reading.sell_band else None
        return ref, up, down, buy_limit, sell_limit

    def fee(self, amount: Decimal) -> Decimal:
        return round_cent(max(amount * self.commission_rate, self.commission_min))

    def equity(self, day) -> Decimal:
        total = self.cash + sum((r["amount"] for r in self.receivables), D(0))
        for s, q in self.shares.items():
            total += q * self.last_close(s, day)
        return total

    def log(self, day, kind, symbol="", **detail):
        self.events.append({"date": day, "kind": kind, "symbol": symbol, **detail})

    # ---------------------------------------------------------------- 一个交易日

    def step(self, day):
        di = self.day_index[day]
        fills_before = len(self.fills)
        # 1. 解除 T+1
        self.locked = {}
        # 2. 资金进出、现金修正：回测里没有
        # 3. 到期的应收分红到账
        waiting = []
        for r in self.receivables:
            if r["due_index"] <= di:
                self.cash += r["amount"]
                self.log(day, "dividend_paid", r["symbol"], amount=r["amount"])
            else:
                waiting.append(r)
        self.receivables = waiting
        # 4. 今天生效的除权除息：先现金分红，再份额折算
        for s in sorted(self.eff):
            for ex, cps, ratio in self.eff[s].get(day, []):
                q = self.shares.get(s, 0)
                if cps != 0 and q > 0:
                    amount = round_cent(q * cps)
                    self.receivables.append(
                        {"symbol": s, "amount": amount, "due_index": di + self.reading.dividend_lag, "from": day}
                    )
                    self.log(day, "dividend_receivable", s, amount=amount, shares=q, ex_date=ex, per_share=cps,
                             delayed=ex != day)  # fmt: skip
                if ratio != 1:
                    if q > 0:
                        new_q = int((q * ratio).to_integral_value(rounding=ROUND_FLOOR))
                        self.log(day, "split_position", s, before=q, after=new_q, ratio=ratio, ex_date=ex,
                                 delayed=ex != day)  # fmt: skip
                        if new_q > 0:
                            self.shares[s] = new_q
                        else:
                            del self.shares[s]
                    kept = []
                    for o in self.orders:
                        if o["symbol"] != s:
                            kept.append(o)
                            continue
                        clearing = o["side"] == "sell" and o["clear"]
                        if clearing and not self.reading.split_scales_clear_orders:
                            self.log(day, "split_order", s, side=o["side"], before=o["qty"], after=o["qty"], clear=True)
                            kept.append(o)
                            continue
                        scaled = int((o["qty"] * ratio).to_integral_value(rounding=ROUND_FLOOR))
                        if not clearing:
                            scaled = floor_lot(scaled)
                        self.log(day, "split_order", s, side=o["side"], before=o["qty"], after=scaled, clear=o["clear"])
                        if scaled > 0:
                            kept.append({**o, "qty": scaled})
                    self.orders = kept
        # 5. 执行委托：卖单先于买单，同方向按代码排序
        carried_sells, unfilled_buys = [], []
        ordered = sorted((o for o in self.orders if o["side"] == "sell"), key=lambda o: o["symbol"]) + sorted(
            (o for o in self.orders if o["side"] == "buy"), key=lambda o: o["symbol"]
        )
        for o in ordered:
            s, side = o["symbol"], o["side"]
            row = self.bar(s, day)
            if row is None:
                self.log(day, "deferred", s, side=side, reason="no_bar", qty=o["qty"])
                (carried_sells if side == "sell" else unfilled_buys).append(o)
                continue
            open_, _high, _low, _close, volume = row
            ref, up, down, buy_limit, sell_limit = self.prices(s, day)
            cap = volume * self.max_part
            if side == "sell":
                below_band = sell_limit is not None and open_ < sell_limit
                if ref is not None and (below_band or open_ <= down):
                    reason = "limit_down" if open_ <= down else "below_price_band"
                    self.log(day, "deferred", s, side=side, reason=reason, qty=o["qty"], open=open_, limit=sell_limit)
                    carried_sells.append(o)
                    continue
                raw_price = floor_tick(open_ * (1 - self.slippage))
                price = raw_price
                if ref is not None:
                    price = max(price, down) if sell_limit is None else max(price, sell_limit, down)
                held = self.shares.get(s, 0)
                sellable = held - self.locked.get(s, 0)
                if o["clear"]:
                    want = sellable
                    q = want if want <= cap else floor_lot(cap)
                else:
                    want = min(o["qty"], sellable)
                    q = floor_lot(min(D(want), cap))
                if q > 0:
                    amount = round_cent(q * price)
                    fee = self.fee(amount)
                    self.cash += amount - fee
                    left = held - q
                    if left > 0:
                        self.shares[s] = left
                    else:
                        del self.shares[s]
                    self.fills.append(
                        {"date": day, "symbol": s, "side": "sell", "quantity": q, "price": price,
                         "amount": amount, "fee": fee}
                    )  # fmt: skip
                    if q % LOT:
                        self.log(day, "odd_lot_sell", s, qty=q)
                    if price != raw_price:
                        self.log(day, "sell_price_clamped", s, price=price, open=open_)
                if q == 0:
                    # 一份都没卖出（成交量为 0 等）：委托原样顺延。V0 下清仓单的数量恒等于持仓，
                    # 与「数量 = 剩余持仓」的写法结果相同；这样写是为了让「清仓单数量不随折算调整」
                    # 这一读法也能原样表达（读源码后改的写法，不改变 V0 的行为）
                    self.log(day, "sell_carried", s, remaining=o["qty"], filled=0, clear=o["clear"])
                    carried_sells.append(o)
                    continue
                remaining = (held - q) if o["clear"] else (o["qty"] - q)
                if remaining > 0:
                    self.log(day, "sell_carried", s, remaining=remaining, filled=q, clear=o["clear"])
                    carried_sells.append({**o, "qty": remaining})
            else:
                if ref is not None and (open_ > buy_limit or open_ >= up):
                    reason = "limit_up" if open_ >= up else "above_price_band"
                    self.log(day, "deferred", s, side=side, reason=reason, qty=o["qty"], open=open_, limit=buy_limit)
                    unfilled_buys.append(o)
                    continue
                raw_price = ceil_tick(open_ * (1 + self.slippage))
                price = raw_price
                if ref is not None:
                    price = min(price, buy_limit, up)
                if price != raw_price:
                    self.log(day, "buy_price_clamped", s, price=price, open=open_)
                q = min(floor_lot(o["qty"]), floor_lot(cap))
                if q < floor_lot(o["qty"]):
                    self.log(day, "buy_volume_capped", s, qty=q)
                amount = fee = D(0)
                while q > 0:
                    amount = round_cent(q * price)
                    fee = self.fee(amount)
                    if amount + fee <= self.cash:
                        break
                    q -= LOT
                if q > 0:
                    self.cash -= amount + fee
                    self.shares[s] = self.shares.get(s, 0) + q
                    instrument = self.universe.instruments[s]
                    same_day = instrument.t0 if self.reading.ignore_t0_from else instrument.same_day_sellable(day.date())
                    if not same_day:
                        self.locked[s] = self.locked.get(s, 0) + q
                    self.fills.append(
                        {"date": day, "symbol": s, "side": "buy", "quantity": q, "price": price,
                         "amount": amount, "fee": fee}
                    )  # fmt: skip
                remaining = o["qty"] - q
                if remaining > 0:
                    unfilled_buys.append({**o, "qty": remaining})
        # 6. 清理没有成交完的买单：收盘后，用收盘价和收盘后的总资产逐笔判断
        equity = self.equity(day)
        judge_equity = equity
        if self.reading.abandon_equity == "prev_close" and self.records:
            judge_equity = self.records[-1]["equity"]
        carried_buys = []
        for o in unfilled_buys:
            s = o["symbol"]
            close = self.last_close(s, day)
            if self.reading.abandon_price == "open" and self.bar(s, day) is not None:
                close = self.bar(s, day)[0]
            bare_lot = LOT * close
            with_fee = bare_lot + self.fee(round_cent(bare_lot))
            one_lot = with_fee if self.reading.one_lot_includes_fee else bare_lot
            if o["qty"] * close < self.p.abandon_ratio * judge_equity:
                self.log(day, "abandoned", s, reason="small_remainder", qty=o["qty"], close=close)
            elif not carried_sells and self.cash < one_lot:
                self.log(day, "abandoned", s, reason="no_cash_no_sells", qty=o["qty"], close=close)
            else:
                if not carried_sells and bare_lot <= self.cash < with_fee:
                    self.log(day, "one_lot_fee_boundary", s, cash=self.cash, close=close)
                self.log(day, "buy_carried", s, qty=o["qty"])
                carried_buys.append(o)
        self.orders = carried_sells + carried_buys
        # 7. 估值（equity 已在上面按收盘价算过，执行之后现金和持仓没有再变）
        # 8. 信号
        if self.strategy.is_signal_day(day):
            self.signal(day, equity)
        receivable = sum((r["amount"] for r in self.receivables), D(0))
        self.records.append(
            {
                "date": day,
                "cash": self.cash,
                "receivable": receivable,
                "equity": equity,
                "nav": equity / self.initial,
                "positions": dict(sorted(self.shares.items())),
                "sellable": {s: q - self.locked.get(s, 0) for s, q in sorted(self.shares.items())},
                "orders": sorted(
                    ((o["symbol"], o["side"], o["qty"], bool(o["clear"])) for o in self.orders),
                    key=lambda t: (t[0], t[1]),
                ),
                "fills": self.fills[fills_before:],
            }
        )

    def signal(self, day, equity):
        held = sorted(s for s, q in self.shares.items() if q > 0)
        weights = self.strategy.target_weights(self.market.view(day), held)
        investable = equity * (1 - self.p.cash_buffer)
        frozen = [s for s in held if self.bar(s, day) is None]
        orders = [o for o in self.orders if o["symbol"] in frozen]  # 没有行情的持仓：旧委托保留
        dropped = [o for o in self.orders if o["symbol"] not in frozen]
        if dropped:
            self.log(day, "orders_replaced", "", count=len(dropped))
        for s in frozen:
            self.log(day, "frozen_holding", s, kept=sum(1 for o in orders if o["symbol"] == s))
        for s in sorted(set(held) | set(weights)):
            if s in frozen:
                continue
            w = dec(weights.get(s, 0.0))
            q = self.shares.get(s, 0)
            if w <= 0:
                if q > 0:
                    orders.append({"symbol": s, "side": "sell", "qty": q, "clear": True})
                continue
            close = self.bar(s, day)[3]
            if q > 0 and abs(q * close / equity - w) < self.p.rebalance_band:
                continue
            target = floor_lot(investable * w / close + self.reading.lot_tolerance)
            if target < LOT:
                if q == 0:
                    self.log(day, "target_below_one_lot", s, held=q, budget=investable * w, close=close)
                    continue
                self.log(day, "target_below_one_lot_held", s, held=q, budget=investable * w, close=close)
                if self.reading.below_lot_held == "keep":
                    continue
            diff = target - q
            if diff > 0:
                if diff % LOT:
                    self.log(day, "buy_diff_not_whole_lot", s, diff=diff)
                qty = floor_lot(diff) if self.reading.signal_buy_floor_lot else diff
                if qty > 0:
                    orders.append({"symbol": s, "side": "buy", "qty": qty, "clear": False})
            elif diff < 0:
                qty = floor_lot(-diff)
                if qty > 0:
                    orders.append({"symbol": s, "side": "sell", "qty": qty, "clear": False})
        self.orders = orders

    def run(self):
        for day in self.days:
            self.step(day)
        return self


def my_stats(sim: Indep) -> dict:
    deferred = Counter((e["side"], e["reason"]) for e in sim.events if e["kind"] == "deferred")
    abandoned = Counter(e["reason"] for e in sim.events if e["kind"] == "abandoned")
    kinds = Counter(e["kind"] for e in sim.events)
    # 「笔次」是委托 × 天；同一笔委托连续几天被顺延只算一「笔」
    index = sim.day_index
    orders = Counter()
    last: dict = {}
    for e in sim.events:
        if e["kind"] != "deferred":
            continue
        key = (e["side"], e["reason"], e["symbol"])
        if last.get(key) != index[e["date"]] - 1:
            orders[(e["side"], e["reason"])] += 1
        last[key] = index[e["date"]]
    return {
        "days": len(sim.records),
        "fills": len(sim.fills),
        "final_nav": float(sim.records[-1]["nav"]),
        "deferred_order_days": {f"{side}:{reason}": n for (side, reason), n in sorted(deferred.items())},
        "deferred_orders": {f"{side}:{reason}": n for (side, reason), n in sorted(orders.items())},
        "abandoned": dict(sorted(abandoned.items())),
        "events": dict(sorted(kinds.items())),
    }


def event_list(sim: Indep, kinds: tuple) -> list[dict]:
    out = []
    for e in sim.events:
        if e["kind"] in kinds:
            out.append({k: (str(v.date()) if isinstance(v, pd.Timestamp) else str(v) if isinstance(v, Decimal) else v)
                        for k, v in e.items()})  # fmt: skip
    return out


# ==================================================================== 第二部分：与引擎核对
# 这一部分是在第一部分写完并单独跑通之后才写的。


def engine_configs() -> dict:
    """要核对的引擎配置：名称 ->（SimConfig 或 None，与之对应的引擎读法）。

    快照 B 的 SimConfig 多了 sell_band，默认 None（卖单不设限价）；规则文字要求卖单同样受 2% 限价约束，
    所以默认配置之外再核对一遍 sell_band=0.02。
    """
    from quant.backtest import rules
    from quant.backtest.simulator import SimConfig

    if "sell_band" not in SimConfig.__dataclass_fields__:
        base = ENGINE_B_BAND if hasattr(rules, "chained_reference") else ENGINE_A
        return {"默认配置": (None, base)}
    return {"默认配置": (None, ENGINE_B), "sell_band=0.02": (SimConfig(sell_band=0.02), ENGINE_B_BAND)}


def run_engine_stepwise(market, universe, costs, strategy, days, initial_cash, config=None):
    """与 runner.run_backtest 同样的循环，另外记下每天收盘后账户里真正挂着的委托和可卖数量。"""
    from quant.backtest.account import Account
    from quant.backtest.simulator import Simulator

    simulator = Simulator(market, universe, costs, strategy, config)
    account = Account.open(initial_cash)
    records = []
    for day in days:
        assert day <= END
        record = simulator.step(account, day).to_dict()
        record["pending"] = sorted(
            ((o.symbol, o.side, int(o.quantity), bool(o.close_position)) for o in account.pending),
            key=lambda t: (t[0], t[1]),
        )
        record["sellable"] = {s: int(p.sellable) for s, p in sorted(account.positions.items())}
        records.append(record)
    return records


def compare(sim: Indep, records: list[dict], max_examples: int = 6) -> dict:
    """逐日对比现金、应收、总资产、净值、持仓、可卖数量、挂单；逐笔对比成交。"""
    out: dict = {"days_mine": len(sim.records), "days_engine": len(records)}
    theirs = {pd.Timestamp(r["date"]): r for r in records}
    fields = ("cash", "receivable", "equity", "nav")
    diff_days = {k: 0 for k in (*fields, "positions", "sellable", "orders")}
    max_abs = {k: 0.0 for k in fields}
    first: dict = {}
    examples: dict = {k: [] for k in diff_days}

    def note(kind, day, mine, other):
        diff_days[kind] += 1
        first.setdefault(kind, str(day.date()))
        if len(examples[kind]) < max_examples:
            examples[kind].append({"date": str(day.date()), "mine": mine, "engine": other})

    for mine in sim.records:
        day = mine["date"]
        other = theirs.get(day)
        if other is None:
            out.setdefault("missing_in_engine", []).append(str(day.date()))
            continue
        for k in fields:
            delta = float(mine[k]) - float(other[k])
            tolerance = 5e-9 if k == "nav" else 5e-5  # 引擎的 to_dict 把金额保留到 0.0001 元
            max_abs[k] = max(max_abs[k], abs(delta))
            if abs(delta) > tolerance:
                note(k, day, float(mine[k]), float(other[k]))
        their_pos = {s: int(q) for s, q in other["positions"].items() if int(q) != 0}
        if mine["positions"] != their_pos:
            note("positions", day, mine["positions"], their_pos)
        if mine["sellable"] != other["sellable"]:
            note("sellable", day, mine["sellable"], other["sellable"])
        if mine["orders"] != other["pending"]:
            note("orders", day, mine["orders"], other["pending"])
    out["diff_days"] = diff_days
    out["max_abs_diff"] = max_abs
    out["first_diff"] = first
    out["examples"] = {k: v for k, v in examples.items() if v}

    # 逐笔成交：按（日期、证券、方向）配对
    def key(date, symbol, side):
        return (str(pd.Timestamp(date).date()), symbol, side)

    mine_fills = {}
    for f in sim.fills:
        k = key(f["date"], f["symbol"], f["side"])
        assert k not in mine_fills, k
        mine_fills[k] = f
    their_fills = {}
    for r in records:
        for f in r["fills"]:
            k = key(f["date"], f["symbol"], f["side"])
            assert k not in their_fills, k
            their_fills[k] = f
    only_mine = sorted(set(mine_fills) - set(their_fills))
    only_theirs = sorted(set(their_fills) - set(mine_fills))
    mismatched = []
    for k in sorted(set(mine_fills) & set(their_fills)):
        a, b = mine_fills[k], their_fills[k]
        their_fee = float(b["commission"]) + float(b["stamp_duty"]) + float(b["transfer_fee"])
        delta = {}
        if int(a["quantity"]) != int(b["quantity"]):
            delta["quantity"] = [int(a["quantity"]), int(b["quantity"])]
        if abs(float(a["price"]) - float(b["price"])) > 5e-7:
            delta["price"] = [float(a["price"]), float(b["price"])]
        if abs(float(a["amount"]) - float(b["amount"])) > 5e-7:
            delta["amount"] = [float(a["amount"]), float(b["amount"])]
        if abs(float(a["fee"]) - their_fee) > 5e-7:
            delta["fee"] = [float(a["fee"]), their_fee]
        if delta:
            mismatched.append({"fill": list(k), **delta})
    out["fills"] = {
        "mine": len(mine_fills),
        "engine": len(their_fills),
        "only_mine": len(only_mine),
        "only_engine": len(only_theirs),
        "mismatched": len(mismatched),
        "only_mine_examples": [list(k) for k in only_mine[:max_examples]],
        "only_engine_examples": [list(k) for k in only_theirs[:max_examples]],
        "mismatched_examples": mismatched[:max_examples],
    }
    out["final_nav"] = {"mine": float(sim.records[-1]["nav"]), "engine": float(records[-1]["nav"])}
    out["fills_identical"] = not only_mine and not only_theirs and not mismatched
    out["account_identical"] = not any(diff_days[k] for k in (*fields, "positions", "sellable"))
    out["orders_identical"] = diff_days["orders"] == 0
    out["identical"] = (
        out["fills_identical"] and out["account_identical"] and out["orders_identical"]
        and len(sim.records) == len(records)
    )  # fmt: skip
    return out


def brief(result: dict) -> dict:
    """对比结果的摘要，写进报告用。"""
    return {
        "identical": result["identical"],
        "fills_identical": result["fills_identical"],
        "account_identical": result["account_identical"],
        "orders_identical": result["orders_identical"],
        "diff_days": {k: v for k, v in result["diff_days"].items() if v},
        "max_abs_diff": result["max_abs_diff"],
        "first_diff": result["first_diff"],
        "final_nav": result["final_nav"],
        "fills": result["fills"],
        "examples": result["examples"],
    }


def engine_stats(records: list[dict]) -> dict:
    """引擎自己记录的顺延、放弃、分红事件。按 rejected 里 reason 的关键字归类。"""
    counts = Counter()
    for r in records:
        for item in r["rejected"]:
            reason, side = item["reason"], item["side"]
            if "高于限价" in reason:
                counts["buy:开盘价高于限价（笔次）"] += 1
            if "低于限价" in reason:
                counts["sell:开盘价低于限价（笔次）"] += 1
            if "开盘即涨停" in reason:
                counts["buy:开盘即涨停（笔次）"] += 1
            if "开盘即跌停" in reason:
                counts["sell:开盘即跌停（笔次）"] += 1
            if "当日没有行情" in reason:
                counts[f"{side}:当日没有行情（笔次）"] += 1
            if "剩余金额太小，放弃" in reason:
                counts["buy:放弃-剩余金额太小"] += 1
            if "现金不够一手且没有待成交的卖单，放弃" in reason:
                counts["buy:放弃-现金不够一手且没有卖单"] += 1
            if side == "buy" and "放弃" not in reason and "目标金额" not in reason:
                counts["buy:收盘后仍顺延（笔次）"] += 1
            if side == "sell" and "只成交了一部分" in reason:
                counts["sell:只成交一部分，其余顺延（笔次）"] += 1
            if "目标金额" in reason:
                counts["信号日目标不足一手"] += 1
            if "信号日没有行情" in reason:
                counts["信号日持仓没有行情"] += 1
        for e in r["events"]:
            counts[f"event:{e['type']}"] += 1
    return {
        "counts": dict(sorted(counts.items())),
        "fills": sum(len(r["fills"]) for r in records),
        "final_nav": float(records[-1]["nav"]),
    }


LISTED_EVENTS = (
    "deferred", "dividend_receivable", "dividend_paid", "split_position", "split_order", "frozen_holding",
    "odd_lot_sell", "sell_carried", "sell_price_clamped", "buy_price_clamped", "buy_volume_capped",
    "one_lot_fee_boundary", "target_below_one_lot_held", "buy_diff_not_whole_lot",
)  # fmt: skip


def real_runs(market, universe, costs) -> dict:
    from quant.backtest.runner import run_backtest

    days = [d for d in market.trading_days if START <= d <= END]
    configs = engine_configs()
    report = {}
    for lookback, top_k in PARAM_SETS:
        name = f"lookback={lookback},top_k={top_k}"

        def strategy():
            return EtfRotation(universe.symbols, lookback=lookback, top_k=top_k, frequency="weekly")

        def mine(reading):
            return Indep(market, universe, costs, strategy(), START, END, INITIAL_CASH, reading).run()

        # 任务指定的入口（默认配置）
        result = run_backtest(market, universe, costs, strategy(), START, END, INITIAL_CASH)
        official = [r.to_dict() for r in result.records]
        assert max(pd.Timestamp(r["date"]) for r in official) <= END
        assert len(result.fills) == sum(len(r["fills"]) for r in official)

        docs = {"V0": mine(V0), "V3": mine(V3)}  # 按第二版文字、按第三版文字
        entry: dict = {}
        for version, doc in docs.items():
            entry[f"rules_text_{version}"] = my_stats(doc)
            entry[f"events_{version}"] = event_list(doc, LISTED_EVENTS)
            entry[f"abandoned_no_cash_{version}"] = [
                e for e in event_list(doc, ("abandoned",)) if e["reason"] == "no_cash_no_sells"
            ]
            # 当天买入、收盘时不可卖的份额（T+1），按证券和是否在 2015-01-19 之前分开数
            locked, bought_t0 = Counter(), Counter()
            for record in doc.records:
                for s, q in record["positions"].items():
                    if record["sellable"][s] != q:
                        era = "2015-01-19之前" if record["date"] < pd.Timestamp("2015-01-19") else "2015-01-19起"
                        locked[f"{s}:{era}"] += 1
            for f in doc.fills:
                if f["side"] == "buy" and universe.instruments[f["symbol"]].t0:
                    era = "2015-01-19之前" if f["date"] < pd.Timestamp("2015-01-19") else "2015-01-19起"
                    bought_t0[f"{f['symbol']}:{era}"] += 1
            entry[f"t1_locked_days_{version}"] = dict(sorted(locked.items()))
            entry[f"t0_symbol_buys_{version}"] = dict(sorted(bought_t0.items()))

        entry["configs"] = {}
        for label, (config, base) in configs.items():
            # 逐日调用同一个 Simulator.step，多记一份每天的挂单
            stepwise = run_engine_stepwise(market, universe, costs, strategy(), days, INITIAL_CASH, config)
            item: dict = {"engine": engine_stats(stepwise), "doc": doc_name(base)}
            if config is None:
                same = [{k: v for k, v in r.items() if k not in ("pending", "sellable")} for r in stepwise] == official
                assert same, "逐日调用与 run_backtest 的记录不一致"
                item["stepwise_equals_run_backtest"] = same
                # DayRecord.orders 只在信号日有值：数一下有多少个非信号日收盘后其实挂着委托
                hidden = [r["date"] for r in stepwise if r["pending"] and not r["orders"]]
                item["days_with_pending_but_empty_record_orders"] = {"count": len(hidden), "examples": hidden[:5]}
            doc = docs["V0"] if base.sell_band else docs["V3"]
            item["DOC"] = brief(compare(doc, stepwise))
            sim = mine(base)
            item["ENGINE"] = {"compare": brief(compare(sim, stepwise)), "stats": my_stats(sim)}
            if not base.sell_band:
                # 任务书给的调用方式（默认配置）对第二版文字：差多少
                item["V0_第二版文字"] = brief(compare(docs["V0"], stepwise))
            if config is None:
                # 对照：故意写错一条规则，看这三组真实参数能不能发现（发现不了就说明没有检验到那一条）
                item["mutants"] = {}
                for mutant_label, reading in list(mutants(doc_reading(base)).items())[:4]:
                    outcome = compare(mine(reading), stepwise, max_examples=1)
                    item["mutants"][mutant_label] = {
                        "detected": not outcome["identical"],
                        "diff_days": {k: v for k, v in outcome["diff_days"].items() if v},
                        "first_diff": outcome["first_diff"],
                    }
            entry["configs"][label] = item
        report[name] = entry
        print(f"== {name}")
        print(json.dumps({k: v for k, v in entry.items() if not k.startswith("events_")}, ensure_ascii=False,
                         indent=1, default=str))  # fmt: skip
    return report


def grid_runs(market, universe, costs) -> dict:
    """研究网格里其余的参数组合（config/research.toml 的 lookback × top_k），同样只在 2023-12-29 之前。

    只回答「是否逐笔一致」和「有没有触发读法不同的分支」，不看表现。
    """
    import tomllib

    with open(ROOT / "config" / "research.toml", "rb") as handle:
        grid = tomllib.load(handle)["grid"]
    days = [d for d in market.trading_days if START <= d <= END]
    triggers = ("one_lot_fee_boundary", "target_below_one_lot_held", "buy_diff_not_whole_lot", "split_order")
    configs = engine_configs()
    report = {}
    for top_k in grid["top_k"]:
        for lookback in grid["lookback"]:
            if (lookback, top_k) in PARAM_SETS:
                continue

            def strategy():
                return EtfRotation(universe.symbols, lookback=lookback, top_k=top_k, frequency="weekly")

            docs = {
                "V0": Indep(market, universe, costs, strategy(), START, END, INITIAL_CASH, V0).run(),
                "V3": Indep(market, universe, costs, strategy(), START, END, INITIAL_CASH, V3).run(),
            }
            entry: dict = {"configs": {}}
            for version, doc in docs.items():
                kinds = Counter(e["kind"] for e in doc.events)
                deferred = Counter(f"{e['side']}:{e['reason']}" for e in doc.events if e["kind"] == "deferred")
                entry[f"trigger_events_{version}"] = {k: kinds[k] for k in triggers if kinds[k]}
                entry[f"trigger_event_list_{version}"] = event_list(doc, triggers)
                entry[f"deferred_{version}"] = dict(sorted(deferred.items()))
            for label, (config, base) in configs.items():
                engine = run_engine_stepwise(market, universe, costs, strategy(), days, INITIAL_CASH, config)
                doc = docs["V0"] if base.sell_band else docs["V3"]
                item = {"doc": doc_name(base), "DOC": brief(compare(doc, engine, max_examples=2))}
                if not base.sell_band:
                    item["V0_第二版文字"] = brief(compare(docs["V0"], engine, max_examples=2))
                entry["configs"][label] = item
            name = f"lookback={lookback},top_k={top_k}"
            report[name] = entry
            print(f"== grid {name}")
            print(json.dumps(
                {label: {k: (v["identical"], v["fills"]["mine"], v["fills"]["engine"])
                         for k, v in item.items() if k != "doc"}
                 for label, item in entry["configs"].items()}, ensure_ascii=False))  # fmt: skip
    return report


# ==================================================================== 第三部分：合成场景
# 真实行情（2023-12-29 之前）里有些分支一次都没有出现：除权日没有行情、同一天两个事件生效、
# 开盘涨跌停、带着清仓单的份额折算、信号日持仓没有行情且有旧委托……这里用编的或随机生成的价格去触发它们，
# 两个实现跑同样的输入再逐笔对比。价格是假的，日期只借用交易日历。

SYN_POOL = ["510300.SH", "513100.SH", "518880.SH", "159915.SZ", "511010.SH", "159920.SZ", "510500.SH"]
SYN_RATIOS = [2.0, 5.0, 0.5, 0.2803248167037964, 1.1453900337219238, 0.3655500113964081]


class Scripted:
    """按预先写好的日程给出目标权重。"""

    name = "scripted"

    def __init__(self, plan: dict) -> None:
        self.plan = plan

    def is_signal_day(self, day) -> bool:
        return day in self.plan

    def target_weights(self, view, held):
        return dict(self.plan[view.asof])


def make_market(universe, trading_days, bars: dict, actions: dict) -> MarketData:
    from quant.data import actions as actions_module

    frames, events = {}, {}
    for s, rows in bars.items():
        frame = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"]).set_index("date")
        frames[s] = frame
        acts = actions.get(s, [])
        events[s] = pd.DataFrame(
            [[s, ex, cash, ratio, "synthetic", actions_module.OK, ""] for ex, cash, ratio in acts],
            columns=actions_module.COLUMNS,
        )
        if len(acts):
            events[s]["ex_date"] = pd.to_datetime(events[s]["ex_date"])
    return MarketData(frames, events, trading_days, END)


def random_scenario(seed: int, universe, calendar_days: list) -> dict:
    rng = random.Random(seed)
    n = rng.randint(50, 100)
    offset = rng.randint(0, len(calendar_days) - n - 1)
    days = calendar_days[offset : offset + n]
    symbols = sorted(rng.sample(SYN_POOL, 4))
    bars, actions = {}, {}
    for s in symbols:
        instrument = universe.instruments[s]
        # 哪些天没有行情
        missing = set()
        i = 3
        while i < n:
            if rng.random() < 0.035:
                length = rng.randint(1, 3)
                missing.update(days[i : i + length])
                i += length + 2
            else:
                i += 1
        # 事件：一部分故意放在没有行情的日子上；偶尔同一段停牌里放两个
        acts = []
        gaps = sorted(missing)
        for _ in range(rng.choice([0, 1, 1, 2, 3])):
            ex = rng.choice(gaps) if gaps and rng.random() < 0.55 else rng.choice(days[4:])
            if rng.random() < 0.5:
                acts.append((ex, round(rng.uniform(0.01, 0.05), 3), 1.0))
            elif rng.random() < 0.8:
                acts.append((ex, 0.0, rng.choice(SYN_RATIOS)))
            else:
                acts.append((ex, round(rng.uniform(0.01, 0.05), 3), rng.choice(SYN_RATIOS)))
        acts.sort(key=lambda a: a[0])
        price = rng.choice([0.62, 0.95, 1.4, 2.6, 4.1, 98.0, 115.0])
        rows = []
        pending_events = list(acts)
        for day in days:
            if day in missing:
                continue
            ref = price
            while pending_events and pending_events[0][0] <= day:
                _ex, cash, ratio = pending_events.pop(0)
                ref = (ref - cash) / ratio
            ref = max(ref, 0.05)
            pct = instrument.limit_pct(day.date())
            up, down = round(ref * (1 + pct), 3), round(ref * (1 - pct), 3)
            u = rng.random()
            if u < 0.74:
                gap = rng.gauss(0, 0.006)
            elif u < 0.90:
                gap = rng.choice([-1, 1]) * rng.uniform(0.015, 0.035)
            elif u < 0.95:
                gap = rng.choice([-1, 1]) * rng.uniform(0.04, 0.09)
            else:
                gap = rng.choice([-1, 1]) * pct  # 开盘涨跌停
            open_ = min(max(round(ref * (1 + gap), 3), down), up)
            close = min(max(round(open_ * (1 + rng.gauss(0, 0.012)), 3), down), up)
            open_, close = max(open_, 0.001), max(close, 0.001)
            v = rng.random()
            if v < 0.82:
                volume = float(rng.randint(1_000_000, 50_000_000))
            elif v < 0.97:
                volume = float(rng.randint(20, 4000) * 100)
            else:
                volume = 0.0
            rows.append([day, open_, max(open_, close), min(open_, close), close, volume])
            price = close
        bars[s] = rows
        actions[s] = acts
    has_bar = {s: {r[0] for r in rows} for s, rows in bars.items()}
    plan = {}
    step = rng.choice([2, 3, 5, 5, 7])
    previous: dict = {}
    for i in range(1, n - 1, step):
        day = days[i]
        available = [s for s in symbols if day in has_bar[s]]
        if previous and rng.random() < 0.45 and all(s in available for s in previous):
            weights = dict(previous)
        else:
            count = min(len(available), rng.choice([0, 1, 1, 2, 2, 2, 3]))
            chosen = sorted(rng.sample(available, count))
            slots = max(count, 1) + rng.choice([0, 0, 0, 1])
            weights = {s: 1.0 / slots for s in chosen}
        plan[day] = weights
        previous = weights
    return {
        "days": days,
        "bars": bars,
        "actions": actions,
        "plan": plan,
        "cash": rng.choice([20000.0, 20000.0, 30000.0, 80000.0, 500000.0]),
    }


def fuzz(universe, costs, trading_days, seeds: range) -> dict:
    """随机场景：同一份输入先跑一遍引擎，再用每一种读法各跑一遍独立实现，逐笔对比。"""
    calendar_days = [d for d in trading_days if pd.Timestamp("2014-10-08") <= d <= pd.Timestamp("2015-06-30")]
    configs = engine_configs()
    plans = {}
    for label, (config, base) in configs.items():
        doc = doc_reading(base)
        readings = {"DOC": doc, "ENGINE": base, **single_flag_variants(base, doc)}
        if label == "默认配置":
            readings.update(mutants(base))
        plans[label] = (config, readings)
    state = {
        label: {
            name: {"coverage": Counter(), "kinds": Counter(), "differing": [], "fills": 0, "seeds": [], "account": []}
            for name in readings
        }
        for label, (_config, readings) in plans.items()
    }
    errors = {label: [] for label in plans}
    engine_fills = {label: 0 for label in plans}
    for seed in seeds:
        scenario = random_scenario(seed, universe, calendar_days)
        market = make_market(universe, trading_days, scenario["bars"], scenario["actions"])
        days, cash = scenario["days"], scenario["cash"]
        for label, (config, readings) in plans.items():
            try:
                engine = run_engine_stepwise(market, universe, costs, Scripted(scenario["plan"]), days, cash, config)
            except Exception as error:  # 引擎自己报错也是一种发现
                errors[label].append({"seed": seed, "error": f"{type(error).__name__}: {error}"})
                continue
            engine_fills[label] += sum(len(r["fills"]) for r in engine)
            for name, reading in readings.items():
                sim = Indep(market, universe, costs, Scripted(scenario["plan"]), days[0], days[-1], cash, reading)
                sim.run()
                result = compare(sim, engine, max_examples=2)
                box = state[label][name]
                box["fills"] += len(sim.fills)
                if name in ("DOC", "ENGINE"):
                    for e in sim.events:
                        kind = e["kind"]
                        if kind == "deferred":
                            kind = f"deferred:{e['side']}:{e['reason']}"
                        elif kind == "abandoned":
                            kind = f"abandoned:{e['reason']}"
                        elif kind in ("dividend_receivable", "split_position") and e.get("delayed"):
                            kind = f"{kind}:除权日无行情"
                        elif kind == "frozen_holding" and e.get("kept"):
                            kind = "frozen_holding:带旧委托"
                        elif kind == "split_order":
                            kind = "split_order:清仓单" if e["clear"] else f"split_order:{e['side']}"
                        box["coverage"][kind] += 1
                    for s, by_day in sim.eff.items():
                        for day, events in by_day.items():
                            if len(events) > 1 and days[0] <= day <= days[-1]:
                                box["coverage"]["同一天两个以上事件生效（证券×天）"] += 1
                    for record in sim.records:
                        for s, q in record["positions"].items():
                            if record["sellable"][s] != q:
                                era = "2015-01-19之前" if record["date"] < pd.Timestamp("2015-01-19") else "2015-01-19起"
                                box["coverage"][f"收盘时有当天买入不可卖的份额:{s}:{era}"] += 1
                    for f in sim.fills:
                        if f["side"] == "buy" and universe.instruments[f["symbol"]].t0:
                            era = "2015-01-19之前" if f["date"] < pd.Timestamp("2015-01-19") else "2015-01-19起"
                            box["coverage"][f"当天可卖品种的买入:{f['symbol']}:{era}"] += 1
                if not result["identical"]:
                    account = not (result["fills_identical"] and result["account_identical"])
                    box["kinds"]["成交或账户不同" if account else "只有挂单不同"] += 1
                    box["seeds"].append(seed)
                    if account:
                        box["account"].append(seed)
                    if len(box["differing"]) < 3:
                        box["differing"].append({"seed": seed, "first_diff": result["first_diff"],
                                                 "examples": result["examples"], "fills": result["fills"]})  # fmt: skip
    out: dict = {"scenarios": len(seeds), "configs": {}}
    for label, (_config, readings) in plans.items():
        section: dict = {"doc": doc_name(configs[label][1]), "engine_errors": errors[label],
                         "engine_fills_total": engine_fills[label], "readings": {}}  # fmt: skip
        for name in readings:
            box = state[label][name]
            section["readings"][name] = {
                "identical": len(seeds) - len(box["seeds"]) - len(errors[label]),
                "differing": len(box["seeds"]),
                "differing_by_kind": dict(box["kinds"]),
                "differing_seeds": box["seeds"][:40],
                "differing_seeds_account": box["account"][:40],
                "fills_total": box["fills"],
                "coverage": dict(sorted(box["coverage"].items())),
                "differing_examples": box["differing"],
            }
        # 规则文字与引擎不同的场景，是否都能由某一项读法解释
        base = configs[label][1]
        explained = set()
        for name in single_flag_variants(base, doc_reading(base)):
            explained |= set(state[label][name]["seeds"])
        differing = set(state[label]["DOC"]["seeds"])
        section["doc_differing_not_explained_by_single_flags"] = sorted(differing - explained)
        section["single_flag_differing_but_doc_identical"] = sorted(explained - differing)
        out["configs"][label] = section
    return out


def targeted(universe, costs, trading_days) -> dict:
    """定点场景：每个只触发一个分支，结果直接写进报告。价格是手工编的。"""
    out = {}
    configs = engine_configs()

    def window(start, count=30):
        return [d for d in trading_days if d >= pd.Timestamp(start)][:count]

    def flat(days, price, volume=5_000_000.0, skip=(), moves=None, volumes=None):
        rows, p = [], price
        for i, day in enumerate(days):
            if i in skip:
                continue
            o, c = (moves or {}).get(i, (p, p))
            rows.append([day, o, max(o, c), min(o, c), c, (volumes or {}).get(i, volume)])
            p = c
        return rows

    def run(name, days, bars, actions, plan, cash, watch, adjusted_of=None, extra=None):
        market = make_market(universe, trading_days, bars, actions)
        watch_days = {f"{days[i]:%Y-%m-%d}" for i in watch}
        entry: dict = {}
        for label, (config, base) in configs.items():
            engine = run_engine_stepwise(market, universe, costs, Scripted(plan), days, cash, config)
            doc = doc_reading(base)
            item: dict = {"doc": doc_name(base)}
            others = {name: replace(doc, **changes) for name, changes in (extra or {}).items()}
            for reading_name, reading in (("DOC", doc), ("ENGINE", base), *others.items()):
                sim = Indep(market, universe, costs, Scripted(plan), days[0], days[-1], cash, reading).run()
                result = compare(sim, engine, max_examples=3)
                item[reading_name] = {
                    "identical": result["identical"],
                    "diff_days": {k: v for k, v in result["diff_days"].items() if v},
                    "fills": {k: result["fills"][k] for k in ("mine", "engine", "only_mine", "only_engine",
                                                              "mismatched")},
                    "examples": result["examples"],
                    "fill_examples": {k: result["fills"][k] for k in
                                      ("only_mine_examples", "only_engine_examples", "mismatched_examples")
                                      if result["fills"][k]},
                    "my_fills": [[str(f["date"].date()), f["symbol"], f["side"], f["quantity"], str(f["price"])]
                                 for f in sim.fills],
                }  # fmt: skip
            item["engine_view"] = [
                {
                    **{k: r[k] for k in ("date", "cash", "equity", "nav", "positions", "sellable", "receivable",
                                         "rejected", "events", "pending")},
                    "fills": [[f["symbol"], f["side"], f["quantity"], f["price"], f["amount"], f["commission"]]
                              for f in r["fills"]],
                }
                for r in engine if r["date"] in watch_days
            ]  # fmt: skip
            entry[label] = item
        if adjusted_of:
            series = market.view(days[-1]).adjusted_close([adjusted_of])[adjusted_of].dropna()
            raw = market.bars[adjusted_of]["close"]
            entry["engine_adjusted_close"] = [
                [f"{day:%Y-%m-%d}", float(raw.loc[day]), round(float(series.loc[day]), 6)]
                for day in series.index if f"{day:%Y-%m-%d}" in watch_days
            ]  # fmt: skip
        out[name] = entry

    days = window("2014-11-03")

    # S1 已持有、目标权重 > 0、目标数量不足一手、偏离超过 5 个百分点。
    # 现金 25000，511010 每份 100 元：权重 0.5 -> 12375/100 -> 买 100 份；之后权重改成 0.25：
    # 持仓占 40%，偏离 15 个百分点；目标 = 24990*0.99*0.25/100 = 61 份 -> 不足一手
    run("S1_目标不足一手但已持有", days, {"511010.SH": flat(days, 100.0)}, {},
        {days[1]: {"511010.SH": 0.5}, days[4]: {"511010.SH": 0.25}}, 25000.0, (2, 4, 5, 6))  # fmt: skip

    # S2 没有卖单在等，现金够一手的成交金额、但不够再加 5 元最低佣金。
    # 现金 1011，价格 10：目标 100 份。次日开盘 10.30（高于限价 10.20）顺延，收盘 10.08：
    # 一手 1008 <= 1011 < 1013。第三天开盘 10.05：成交价 10.056，1005.6 + 5 = 1010.6 <= 1011，买得起
    run("S2_一手是否含佣金", days, {"510300.SH": flat(days, 10.0, moves={2: (10.3, 10.08), 3: (10.05, 10.05)})}, {},
        {days[1]: {"510300.SH": 1.0}}, 1011.0, (1, 2, 3, 4))  # fmt: skip

    # S3 清仓单挂着的时候遇到份额折算（1 份变 2 份），而且生效日成交量为 0、当天没卖出去
    run("S3_清仓单遇到折算", days,
        {"510500.SH": flat(days, 2.0, skip=(5, 6), moves={7: (1.0, 1.0)}, volumes={7: 0.0})},
        {"510500.SH": [(days[7], 0.0, 2.0)]},
        {days[1]: {"510500.SH": 1.0}, days[4]: {}}, 20000.0, (4, 6, 7, 8))  # fmt: skip

    # S4 除权日当天没有行情（除权日在停牌期间），持有：估值不应跳变，复牌日再记分红、再折算
    run("S4_除权日没有行情", days,
        {"510500.SH": flat(days, 2.0, skip=(5, 6), moves={7: (0.98, 0.98)})},
        {"510500.SH": [(days[5], 0.04, 2.0)]},
        {days[1]: {"510500.SH": 1.0}}, 20000.0, (4, 5, 6, 7, 8, 13, 14), adjusted_of="510500.SH")  # fmt: skip

    # S5 同一天两个事件生效：先折算（1 份变 2 份），后分红（折算后每份 0.10）。
    # 不涨不跌的复牌价 = 2.0 / 2 − 0.10 = 0.90，买入限价应为 0.918。复牌日开盘 0.93（比 0.90 高 3.3%）：
    # 买单应当顺延。若把参考价算成 (2.0 − 0.10) / 2 = 0.95，限价成了 0.969，买单会在这天成交
    run("S5_同日两个事件_先折算后分红", days,
        {"510500.SH": flat(days, 2.0, skip=(5, 6), moves={7: (0.93, 0.93)})},
        {"510500.SH": [(days[5], 0.0, 2.0), (days[6], 0.1, 1.0)]},
        {days[4]: {"510500.SH": 1.0}}, 20000.0, (4, 7, 8), adjusted_of="510500.SH")  # fmt: skip

    # S6 持仓带零头（合并后）时加仓：差额不是整手
    run("S6_差额不是整手的买单", days,
        {"510500.SH": flat(days, 1.0, moves={5: (4.0, 4.0)}), "518880.SH": flat(days, 2.5)},
        {"510500.SH": [(days[5], 0.0, 0.2803248167037964)]},
        {days[1]: {"510500.SH": 0.3}, days[6]: {"510500.SH": 0.9}}, 30000.0, (5, 6, 7, 8))  # fmt: skip

    # S7 跨境 ETF 当天买入后的可卖数量，跨过 2015-01-19：
    # 01-15 信号 -> 01-16 买入（T+1）；01-16 信号清仓 -> 01-19 卖出；01-19 信号 -> 01-20 买入（当天可卖）
    days7 = window("2015-01-12", 12)
    run("S7_跨境ETF_T+1切换", days7, {"513100.SH": flat(days7, 1.2), "518880.SH": flat(days7, 2.5)}, {},
        {days7[3]: {"513100.SH": 0.5, "518880.SH": 0.5}, days7[4]: {}, days7[5]: {"513100.SH": 0.5, "518880.SH": 0.5}},
        20000.0, (4, 5, 6))  # fmt: skip

    # S8 开盘即涨停：买单顺延，第二天按新的参考价成交
    run("S8_开盘涨停顺延", days,
        {"510300.SH": flat(days, 2.0, moves={2: (2.2, 2.2), 3: (2.21, 2.21)})}, {},
        {days[1]: {"510300.SH": 1.0}}, 20000.0, (1, 2, 3))  # fmt: skip

    # S9 信号日持仓没有行情：清仓单因停牌没卖出，下一个信号日仍停牌 -> 旧清仓单保留，新信号只管别的证券
    run("S9_信号日持仓没有行情", days,
        {"510500.SH": flat(days, 2.0, skip=(5, 6, 7)), "518880.SH": flat(days, 2.5)}, {},
        {days[1]: {"510500.SH": 1.0}, days[4]: {}, days[6]: {"518880.SH": 0.5}}, 20000.0, (4, 5, 6, 7, 8))  # fmt: skip

    # S10 现金分红的到账日：生效日之后第 7 个交易日
    run("S10_分红到账日", days,
        {"510300.SH": flat(days, 2.0, moves={5: (1.95, 1.95)})}, {"510300.SH": [(days[5], 0.05, 1.0)]},
        {days[1]: {"510300.SH": 1.0}}, 20000.0, (4, 5, 6, 11, 12, 13))  # fmt: skip

    # S11 开盘价恰好等于限价：成交，成交价被限价封顶（买入 2.040）/托底（卖出 1.999）
    run("S11_开盘价等于限价", days,
        {"510300.SH": flat(days, 2.0, moves={2: (2.04, 2.04), 5: (1.999, 1.999)})}, {},
        {days[1]: {"510300.SH": 1.0}, days[4]: {}}, 20000.0, (2, 5))  # fmt: skip

    # S12 放弃条件用的是收盘价：成交量上限让买单剩 500 份，开盘 2.00、收盘 1.90。
    # 按收盘价 500×1.90 = 950 < 总资产 19045.6 的 5%（952.28）-> 放弃；按开盘价 1000 则不放弃
    run("S12_放弃条件用收盘价", days,
        {"510300.SH": flat(days, 2.0, moves={2: (2.0, 1.9), 3: (1.9, 1.9)}, volumes={2: 188000.0})}, {},
        {days[1]: {"510300.SH": 1.0}}, 20000.0, (2, 3),
        extra={"对照_用开盘价": {"abandon_price": "open"}})  # fmt: skip

    # S13 放弃条件用的是收盘后的总资产：另一只持仓当天收盘涨 8%，把 5% 的门槛从约 2000 抬到约 2077；
    # 买单因成交量上限剩 1000 份 × 2.00 = 2000 元 -> 按收盘后的总资产算不到 5%，放弃
    run("S13_放弃条件用收盘后的总资产", days,
        {"510300.SH": flat(days, 4.0, moves={5: (4.0, 4.32)}), "518880.SH": flat(days, 2.0, volumes={5: 176000.0})},
        {},
        {days[1]: {"510300.SH": 0.5}, days[4]: {"510300.SH": 0.5, "518880.SH": 0.5}}, 40000.0, (4, 5, 6),
        extra={"对照_用上一日总资产": {"abandon_equity": "prev_close"}})  # fmt: skip

    # S14 卖单开盘价低于 2% 限价：规则文字说顺延到下一个交易日
    run("S14_卖单开盘价低于限价", days,
        {"510300.SH": flat(days, 2.0, moves={5: (1.94, 1.9), 6: (1.9, 1.9)})}, {},
        {days[1]: {"510300.SH": 1.0}, days[4]: {}}, 20000.0, (4, 5, 6))  # fmt: skip
    return out


WATCHED = [
    "docs/撮合规则.md",
    "src/quant/backtest/simulator.py",
    "src/quant/backtest/account.py",
    "src/quant/backtest/rules.py",
    "src/quant/backtest/runner.py",
    "src/quant/market.py",
    "src/quant/data/actions.py",
    "src/quant/config.py",
    "src/quant/strategy/etf_rotation.py",
    "config/costs.toml",
    "config/universe_etf.toml",
]


def source_state() -> dict:
    """被核对的文件此刻的摘要。评审期间引擎源码被别人改过，所以每次运行都记下它核对的是哪一版。"""
    import hashlib
    from datetime import datetime

    out = {}
    for name in WATCHED:
        path = ROOT / name
        out[name] = {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()[:16],
            "mtime": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            "lines": len(path.read_text(encoding="utf-8").splitlines()),
        }
    return out


def main() -> None:
    from datetime import datetime

    parts = [p for p in ("real", "grid", "targeted", "fuzz") if p in sys.argv[1:] or len(sys.argv) == 1]
    before = source_state()
    # 先把引擎模块全部载入，之后源码再被改动也不会影响这一次运行；运行结束时再核对一遍摘要
    import quant.backtest.account  # noqa: F401
    import quant.backtest.rules  # noqa: F401
    import quant.backtest.runner  # noqa: F401
    import quant.backtest.simulator  # noqa: F401
    import quant.data.actions  # noqa: F401

    loaded = source_state()
    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    universe = load_universe()
    costs = load_costs()
    market = MarketData.load(universe, until=END)
    target = ROOT / "review" / "A2_results.json"
    report = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
    stamps = report.setdefault("sources_by_part", {})
    print("engine configs:", list(engine_configs()))
    if "real" in parts:
        report["real"] = real_runs(market, universe, costs)
    if "grid" in parts:
        report["grid"] = grid_runs(market, universe, costs)
    if "targeted" in parts:
        report["targeted"] = targeted(universe, costs, market.trading_days)
        print("== targeted")
        print(json.dumps(report["targeted"], ensure_ascii=False, indent=1, default=str))
    if "fuzz" in parts:
        report["fuzz"] = fuzz(universe, costs, market.trading_days, range(1, 601))
        print("== fuzz")
        print(json.dumps(report["fuzz"], ensure_ascii=False, indent=1, default=str))
    after = source_state()
    for part in parts:
        stamps[part] = {
            "started": started,
            "sources": loaded,
            "changed_while_loading": before != loaded,
            "changed_after_loading": [name for name in WATCHED if loaded[name] != after[name]],
        }
    target.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print("sources changed while loading:", before != loaded)
    print("sources changed after loading:", [name for name in WATCHED if loaded[name] != after[name]])
    print("written", target)


if __name__ == "__main__":
    main()
