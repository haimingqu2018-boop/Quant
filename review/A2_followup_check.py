"""评审 A2 之后的补充核对（这份是我写的，不是评审写的）。

评审指出三处文字与引擎不符，引擎随后改了：买单按整手下单、「买不起一手」含佣金、
已持有而目标不足一手时留一手。前两条评审的独立实现里本来就有开关；第三条的最终做法（留一手）
在评审的实现里没有，这里只改写它的 signal 里那一个分支（标了「改动」的几行），其余原样复用，
然后在评审的 600 个随机场景上再对一遍。

用法：.venv/Scripts/python.exe review/A2_followup_check.py
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))

import A2_independent_backtest as a2  # noqa: E402

from quant.config import load_costs, load_universe  # noqa: E402
from quant.market import MarketData  # noqa: E402


class Final(a2.Indep):
    """评审的独立实现，只把「已持有、目标不足一手」改成最终的规则：留一手。"""

    def signal(self, day, equity):
        held = sorted(s for s, q in self.shares.items() if q > 0)
        weights = self.strategy.target_weights(self.market.view(day), held)
        investable = equity * (1 - self.p.cash_buffer)
        frozen = [s for s in held if self.bar(s, day) is None]
        orders = [o for o in self.orders if o["symbol"] in frozen]
        for s in sorted(set(held) | set(weights)):
            if s in frozen:
                continue
            w = a2.dec(weights.get(s, 0.0))
            q = self.shares.get(s, 0)
            if w <= 0:
                if q > 0:
                    orders.append({"symbol": s, "side": "sell", "qty": q, "clear": True})
                continue
            close = self.bar(s, day)[3]
            if q > 0 and abs(q * close / equity - w) < self.p.rebalance_band:
                continue
            target = a2.floor_lot(investable * w / close + self.reading.lot_tolerance)
            if target < a2.LOT:
                target = min(q, a2.LOT)  # 改动：没有持仓不买；已经持有的留一手
            diff = target - q
            qty = a2.floor_lot(abs(diff))
            if qty > 0:
                side = "buy" if diff > 0 else "sell"
                orders.append({"symbol": s, "side": side, "qty": qty, "clear": False})
        self.orders = orders


def main() -> None:
    universe, costs = load_universe(), load_costs()
    market = MarketData.load(universe, until=a2.END)
    trading_days = market.trading_days
    calendar_days = [
        d for d in trading_days if pd.Timestamp("2014-10-08") <= d <= pd.Timestamp("2015-06-30")
    ]
    # 第三版文字的读法，加上引擎取整到整手时的浮点容差（评审报告 2.8：这一条是引擎对）
    reading = replace(a2.V3, lot_tolerance=Decimal("0.0000001"))
    assert reading.one_lot_includes_fee and reading.signal_buy_floor_lot
    identical, differing, fills = 0, [], 0
    for seed in range(1, 601):
        scenario = a2.random_scenario(seed, universe, calendar_days)
        scenario_market = a2.make_market(
            universe, trading_days, scenario["bars"], scenario["actions"]
        )
        days, cash = scenario["days"], scenario["cash"]
        engine = a2.run_engine_stepwise(
            scenario_market, universe, costs, a2.Scripted(scenario["plan"]), days, cash, None
        )
        fills += sum(len(r["fills"]) for r in engine)
        sim = Final(
            scenario_market, universe, costs, a2.Scripted(scenario["plan"]), days[0], days[-1], cash,
            reading,
        )  # fmt: skip
        sim.run()
        result = a2.compare(sim, engine, max_examples=2)
        if result["identical"]:
            identical += 1
        else:
            differing.append({"seed": seed, "first_diff": result.get("first_diff")})
    out = {"scenarios": 600, "identical": identical, "engine_fills": fills, "differing": differing}
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    target = Path(__file__).parent / "A2_followup_check.json"
    target.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
