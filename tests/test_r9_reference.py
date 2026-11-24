"""第 9 轮：撮合与账本内核 vs 独立参考实现，逐日逐笔容差 0 对账。

撮合那套代码（`quant/backtest/rules.py`、`simulator.py`、`account.py`）历来只有它自己那一套测试，
而测试是照着实现写的——规则读错了就永远发现不了。这个文件按同一份文字规则
（`docs/撮合规则.md`、`docs/方案.md`、策略模块说明）用 `tests/r9_reference.py` **独立**再算一遍：
同一份合成行情、同一组设定，逐日比现金、总资产、净值、持仓份额、应收分红，
逐笔比成交的品种/方向/数量/成交价/成交额/费用合计。差一分钱、差一份都算失败。

对不上时先怀疑参考实现读错了规则，再怀疑引擎，两边都要回到文档核实。
本轮口径：不许用 `xfail`、不许靠放宽容差把分歧掩盖掉。

每个跑引擎的用例都吃 `quant_home`：信号日由**交易日历**决定（weekly = 每周最后一个交易日），
临时日历覆盖 2025—2027 的全工作日，参考实现里「每周五」的假设才成立；不隔离就会拿项目真实
日历（含节假日）跑引擎，两边从第一天起就不是同一天在动。顺带也保证这一段一行真实行情都不读。

行情全部自己合成（2026-01-05 起 70 个工作日），不联网，不读真实行情。
"""

from __future__ import annotations

import inspect
import math
from pathlib import Path

import pandas as pd
import pytest
import r9_reference
from conftest import Scripted, make_actions, make_costs, make_market, make_universe
from r9_reference import Event, Reference, Rule, bars_from_frame, bars_without

from quant.backtest import rules
from quant.backtest.account import Account, Fill
from quant.backtest.simulator import SimConfig, Simulator
from quant.strategy.etf_rotation import EtfRotation

DAYS = pd.bdate_range("2026-01-05", periods=70)  # 够跑满 14 个周频信号日
INDEX = {day: position for position, day in enumerate(DAYS)}
LONG = pd.bdate_range("2025-01-06", "2026-04-10")  # 330 个交易日，够压 5 个完整季度调仓
LONG_INDEX = {day: position for position, day in enumerate(LONG)}
SYMBOLS = ("510300.SH", "159915.SZ", "518880.SH")
LOOKBACK = 20
TOP_K = 2
# 撮合设定两边逐字对齐；参考实现不复刻 ETF 溢价保护（它要净值数据，与算账无关）
SIM = SimConfig(
    cash_buffer=0.0,
    rebalance_band=0.0,
    price_band=0.02,
    sell_band=None,
    dividend_lag=7,
    min_carry_fraction=0.0,
    etf_buy_protection=False,
)
RULE = Rule(cash_buffer=0.0, rebalance_band=0.0, price_band=0.02, dividend_lag=7)


def frame(closes, opens=None, volume: float = 1e9, days=DAYS) -> pd.DataFrame:
    """用收盘价造一帧行情；开盘价默认取前一天收盘（既不碰涨跌停，也不触发限价）。"""
    close = [round(float(value), 3) for value in closes]
    open_ = [close[0], *close[:-1]] if opens is None else [round(float(v), 3) for v in opens]
    assert len(days) == len(close), "行情根数与交易日数不一样"
    return pd.DataFrame(
        {
            "open": open_,
            "high": [max(o, c) for o, c in zip(open_, close, strict=True)],
            "low": [min(o, c) for o, c in zip(open_, close, strict=True)],
            "close": close,
            "volume": [float(volume)] * len(close),
        },
        index=days,
    )


def trending(start: float, rates, days=DAYS) -> list[float]:
    """按分段日涨幅生成一条趋势明显、又会发生名次交换的价格线。

    长度总是裁剪/补齐到 `days` 的天数，多写或少写几段涨幅不会悄悄把行情做成 71 根。
    """
    out = [start]
    steps = list(rates)
    while len(steps) < len(days) - 1:
        steps.append(steps[-1] if steps else 0.0)
    for rate in steps[: len(days) - 1]:
        out.append(out[-1] * (1.0 + rate))
    return out


def weekly_signal_days(days) -> list:
    """文档口径：weekly = 每周最后一个交易日。合成行情没有节假日，所以就是周五。"""
    return [day for day in days if day.weekday() == 4]


def quarter_signal_days(days) -> list:
    """文档口径：quarterly = 每季度最后一个交易日（合成日历没有节假日，就是 3/6/9/12 月最后一个工作日）。

    窗口最后一截那种"因为到头了才算季末"的日子不算信号日——它的委托没有第二天去执行，
    对账比的是"清单挂在那里没成交"这种边界，不是本轮要压的东西。
    """
    return [
        day
        for position, day in enumerate(days[:-1])
        if day.month in (3, 6, 9, 12) and days[position + 1].month != day.month
    ]


def fold_path(start: float, rate: float, days, folds: dict) -> tuple[list, list]:
    """按固定日涨幅走一条价格线，folds 是「索引 → 折算比例」：那天价格真实除以比例。

    开盘价在除权日跟着跳到新价位——否则开盘还留在折算前的价位上，参考价却是折算后的，
    两边会一致地把它当成涨跌停，这个场景就被涨跌停分支劫持了。
    """
    closes = [round(float(start), 3)]
    for position in range(1, len(days)):
        ratio = folds.get(position)
        step = closes[-1] / ratio if ratio else closes[-1] * (1.0 + rate)
        closes.append(round(float(step), 3))
    opens = [
        close if position == 0 or position in folds else closes[position - 1]
        for position, close in enumerate(closes)
    ]
    return closes, opens


def growth(start: float, rate: float, n: int) -> list[float]:
    """固定日涨幅的 n 根收盘价，长度可控（除权那一段要精确对齐天数）。"""
    out = [start]
    for _ in range(n - 1):
        out.append(out[-1] * (1.0 + rate))
    return out


def ref_bars(frames: dict) -> dict:
    return {symbol: bars_from_frame(frame) for symbol, frame in frames.items()}


class EngineRun:
    """引擎那一侧的一天：DayRecord 加上「当天各持仓的总成本」。

    规格 §3 要求逐日比**成本**，而 `DayRecord` 只带份额不带成本（成本在 `Account.positions` 里），
    所以这一段不走 `run_backtest`，改成自己逐日推进、每天把成本抄一份。
    """

    def __init__(self, records, costs) -> None:
        self.records = records
        self.costs = costs


def compare(run, ref_records, *, check_fills: bool = True) -> None:
    """逐日逐笔容差 0 比对；失败信息带上哪天、哪一项、两边各是多少。

    规格 §3 点名的六项都在这儿：现金、每只标的份额、成本、当日收盘净值、**累计收益率**、成交笔数。
    累计收益率取 `nav / 首日 nav − 1`（份额口径，资金进出只改份额不改净值，所以这个定义对
    实盘导入那段同样成立）；它是从两侧各自的 nav 推出的派生量，两边 nav 逐位相等时它必然
    逐位相等——列出来是为了把"比的是收益率"这件事写明，不是再加一道放宽容差。
    """
    records = run.records
    assert len(records) == len(ref_records), "两边的交易日数不一样"
    起点 = (records[0].nav, ref_records[0].nav)
    for position, (rec, ref) in enumerate(zip(records, ref_records, strict=True)):
        where = f"{ref.date}"
        assert f"{pd.Timestamp(rec.date):%Y-%m-%d}" == ref.date, where
        assert rec.cash == ref.cash, f"{where} 现金：引擎 {rec.cash}，参考 {ref.cash}"
        assert rec.equity == ref.equity, f"{where} 总资产：引擎 {rec.equity}，参考 {ref.equity}"
        assert rec.nav == ref.nav, f"{where} 净值：引擎 {rec.nav}，参考 {ref.nav}"
        assert rec.units == ref.units, f"{where} 份额：引擎 {rec.units}，参考 {ref.units}"
        收益 = (rec.nav / 起点[0] - 1.0, ref.nav / 起点[1] - 1.0)
        assert 收益[0] == 收益[1], f"{where} 累计收益率：引擎 {收益[0]}，参考 {收益[1]}"
        assert run.costs[position] == ref.cost, (
            f"{where} 持仓成本：引擎 {run.costs[position]}，参考 {ref.cost}"
        )  # fmt: skip
        assert rec.receivable == ref.receivable, (
            f"{where} 应收分红：引擎 {rec.receivable}，参考 {ref.receivable}"
        )  # fmt: skip
        assert dict(rec.positions) == ref.positions, (
            f"{where} 持仓：引擎 {dict(rec.positions)}，参考 {ref.positions}"
        )  # fmt: skip
        if not check_fills:
            continue
        assert len(rec.fills) == len(ref.fills), (
            f"{where} 成交笔数：引擎 {len(rec.fills)}，参考 {len(ref.fills)}"
        )
        engine_fills = [
            (f.symbol, f.side, f.quantity, f.price, f.amount, round(f.fees, 2)) for f in rec.fills
        ]
        ref_fills = [
            (f.symbol, f.side, f.quantity, f.price, f.amount, round(f.fees, 2)) for f in ref.fills
        ]
        assert engine_fills == ref_fills, f"{where} 成交：引擎 {engine_fills}，参考 {ref_fills}"


def run_engine(frames, actions, universe, costs, strategy, cash, config, days=DAYS):
    """逐日推进引擎（不用 `run_backtest`，理由见 `EngineRun`），顺带每天抄一份持仓成本。"""
    simulator = Simulator(make_market(frames, actions, days), universe, costs, strategy, config)
    account = Account.open(cash)
    records: list = []
    cost_rows: list[dict] = []
    for day in days:
        records.append(simulator.step(account, day))
        cost_rows.append({s: p.cost for s, p in account.positions.items()})
    return EngineRun(records, cost_rows)


def run_ref(
    bars, events, rule, cash, plan, *, t0=(), lookback=None, top_k=None, days=DAYS, fills=None
):
    """参考实现跑同一段：`plan` 是「信号日 → 目标权重」；给了 lookback 就改用动量选择。

    信号日两边都从 `plan` 的键来（`Scripted.is_signal_day` 就是 `day in plan`），
    所以固定权重那段不依赖交易日历；动量那段才需要 `quant_home` 把日历钉成"每周五"。
    `fills` 是「日期 → 报来的成交」，给了它就是实盘模式（参考实现也不自己撮合）。
    """
    ref = Reference(bars, events, list(days), rule, t0=t0, lookback=lookback)
    signals = set(weekly_signal_days(days))

    def weights_for(day):
        if lookback is not None:
            return ref.momentum_weights(day, lookback, top_k) if day in signals else None
        return dict(plan[day]) if day in plan else None

    fills_for = None
    if fills is not None:
        fills_for = lambda day: fills.get(f"{day:%Y-%m-%d}", [])  # noqa: E731 - 就是取一行
    return ref.run(days[0], days[-1], cash, weights_for, fills_for)


def broker_rule(costs) -> Rule:
    """把两边共享的那份费率**数值**搬进参考实现的 `Rule`（搬数字，不搬算法）。"""
    schedule = costs.fees["fund"]
    return Rule(
        commission_rate=schedule.commission_rate,
        commission_min=schedule.commission_min,
        stamp_duty_rate=schedule.stamp_duty_rate,
        transfer_fee_rate=schedule.transfer_fee_rate,
    )


def broker_fill(date: str, symbol: str, side: str, quantity: int, price: float, costs) -> tuple:
    """把「券商会报这一笔」同时做成引擎要的 `Fill` 和参考实现要的字典。

    数量与价格是用例给定的输入，不是两边各算一遍的结果；成交额与费用**由参考实现自己算**
    （`r9_reference.cents` / `fee_parts`），费率数值取自两边共享的那份 `CostModel` 配置。
    规格 §3 不许借被测的撮合代码，所以这里一个字不碰引擎的取整与费用函数（`quant.backtest.rules`
    里的那两个）。
    代价要写清楚：这一段两边拿的是同一组费用数字，**费用公式本身在这里不被交叉验证**——
    它由前面几段模拟撮合的对账覆盖（那里两边各自算费用、再逐笔比到分）。
    """
    rule = broker_rule(costs)
    amount = r9_reference.cents(quantity * price)
    commission, stamp_duty, transfer_fee = r9_reference.fee_parts(rule, side, amount)
    fill = Fill(
        date=date,
        symbol=symbol,
        side=side,
        quantity=quantity,
        price=float(price),
        amount=amount,
        commission=commission,
        stamp_duty=stamp_duty,
        transfer_fee=transfer_fee,
        source="broker",
    )
    reference = {
        "symbol": symbol,
        "side": side,
        "quantity": quantity,
        "price": float(price),
        "amount": amount,
        "fees": fill.fees,
    }
    return fill, reference


def run_engine_live(frames, actions, universe, costs, strategy, cash, config, policy, days=DAYS):
    """逐日推进引擎的实盘模式：每天都给一份成交清单（今天没成交就是空表，不是 `None`）。

    `policy(day, tickets, account)` 返回这一天报来的成交 `[(symbol, side, quantity, price), ...]`；
    `tickets` 是当天开盘前挂着的委托，`account` 是记账前的账户。用例用它把「卖出比当时可卖的多」
    「买入刚好差一点没到账的分红」这类边界卡在真实发生的那一天，而不是靠猜历史。
    返回（逐日记录、同一批成交的参考实现形式、记账前的账户快照）。
    """
    simulator = Simulator(make_market(frames, actions, days), universe, costs, strategy, config)
    account = Account.open(cash)
    imports: dict[str, list] = {}
    trace: dict[str, dict] = {}
    records: list = []
    cost_rows: list[dict] = []
    for day in days:
        date = f"{day:%Y-%m-%d}"
        tickets = [(o.symbol, o.side, o.quantity, o.close_position) for o in account.pending]
        pairs = [broker_fill(date, *item, costs=costs) for item in policy(day, tickets, account)]
        imports[date] = [reference for _, reference in pairs]
        trace[date] = {
            "tickets": tickets,
            "cash": account.cash,
            "receivable": account.receivable_total,
            "held": {s: (p.shares, p.sellable) for s, p in account.positions.items()},
        }
        records.append(simulator.step(account, day, broker_fills=[fill for fill, _ in pairs]))
        cost_rows.append({s: p.cost for s, p in account.positions.items()})
    return EngineRun(records, cost_rows), imports, trace


def test_参考实现不许import引擎代码() -> None:
    """对账的价值在于两套**独立**实现；把引擎 import 进来抄答案就什么都验不出来了。"""
    text = Path(r9_reference.__file__).read_text(encoding="utf-8")
    assert "import quant" not in text and "from quant" not in text, (
        "tests/r9_reference.py 里出现了 quant 的 import：它会跟着引擎一起错，交叉验证失效"
    )
    # 同一份纪律也要覆盖**用例自己准备输入**的那条路：实盘导入那段的成交额与费用如果借
    # `rules.round_money` / `rules.fees` 算，两边拿到的就是引擎口径的产物，比的是"引擎抄自己"。
    # 现在这两处由 `r9_reference.cents` / `fee_parts` 算（见 `broker_fill`），这里把它钉住。
    # 只查备输入的那几个函数——下面那条"费用公式两边逐项相等"的用例是要调 `rules.fees` 的。
    准备输入 = (
        inspect.getsource(broker_fill)
        + inspect.getsource(broker_rule)
        + inspect.getsource(run_engine_live)
        + inspect.getsource(
            test_实盘成交导入的记账与核销逐位一致
        )  # `policy` 在这里，它是报单的输入
    )
    assert "rules.round_money" not in 准备输入 and "rules.fees" not in 准备输入, (
        "用例不许再用引擎的取整/费用函数准备对账输入；要费用就调 r9_reference.fee_parts，"
        "想验证两边公式一致就走下面那条逐项相等的用例"
    )


@pytest.mark.parametrize("kind", ["fund", "stock"])
@pytest.mark.parametrize("side", [r9_reference.BUY, r9_reference.SELL])
@pytest.mark.parametrize(
    "amount",
    [
        0.0,
        1.0,
        4.99,
        5.0,
        20_000.0,
        20_000.004,
        9_999_999.996,
        # 半分钱的临界额：佣金/印花税正好落在 x.005。两边都是十进制 ROUND_HALF_UP，但构造
        # Decimal 的写法各写各的（引擎 `rules._decimal`，参考 `cents`）——这几个点用来证明
        # "写法不同而结果相同"，不是碰运气。
        20_020.0,  # fund 佣金 5.005
        24_020.0,  # fund 佣金 6.005
        10_010.0,  # stock 印花税 5.005
        20_010.0,  # stock 印花税 10.005
    ],
)
def test_费用公式在两边逐项相等_同一批输入各自算(kind, side, amount) -> None:
    """实盘导入那段把费用当**输入**喂给两边（同一组数字，不构成交叉验证）；这一条补上交叉验证。

    不是"借引擎算完再比"，而是同一份费率配置各自独立算一遍：引擎 `rules.fees` 对参考
    `r9_reference.fee_parts`，佣金 / 印花税 / 过户费逐项以及合计都到分，容差 0。
    覆盖最低佣金生效的临界额、四舍五入的两侧边界、以及印花税只在卖出这一支。
    """
    costs = make_costs()
    engine = rules.fees(kind, side, amount, costs)
    schedule = costs.fees[kind]
    ref_rule = Rule(
        commission_rate=schedule.commission_rate,
        commission_min=schedule.commission_min,
        stamp_duty_rate=schedule.stamp_duty_rate,
        transfer_fee_rate=schedule.transfer_fee_rate,
    )
    commission, stamp, transfer = r9_reference.fee_parts(ref_rule, side, amount)
    assert (engine.commission, engine.stamp_duty, engine.transfer_fee) == (
        commission,
        stamp,
        transfer,
    ), (
        f"{kind}/{side}/{amount}：引擎 {(engine.commission, engine.stamp_duty, engine.transfer_fee)}，参考 {(commission, stamp, transfer)}"
    )
    assert engine.total == r9_reference.fee_total(ref_rule, side, amount)  # fmt: skip


def test_动量轮动逐交易日与参考实现完全一致(quant_home) -> None:
    """3 只 ETF、70 个交易日、周频 top_k=2：选择、定仓、撮合、估值全链路对账。"""
    closes = {
        SYMBOLS[0]: trending(3.0, [0.006] * 24 + [-0.005] * 46),  # 前段冠军，后段转弱
        SYMBOLS[1]: trending(1.2, [0.003] * 70),  # 一直温和上涨
        SYMBOLS[2]: trending(5.0, [-0.004] * 30 + [0.008] * 40),  # 后段反超
    }
    frames = {symbol: frame(values) for symbol, values in closes.items()}
    result = run_engine(
        frames,
        {},
        make_universe(*SYMBOLS),
        make_costs(),
        EtfRotation(list(SYMBOLS), lookback=LOOKBACK, top_k=TOP_K, frequency="weekly"),
        50_000.0,
        SIM,
    )
    ref_records = run_ref(
        ref_bars(frames), {}, RULE, 50_000.0, {}, lookback=LOOKBACK, top_k=TOP_K
    )  # fmt: skip
    compare(result, ref_records)

    engine_days = [pd.Timestamp(rec.date) for rec in result.records if rec.signal is not None]
    assert engine_days == weekly_signal_days(DAYS), "信号日和『每周最后一个交易日』对不上"
    assert [pd.Timestamp(rec.date) for rec in ref_records if rec.signal is not None] == engine_days
    assert len(engine_days) >= 12, "信号日太少，这段对账没有说服力"
    fills = [f for rec in result.records for f in rec.fills]
    assert len(fills) >= 6, f"全程只有 {len(fills)} 笔成交，这段对账没有说服力"
    held = {tuple(sorted(rec.positions)) for rec in result.records if rec.positions}
    assert len(held) >= 2, f"全程只持有过同一组标的，没验到换仓：{held}"


def test_固定权重带现金缓冲与调仓带宽也逐位一致(quant_home) -> None:
    """引擎默认的 cash_buffer 1% 与 rebalance_band 5% 是带裁量的分支：带宽内不动、
    目标金额不足一手时留一手、零头不下单。这一段专门压它们。"""
    closes = {
        SYMBOLS[0]: trending(3.0, [0.010] * 70),  # 单价高，一手就占不少资金
        SYMBOLS[1]: trending(0.9, [0.004] * 70),
        SYMBOLS[2]: trending(4.5, [-0.002] * 70),
    }
    frames = {symbol: frame(values) for symbol, values in closes.items()}
    # 两段时间：前段有一只**买不起一手**（无持仓→留作现金），后段把它的权重压到 2%，
    # 让它变成「已持有但目标不足一手」→ 引擎留一手、把多出的整手卖掉（文档第 6 节）。
    early = {SYMBOLS[0]: 0.45, SYMBOLS[1]: 0.45, SYMBOLS[2]: 0.04}
    late = {SYMBOLS[0]: 0.02, SYMBOLS[1]: 0.55, SYMBOLS[2]: 0.40}
    Fridays = weekly_signal_days(DAYS)  # noqa: N806 - 合成日历里没有节假日，信号日就是那些周五
    plan = {
        **{day: dict(early) for day in Fridays[:4]},
        **{day: dict(late) for day in Fridays[4:]},
    }
    config = SimConfig(
        cash_buffer=0.01,
        rebalance_band=0.05,
        price_band=0.02,
        sell_band=None,
        min_carry_fraction=0.0,
        etf_buy_protection=False,
    )
    result = run_engine(
        frames,
        {},
        make_universe(*SYMBOLS),
        make_costs(),
        Scripted(plan),
        8_000.0,  # 资金小到「目标金额不足一手」真的会发生
        config,
    )
    rule = Rule(cash_buffer=0.01, rebalance_band=0.05, price_band=0.02)
    ref_records = run_ref(ref_bars(frames), {}, rule, 8_000.0, plan)
    compare(result, ref_records)

    notes = [str(note["reason"]) for rec in result.records for note in rec.rejected]
    assert any("不足一手" in n and "留作现金" in n for n in notes), (
        f"没走到『目标不足一手、无持仓就不买』那一支：{notes[:6]}"
    )
    assert any("不足一手" in n and "持仓保留" in n for n in notes), (
        f"没走到『已持有则留一手』那一支：{notes[:6]}"
    )
    held_a = {rec.positions.get(SYMBOLS[0]) for rec in result.records if rec.positions}
    assert 100 in held_a, f"留一手应当正好留 100 份：{sorted(x for x in held_a if x)}"
    quiet = [rec for rec in result.records if rec.signal is not None and not rec.orders]
    assert quiet, "调仓带宽没起作用：每个信号日都在下单"
    fills = [f for rec in result.records for f in rec.fills]
    assert len(fills) < 3 * len(plan), f"带宽内还在全换：{len(fills)} 笔"


def test_分红与份额折算逐位一致(quant_home) -> None:
    """现金分红：除息生效日按折算前份额记应收，第 dividend_lag 个交易日到账；
    1 拆 2：持仓向下取整到 1 份，**挂着的卖单**同步折算。价格线在除权日真的减半。"""
    split_day = DAYS[30]
    pre = growth(2.4, 0.004, INDEX[split_day])  # 除权日前一天（索引 29）还在旧价位
    post = growth(round(pre[-1] / 2.0, 3), 0.004, len(DAYS) - INDEX[split_day])
    frames = {
        SYMBOLS[0]: frame([*pre, *post]),
        SYMBOLS[1]: frame(growth(1.5, 0.002, len(DAYS))),
    }
    ex_div = DAYS[20]
    plan = {
        DAYS[5]: {SYMBOLS[0]: 0.5, SYMBOLS[1]: 0.5},
        DAYS[19]: {SYMBOLS[0]: 0.5, SYMBOLS[1]: 0.5},
        DAYS[29]: {SYMBOLS[0]: 0.25, SYMBOLS[1]: 0.5},  # 卖单挂在折算前一天
        DAYS[31]: {SYMBOLS[0]: 0.5, SYMBOLS[1]: 0.5},
        DAYS[45]: {},
    }
    actions = {SYMBOLS[0]: make_actions(SYMBOLS[0], [(ex_div, 0.05, 1.0), (split_day, 0.0, 2.0)])}
    result = run_engine(
        frames,
        actions,
        make_universe(SYMBOLS[0], SYMBOLS[1]),
        make_costs(),
        Scripted(plan),
        30_000.0,
        SIM,
    )
    events = {SYMBOLS[0]: [Event(ex_div, cash_per_share=0.05), Event(split_day, split_ratio=2.0)]}
    ref_records = run_ref(ref_bars(frames), events, RULE, 30_000.0, plan)
    compare(result, ref_records)

    assert any(rec.receivable > 0 for rec in result.records), "没造出应收分红"
    paid = [n for rec in result.records for n in rec.events if n["type"] == "dividend"]
    got = [n for rec in result.records for n in rec.events if "received" in n["type"]]
    splits = [n for rec in result.records for n in rec.events if n["type"] == "split"]
    assert paid and got and splits, (paid, got, splits)
    assert splits[0]["after"] == splits[0]["before"] * 2
    assert got[0]["amount"] == paid[0]["amount"], "到账金额与宣告金额对不上"


def test_停牌顺延与陈旧估值逐位一致(quant_home) -> None:
    """停牌那天：撮合够不着那行，委托顺延；收盘按上一个有行情日的收盘价估值并标 stale。"""
    frames = {
        SYMBOLS[0]: frame(trending(2.0, [0.004] * 70)),
        SYMBOLS[2]: frame(trending(1.0, [0.003] * 70)),
    }
    gap = DAYS[44]
    symbols = (SYMBOLS[0], SYMBOLS[2])
    engine_frames = {symbol: source.drop(index=gap) for symbol, source in frames.items()}
    # DAYS[40] 建仓（41 成交），DAYS[43] 再改权重：委托要等到 DAYS[44] 才执行，而那天正好停牌。
    plan = {DAYS[40]: {SYMBOLS[0]: 0.6, SYMBOLS[2]: 0.4}, DAYS[43]: {SYMBOLS[0]: 0.4, SYMBOLS[2]: 0.6},
            DAYS[48]: {}}  # fmt: skip
    result = run_engine(
        engine_frames,
        {},
        make_universe(*symbols, t0=(SYMBOLS[2],)),
        make_costs(),
        Scripted(plan),
        20_000.0,
        SIM,
    )
    ref_records = run_ref(
        bars_without(ref_bars(frames), gap), {}, RULE, 20_000.0, plan, t0=(SYMBOLS[2],)
    )  # fmt: skip
    compare(result, ref_records)

    on_gap = result.records[INDEX[gap]]
    assert set(on_gap.stale) == set(symbols), f"停牌那天两只都该按上一个收盘价估值：{on_gap.stale}"
    assert any("行情" in str(note.get("reason", "")) for note in on_gap.rejected), on_gap.rejected
    last_a = float(frames[SYMBOLS[0]].loc[DAYS[43], "close"])
    last_c = float(frames[SYMBOLS[2]].loc[DAYS[43], "close"])
    assert on_gap.equity == round(
        on_gap.cash
        + on_gap.receivable
        + on_gap.positions[SYMBOLS[0]] * last_a
        + on_gap.positions[SYMBOLS[2]] * last_c,
        4,
    )
    after = result.records[INDEX[DAYS[45]]]
    assert after.fills, "复牌第一天委托应当成交，否则这段没验到顺延接得上"


def test_开盘跌停卖不掉与成交量卡住的部分成交逐位一致(quant_home) -> None:
    """两个「该顺延」的分支：开盘即跌停的卖单必须原样挂着；成交量上限把买单切成部分成交、
    剩下的顺延。两边都照文档各自实现，逐位比才能证明规则真的写成了一致。"""
    frames = {
        SYMBOLS[0]: frame(trending(2.0, [0.004] * 70)),
        SYMBOLS[1]: frame(trending(1.5, [0.003] * 70)),
    }
    limit_day = DAYS[40]
    prev_close = float(frames[SYMBOLS[0]].loc[DAYS[39], "close"])
    frames[SYMBOLS[0]].loc[limit_day, "open"] = round(prev_close * 0.88, 3)
    symbols = (SYMBOLS[0], SYMBOLS[1])
    plan = {
        DAYS[35]: {SYMBOLS[0]: 1.0},  # 先建仓（36 成交），否则下面的清仓单无券可卖
        DAYS[39]: {},  # 清仓单：下一天开盘跌停，卖不掉
        DAYS[41]: {SYMBOLS[0]: 0.4, SYMBOLS[1]: 0.6},  # 跌停过了才卖得掉，再买回来
        DAYS[45]: {SYMBOLS[1]: 1.0},  # 满仓一只，卡成交量造部分成交
    }
    costs = make_costs(max_participation=2e-6)  # 1e9 × 2e-6：每天最多成交 2000 份
    result = run_engine(frames, {}, make_universe(*symbols), costs, Scripted(plan), 30_000.0, SIM)
    rule = Rule(cash_buffer=0.0, rebalance_band=0.0, price_band=0.02, max_participation=2e-6)
    ref_records = run_ref(ref_bars(frames), {}, rule, 30_000.0, plan)
    compare(result, ref_records)

    blocked = result.records[INDEX[limit_day]]
    assert any("跌停" in str(note.get("reason", "")) for note in blocked.rejected), blocked.rejected
    assert all(not (f.side == "sell" and f.symbol == SYMBOLS[0]) for f in blocked.fills), (
        f"开盘跌停当天不该卖出：{blocked.fills}"
    )
    fills = [f for rec in result.records for f in rec.fills]
    assert any(f.quantity == 2000 for f in fills), "没走到成交量卡住的部分成交"


def test_行情不足回看期时两边都不选(quant_home) -> None:
    """新上市不满 lookback + 1 根的标的，引擎不选；参考实现口径必须一致。"""
    closes = {
        SYMBOLS[0]: trending(3.0, [0.005] * 70),
        SYMBOLS[1]: trending(1.0, [0.009] * 70),  # 涨得更快，但第 40 个交易日才上市
    }
    frames = {symbol: frame(values) for symbol, values in closes.items()}
    joined = DAYS[40]
    frames[SYMBOLS[1]] = frames[SYMBOLS[1]].iloc[INDEX[joined] :]
    symbols = (SYMBOLS[0], SYMBOLS[1])
    result = run_engine(
        frames,
        {},
        make_universe(*symbols),
        make_costs(),
        EtfRotation(list(symbols), lookback=LOOKBACK, top_k=1, frequency="weekly"),
        20_000.0,
        SIM,
    )
    ref_records = run_ref(ref_bars(frames), {}, RULE, 20_000.0, {}, lookback=LOOKBACK, top_k=1)
    compare(result, ref_records)

    # 上市满 lookback + 1 根（索引 60）之后的第一个信号日是索引 64 那个周五，65 才成交
    early = {s for rec in result.records[:60] if rec.positions for s in rec.positions}
    assert early == {SYMBOLS[0]}, f"新标的行情还不够时应一直拿着老的：{early}"
    late = {s for rec in result.records[66:] if rec.positions for s in rec.positions}
    assert late == {SYMBOLS[1]}, f"新标的动量反超后两边都该换过去：{late}"


def test_第一个信号日之前两边都不下单(quant_home) -> None:
    """回看长度的最前端：行情不足时参考实现给空权重，引擎也不该有委托。"""
    frames = {SYMBOLS[0]: frame(trending(2.0, [0.004] * 70))}
    result = run_engine(
        frames,
        {},
        make_universe(SYMBOLS[0]),
        make_costs(),
        EtfRotation([SYMBOLS[0]], lookback=LOOKBACK, top_k=1, frequency="weekly"),
        20_000.0,
        SIM,
    )
    ref_records = run_ref(ref_bars(frames), {}, RULE, 20_000.0, {}, lookback=LOOKBACK, top_k=1)
    compare(result, ref_records)

    warmup = [day for day in weekly_signal_days(DAYS) if day < DAYS[LOOKBACK]]
    assert warmup, "场景没覆盖到『行情还不够』的信号日"
    for day in warmup:
        assert ref_records[INDEX[day]].signal == {}, f"{day} 行情不足却给出了权重"
        assert not result.records[INDEX[day]].orders, f"{day} 行情不足却下了单"
    after = [day for day in weekly_signal_days(DAYS) if day >= DAYS[LOOKBACK]]
    assert all(ref_records[INDEX[day]].signal == {SYMBOLS[0]: 1.0} for day in after), (
        "行情够了却没被选中，动量算错了"
    )


def test_参考实现自己的除权口径与文档一致() -> None:
    """参考实现的参考价与复权是它自己按文档推的，先把最容易读错的式子钉死：
    参考价 =（前收盘 − 每份现金）÷ 折算比例；复权是**后复权**（`方案.md`「算收益用后复权」），
    除权日之前一个字都不改，从除权日起按累计因子把价格放大——这样跨过除权日的那段涨幅里
    才含进分红，而窗口整段都在除权日之后时因子应当正好约掉。"""
    frames = {SYMBOLS[0]: frame(trending(2.0, [0.004] * 70))}
    ex = DAYS[20]
    ref = Reference(
        ref_bars(frames), {SYMBOLS[0]: [Event(ex, cash_per_share=0.05)]}, list(DAYS), RULE
    )
    prev_close = float(frames[SYMBOLS[0]].loc[DAYS[19], "close"])
    assert math.isclose(
        ref.reference_price(SYMBOLS[0], ex), prev_close - 0.05, rel_tol=0, abs_tol=1e-9
    )
    adjusted = ref.adjusted(SYMBOLS[0])
    assert math.isclose(adjusted[DAYS[19]], prev_close, rel_tol=0, abs_tol=1e-12), (
        "后复权不该动除权日之前的价格"
    )
    on_ex = float(frames[SYMBOLS[0]].loc[ex, "close"])
    assert adjusted[ex] > on_ex, f"除权日当天起应当被放大：{adjusted[ex]} vs {on_ex}"
    # 窗口跨过除权日（起点 DAYS[10]）：复权涨幅必须高于不复权涨幅
    score = ref.momentum(SYMBOLS[0], DAYS[30], LOOKBACK)
    raw = (
        float(frames[SYMBOLS[0]].loc[DAYS[30], "close"])
        / float(frames[SYMBOLS[0]].loc[DAYS[30 - LOOKBACK], "close"])
        - 1.0
    )
    assert score > raw, f"分红应当让复权涨幅高于不复权涨幅：{score} vs {raw}"
    # 窗口整段在除权日之后（起点 DAYS[25]）：同一个累计因子约掉
    tail = ref.momentum(SYMBOLS[0], DAYS[45], LOOKBACK)
    tail_raw = (
        float(frames[SYMBOLS[0]].loc[DAYS[45], "close"])
        / float(frames[SYMBOLS[0]].loc[DAYS[45 - LOOKBACK], "close"])
        - 1.0
    )
    assert math.isclose(tail, tail_raw, rel_tol=0, abs_tol=1e-12), (
        f"因子应当约掉：{tail} vs {tail_raw}"
    )


def test_长周期季度调仓与份额折算的成本也逐位一致(quant_home) -> None:
    """规格 §3 的 ref_fixed：固定权重 + quarterly + 330 个交易日，中途两次现金分红、
    一次 10 合 3（份额 ×0.3，零头舍去）与一次 1 拆 1.5（又打出一批零头）。
    零头持仓接着经历一次减仓（只能向下取整到整手、零头保留）和一次清仓（连零头一起卖掉），
    规格点名的**成本**也逐日比，并单独钉住"折算只改份额、不改总成本"这一条。
    """
    a, b, c = SYMBOLS
    div_a, merge, split_a, div_b = LONG[100], LONG[130], LONG[150], LONG[200]
    frames = {}
    for symbol, (start, rate, folds) in {
        a: (3.0, 0.0008, {130: 0.3, 150: 1.5}),  # 合股再拆股，价格跟着真实跳
        b: (0.9, 0.0015, {}),
        c: (4.6, -0.0006, {}),
    }.items():
        closes, opens = fold_path(start, rate, LONG, folds)
        frames[symbol] = frame(closes, opens=opens, days=LONG)
    quarters = quarter_signal_days(LONG)
    assert len(quarters) == 5, [f"{d:%Y-%m-%d}" for d in quarters]
    plan = {
        quarters[0]: {a: 0.4, b: 0.4, c: 0.2},
        quarters[1]: {a: 0.2, b: 0.5, c: 0.3},
        quarters[2]: {a: 0.1, b: 0.3, c: 0.6},  # 减仓：A 此时带着零头
        quarters[3]: {},  # 清仓：零头也必须一起卖掉
        quarters[4]: {a: 0.5, b: 0.5},
    }
    actions = {
        a: make_actions(a, [(div_a, 0.02, 1.0), (merge, 0.0, 0.3), (split_a, 0.0, 1.5)]),
        b: make_actions(b, [(div_b, 0.01, 1.0)]),
    }
    result = run_engine(
        frames,
        actions,
        make_universe(a, b, c),
        make_costs(),
        Scripted(plan),
        20_000.0,
        SIM,
        days=LONG,
    )
    events = {
        a: [
            Event(div_a, cash_per_share=0.02),
            Event(merge, split_ratio=0.3),
            Event(split_a, split_ratio=1.5),
        ],
        b: [Event(div_b, cash_per_share=0.01)],
    }
    ref_records = run_ref(ref_bars(frames), events, RULE, 20_000.0, plan, days=LONG)
    compare(result, ref_records)

    assert [pd.Timestamp(rec.date) for rec in result.records if rec.signal is not None] == quarters
    assert [rec.date for rec in ref_records if rec.signal is not None] == [
        f"{d:%Y-%m-%d}" for d in quarters
    ]

    # 折算日：只改份额，不改成本；这两天都不该有成交，否则比的是两件事
    at_merge, at_split = LONG_INDEX[merge], LONG_INDEX[split_a]
    for day_index, ratio in ((at_merge, 0.3), (at_split, 1.5)):
        assert not [f for f in result.records[day_index].fills if f.symbol == a], (
            f"{LONG[day_index]:%Y-%m-%d} 折算当天还混进了成交，下面的成本断言不成立"
        )
        assert result.records[day_index].positions[a] == int(
            math.floor(result.records[day_index - 1].positions[a] * ratio + 1e-9)
        )
        assert result.costs[day_index][a] == result.costs[day_index - 1][a], (
            f"{LONG[day_index]:%Y-%m-%d} 折算把成本改了"
        )

    odd = [
        (f"{pd.Timestamp(rec.date):%Y-%m-%d}", symbol, shares)
        for rec in result.records
        for symbol, shares in rec.positions.items()
        if shares % 100
    ]
    assert odd, "整个长周期没造出非整手持仓，零头那两条分支等于没压到"
    sells = [(rec, f) for rec in result.records for f in rec.fills if f.side == "sell"]
    assert any(f.quantity % 100 for _, f in sells), "清仓单没把零头一起卖掉"
    partial_odd = [
        (f"{pd.Timestamp(rec.date):%Y-%m-%d}", f.symbol, f.quantity)
        for rec, f in sells
        if f.quantity % 100 and rec.positions.get(f.symbol)
    ]
    assert not partial_odd, f"非清仓的卖出必须是整手：{partial_odd}"

    paid = [n for rec in result.records for n in rec.events if n["type"] == "dividend"]
    received = [n for rec in result.records for n in rec.events if "received" in n["type"]]
    assert len(paid) == 2 and len(received) == 2, (paid, received)
    fills = [f for rec in result.records for f in rec.fills]
    assert len(fills) >= 10, f"成交笔数太少，这段对账没有说服力：{len(fills)}"
    assert abs(result.records[-1].nav - 1.0) > 0.005, (
        f"全程净值几乎没动，行情做得不像话：{result.records[-1].nav}"
    )


def test_实盘成交导入的记账与核销逐位一致(quant_home) -> None:
    """规格 §3 的 `ref_live`：成交不是系统算出来的，是券商报来的，这一段比记账与核销。

    **两边对账压到的路径**（`compare` 逐日逐笔比到分，撮合规则.md 第 5 节，收尾接第 4 节）：
    - 买单只成交一部分 → 剩余数量顺延；整天一笔没报（确认无成交）→ 清单原样挂着，
      委托的日期、数量都不变；
    - 份额折算把挂着的买单一起折算，之后在新价位上成交；
    - 同一只当天报两笔卖出，第二笔只能先记当时可卖的部分、买入之后再记剩下的，
      金额与费用按数量拆、后一段取余数（两段合计与券商那一个数分毫不差）；
    - 清仓单分两天卖掉：第一天的未成交数量按剩下的持仓核销，第二天全部核销；
    - 导入的成交里有清单外的那笔（多报数量、或报了没挂过的标的）→ 两边都按"核销完所有挂单之后
      剩下的份数"认定，(日期, 标的, 方向, 份数) 逐笔一致；
    - 真实的买入动用账面未到账的分红 → 两边按各自的实现把应收转成现金，现金/份额逐位对齐。

    **只有引擎单边断言、不算对账证据的两处**（回归锁：钉住文案与标记，参考实现里没有对应物，
    `compare` 也不比 `rejected` / `events` / `deferred`——不要把它们读成"两边一致"）：
    - 第二天只补到「差 100 份」时，收盘后按 `min_carry_fraction` 放弃并写明理由；
    - 动用应收分红时引擎在 `events` 里打 `early` 标记（对账只保证两边的现金与份额相等）。
    清单以外的成交以前也在这份名单里（`r9_reference._book_live` 没有清单外那一支，两边比不了，
    矩阵 §8.7 第 7 条）；本轮补上之后它进的是上面那条对账路径，见本用例末尾的逐笔比对。

    口径边界：报来的数量与价格取自引擎自己的清单与账户状态（`policy` 的入参），所以这一段对的是
    记账、核销、跨段拆分；「目标权重 → 委托」那一步由前面几段模拟撮合的对账覆盖，不在这里重复。
    费用与取整在本段是**两边共享的输入**（由 `r9_reference` 自己算，不借引擎），公式本身的一致性
    由 `test_费用公式在两边逐项相等_同一批输入各自算` 那条单独交叉验证。
    """
    a, b, c = SYMBOLS
    days = DAYS
    cost_model = make_costs()
    closes_a, opens_a = fold_path(4.30, 0.0008, days, {22: 1.5})
    frames = {
        a: frame(closes_a, opens=opens_a, days=days),
        b: frame(trending(0.92, [0.0012] * len(days), days=days), days=days),
        c: frame(trending(4.62, [-0.0005] * len(days), days=days), days=days),
    }
    div_a, fold_a, div_c = days[6], days[22], days[35]
    actions = {
        a: make_actions(a, [(div_a, 0.12, 1.0), (fold_a, 0.0, 1.5)]),
        c: make_actions(c, [(div_c, 0.15, 1.0)]),
    }
    events = {
        a: [Event(div_a, cash_per_share=0.12), Event(fold_a, split_ratio=1.5)],
        c: [Event(div_c, cash_per_share=0.15)],
    }
    keep = {a: 0.4, b: 0.4, c: 0.2}
    exit_a = {a: 0.0, b: 0.6, c: 0.4}  # a 的目标归零 → 清仓单（分两天卖掉）
    back = {a: 0.45, b: 0.35, c: 0.2}  # a 重新进场：买单挂在折算前一天
    Fridays = weekly_signal_days(days)  # noqa: N806 - 合成行情没有节假日，信号日就是周五
    plan = {
        Fridays[0]: dict(keep),
        Fridays[1]: dict(keep),
        Fridays[2]: dict(exit_a),  # 清仓单在第 15、16 两天分两笔卖掉
        Fridays[3]: dict(back),  # a 的买单挂在折算（第 22 天）前一天，第 23 天成交一半
        **{day: dict(back) for day in Fridays[4:]},
    }
    config = SimConfig(
        cash_buffer=0.01,
        rebalance_band=0.05,
        price_band=0.02,
        sell_band=None,
        dividend_lag=7,
        min_carry_fraction=0.05,
        etf_buy_protection=False,
    )
    rule = Rule(
        cash_buffer=0.01,
        rebalance_band=0.05,
        price_band=0.02,
        dividend_lag=7,
        min_carry_fraction=0.05,
    )
    buy, sell = rules.BUY, rules.SELL

    def lots(value: float) -> int:
        return int(value) // 100 * 100

    def policy(day, tickets, account):
        pos = INDEX[day]
        want = {(symbol, side): quantity for symbol, side, quantity, _ in tickets}
        held = account.positions
        opening = {symbol: float(frames[symbol].open.iloc[pos]) for symbol in SYMBOLS}

        def quote(symbol: str, side: str, quantity: int) -> tuple:
            return (symbol, side, quantity, opening[symbol])

        if pos == 5:  # a 只成交三成，c 一份都没买到
            out = []
            if (a, buy) in want:
                out.append(quote(a, buy, lots(want[(a, buy)] * 0.3)))
            if (b, buy) in want:
                out.append(quote(b, buy, want[(b, buy)]))
            return out
        if pos == 6:  # a 补到「只差 100 份」，那 100 份收盘后按剩余金额太小放弃；c 一次买满
            out = []
            if want.get((a, buy), 0) > 100:
                out.append(quote(a, buy, want[(a, buy)] - 100))
            if (c, buy) in want:
                out.append(quote(c, buy, want[(c, buy)]))
            return out
        if pos in (12, 40):  # 分红已宣告、还没到账：这笔买入刚好要动用它
            total = account.receivable_total
            price = opening[b]
            if total <= 0:
                return []

            def cost(quantity: int) -> float:
                amount = r9_reference.cents(quantity * price)
                return amount + r9_reference.fee_parts(broker_rule(cost_model), buy, amount)[0]

            quantity = lots((account.cash + total * 0.5) / price)
            while quantity >= 100 and cost(quantity) > account.cash + total * 0.5:
                quantity -= 100
            return [quote(b, buy, quantity)] if quantity else []
        if pos == 15:
            out = []
            state = held.get(b)
            if state is not None and state.sellable >= 200:
                # 券商在同一只当天可卖的 ETF 上报了两笔卖出：第二笔当时只有 100 份可卖，
                # 剩下的 300 份要等这一刻的买入记进去才记得下——于是这笔成交分两段记账。
                out.append(quote(b, sell, state.sellable - 100))
                out.append(quote(b, sell, 400))
                out.append(quote(b, buy, 1000))
            if want.get((a, sell), 0) >= 200:  # 清仓单只卖掉一半
                out.append(quote(a, sell, lots(want[(a, sell)] * 0.5)))
            return out
        if pos == 16 and (a, sell) in want:  # 清仓单剩下的部分：这一天核销干净
            return [quote(a, sell, want[(a, sell)])]
        if pos == 23:  # 第 22 天 1 拆 1.5 把挂着的买单也折算了，在新价位上成交一半
            quantity = want.get((a, buy), 0)
            if not quantity:
                return []
            return [quote(a, buy, lots(min(quantity * 0.5, account.cash / opening[a])))]
        return []  # 其余日子券商报告「今天没有成交」

    result, imports, trace = run_engine_live(
        frames,
        actions,
        make_universe(a, b, c, t0=(b,)),
        cost_model,
        Scripted(plan),
        20_000.0,
        config,
        policy,
        days=days,
    )
    ref_records = run_ref(
        ref_bars(frames), events, rule, 20_000.0, plan, t0=(b,), days=days, fills=imports
    )
    compare(result, ref_records)

    def stamp(position: int) -> str:
        return f"{days[position]:%Y-%m-%d}"

    reasons = [str(note["reason"]) for rec in result.records for note in rec.rejected]
    assert any("实际没有成交完，其余顺延" in r for r in reasons), reasons[:8]
    assert any("剩余金额太小，放弃" in r for r in reasons), reasons[:8]
    assert any("实际没有成交完" in r and "剩余金额太小" in r for r in reasons), (
        f"同一笔委托的两条说明没有并到一条里：{reasons[:8]}"
    )
    assert any("计划外的成交" in r for r in reasons), reasons[:8]

    # 清单外成交逐笔对账。第 9 轮时这一支只有引擎单边断言——参考实现根本没有清单外那条分支
    # （`R9_fault_matrix.md` §8.7 第 7 条），所以两边比不了，只能各自喊一句。本轮补上之后，
    # 比的是 (日期, 标的, 方向, 份数) 这个集合本身：容差 0，不是"两边都出现过几次"就算过。
    引擎清单外 = {
        (
            f"{pd.Timestamp(rec.date):%Y-%m-%d}",
            str(note["symbol"]),
            str(note["side"]),
            int(note["quantity"]),
        )
        for rec in result.records
        for note in rec.rejected
        if "计划外的成交" in str(note["reason"])
    }
    参考清单外 = {
        (ref.date, *code.split("/")[1:3], int(code.split("/")[3]))
        for ref in ref_records
        for code in ref.deferred
        if code.startswith("outside/")
    }  # fmt: skip
    assert 引擎清单外, "这一段的导入没造出清单外成交，下面的比对是空的"
    assert 引擎清单外 == 参考清单外, (
        f"清单外成交两边不一致：只有引擎有 {sorted(引擎清单外 - 参考清单外)}，"
        f"只有参考实现有 {sorted(参考清单外 - 引擎清单外)}"
    )

    early = [
        event
        for rec in result.records
        for event in rec.events
        if event["type"] == "dividend_received" and event.get("early")
    ]
    assert len(early) == 2, f"分红提前到账只该发生两次：{early}"
    assert all(event["amount"] > 0 for event in early), early

    # 第一天没买到的 c，第二天还挂着同一笔委托
    assert (c, buy) in {(t[0], t[1]) for t in trace[stamp(6)]["tickets"]}, trace[stamp(6)]
    # 整天没报成交：委托一字不变地留到第二天
    assert trace[stamp(21)]["tickets"] and trace[stamp(21)]["tickets"] == trace[stamp(22)][
        "tickets"
    ], (trace[stamp(21)], trace[stamp(22)])  # fmt: skip
    # 折算把挂着的买单一起折算（同比例折算后向下取整到整手）
    before = {t[:2]: t[2] for t in trace[stamp(22)]["tickets"]}
    after = {t[:2]: t[2] for t in trace[stamp(23)]["tickets"]}
    assert (a, buy) in before and before[(a, buy)] % 100 == 0, before
    assert after[(a, buy)] == lots(math.floor(before[(a, buy)] * 1.5 + 1e-9)), (before, after)

    # 两笔卖出合计超过当时可卖的数量——第二笔必然分了两段记
    sells_b = sum(
        f["quantity"] for f in imports[stamp(15)] if f["symbol"] == b and f["side"] == sell
    )
    assert sells_b > trace[stamp(15)]["held"][b][1], (sells_b, trace[stamp(15)])
    booked_15 = [(f.symbol, f.side, f.quantity) for f in result.records[15].fills]
    assert booked_15.count((b, sell, 400)) == 1, booked_15
    assert result.records[16].positions.get(a) in (None, 0), result.records[16].positions

    fills = [f for rec in result.records for f in rec.fills]
    assert len(fills) >= 12, (
        f"七个安排成交的日子加起来该有 12 笔，实际 {len(fills)} 笔——用例没按设计走到"
    )
    assert {f.source for f in fills} == {"broker"}, "实盘那一段的成交必须都标成 broker"
    assert abs(result.records[-1].nav - 1.0) > 0.005, result.records[-1].nav
