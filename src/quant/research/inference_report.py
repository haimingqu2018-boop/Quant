"""把 `inference.py` 的统计量组装成一节人能读懂的报告。

研究流程与 `quant inference` 共用这里的 `analyse()`：**同一份输入必须给同一串数字**，
所以这里不允许有「报告里再算一遍」的代码——所有数字都来自 inference。

每个结论打包成一个 Block：

    标题 / 它回答什么问题 / 它不回答什么问题 / 若干行「指标 → 值」/ 原始数字

数据不够时 Block 的状态是 `insufficient`，报告会明写「数据不足：原因」，而不是省掉这一节、
也不是拿 0 顶上。这一条是本轮的完成标准之一。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from quant.backtest import metrics
from quant.research import inference as inf

Q = metrics.TRADING_DAYS_PER_YEAR
STATUS_LABEL = {"ok": "已计算", "insufficient": "数据不足", "error": "计算失败"}


@dataclass
class Block:
    key: str
    title: str
    answers: str
    limits: str
    rows: list[tuple[str, str]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    note: str = ""

    def fail(self, exc: Exception, hint: str = "") -> Block:
        # NotEnoughData 是数据不足；其他 ValueError 是参数错误，归为计算失败
        self.status = "insufficient" if isinstance(exc, inf.NotEnoughData) else "error"
        self.rows = [(STATUS_LABEL[self.status], f"{exc}")]
        self.raw = {"reason": str(exc), "kind": type(exc).__name__}
        if hint:
            self.note = hint
        return self

    @property
    def usable(self) -> bool:
        return self.status == "ok"


def _guard(block: Block, fn) -> Block:
    """跑一段计算，任何「数据不足 / 参数不合法」都变成明写的状态，不向外抛。"""
    try:
        fn()
    except (inf.NotEnoughData, ValueError, ZeroDivisionError) as exc:
        block.fail(exc)
    return block


def _pct(value: float, digits: int = 2) -> str:
    return "-" if value is None or value != value else f"{value:.{digits}%}"


def _num(value: float, digits: int = 3) -> str:
    return "-" if value is None or value != value else f"{value:.{digits}f}"


def _prob(value: float) -> str:
    if value is None or value != value:
        return "-"
    if value >= 0.999:
        return "≥ 99.9%"
    if value <= 0.001:
        return "≤ 0.1%"
    return f"{value:.1%}"


def _jsonable(value):
    if isinstance(value, np.ndarray):
        return _jsonable(value.tolist())
    if isinstance(value, (np.floating, np.integer)):
        return value.item()
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None if value != value else ("inf" if value > 0 else "-inf")
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _drop_arrays(raw: dict) -> dict:
    """原始数字里丢掉长数组（自助样本、逐列收益），只留能进 JSON 复核的标量与小向量。"""
    out = {}
    for key, value in raw.items():
        if isinstance(value, np.ndarray) and value.size > 40:
            continue
        if key in {
            "oos_returns",
            "logits",
            "first_indices",
            "series",
            "rho",
            "corr",
            "eigenvalues",
        }:
            continue
        out[key] = _jsonable(value)
    return out


# --------------------------------------------------------------------- 各项统计


def block_single(series: pd.Series, chosen_label: str, sr_floor: float = 0.0) -> Block:
    block = Block(
        "single",
        f"单次回测本身有多可信：{chosen_label}",
        "只回答一个问题：假设这辈子只看过这一条收益曲线，它的夏普比率大于 0（和大于门槛）的概率有多大。",
        "不回答「换一批参数还会不会这么好看」。这一条完全不考虑你试了多少组参数，所以它一定比 DSR 乐观。",
    )

    def run():
        r = series.to_numpy(float)
        mom = inf.moments(r)
        se = inf.sharpe_se(r)
        lo = inf.annualized_sharpe_lo(r)
        hac = inf.sharpe_se_hac(r)
        sr, t = mom["SR"], mom["T"]
        block.raw.update({"T": t, "moments": mom, "se": se, "lo": lo, "hac": hac})
        block.rows.append(("每期夏普 / 年化夏普", f"{_num(sr)} / {_num(sr * math.sqrt(Q), 2)}"))
        block.rows.append(("夏普比率的标准误（Mertens）", _num(se["mertens"])))
        block.rows.append(
            (
                "　其中 iid 正态版 / 差多少",
                f"{_num(se['iid_normal'])}；HAC（L={hac['L']}）{_num(hac['SE'])}——"
                "三者接近说明自相关和偏度峰度没有改变结论的量级",
            )
        )
        block.rows.append(
            (
                "Lo 的 η(q)（自相关把有效样本缩了多少）",
                f"{_num(lo['eta'], 1)}（滞后 1 阶自相关 {_num(lo['lag1'], 3)}，"
                f"{'显著' if abs(lo['lag1']) > lo['lag1_sig'] else '不显著'}）",
            )
        )
        psr0 = inf.psr(sr, t, mom["skew"], mom["kurt"], 0.0)
        psr_floor = inf.psr(sr, t, mom["skew"], mom["kurt"], sr_floor) if sr_floor else None
        need = inf.min_trl(sr, mom["skew"], mom["kurt"], 0.0)
        block.raw["psr"] = {"vs_zero": psr0, "vs_floor": psr_floor, "sr_floor": sr_floor}
        block.raw["min_trl"] = need
        block.rows.append(("PSR：真夏普 > 0 的概率", _prob(psr0)))
        if psr_floor is not None:
            block.rows.append(
                (f"PSR：真夏普 > {_num(sr_floor, 2)}（每期）的概率", _prob(psr_floor))
            )
        if math.isinf(need):
            block.rows.append(
                (
                    "MinTRL：要让 PSR 达到 95% 需要的交易日数",
                    "无穷——观测到的夏普没超过门槛，加多少数据都没用",
                )
            )
        else:
            block.rows.append(
                (
                    "MinTRL：要让 PSR 达到 95% 需要的交易日数",
                    f"{need:,.0f} 个交易日（约 {need / Q:.1f} 年；实际只有 {t:,} 天，"
                    f"{'够' if t >= need else f'差 {need - t:,.0f} 天'}）",
                )
            )
        naive = inf.naive_t_test(r)  # 检验的是「日均收益 > 0」，等价于假设只看过这一个配置
        block.raw["naive_t"] = naive
        block.rows.append(
            (
                "最朴素的 t 检验（常被人拿来当结论）",
                f"t={_num(naive['t'], 2)}，p={naive['p']:.3f}——它假设收益独立同分布，上面的 η 就是它的偏差来源",
            )
        )

    return _guard(block, run)


def block_trials(grid: pd.DataFrame, chosen: str | None, n_trials_total: int | None) -> Block:
    block = Block(
        "trials",
        "把试过的参数一起算进去：DSR",
        "回答：在你看过的这 N 组参数里，「最好那一组」的夏普有多少是挑出来的、有多少是真本事。",
        "不回答策略的经济学理由是否成立；N 只能数到你留下的试验记录，脑子里试过没记下来的那些数不进去（所以它偏低）。",
    )

    def run():
        ts = inf.trials_sharpe(grid.to_numpy(float))
        eff = inf.effective_trials(ts["corr"])
        names = list(grid.columns)
        target = chosen if chosen in names else names[ts["best"]]
        col = grid[target].to_numpy(float)
        mom = inf.moments(col)
        picked_best = chosen not in names
        dsr_grid = inf.dsr(mom["SR"], mom["T"], mom["skew"], mom["kurt"], ts["V"], ts["n_trials"])
        block.raw = {
            "trials_sharpe": {k: v for k, v in ts.items() if k != "corr"},
            "effective_trials": eff,
            "target": target,
            "dsr_grid": dsr_grid,
        }
        block.rows.append(("参与推断的参数组合数 N", f"{ts['n_trials']}（列：{'、'.join(names)}）"))
        block.rows.append(
            ("各组合夏普的方差 V（每期）", f"{ts['V']:.6f}，标准差 {_num(math.sqrt(ts['V']))}")
        )
        block.rows.append(("有效试验数 N̂（平均相关插值）", _num(eff["mean_corr_method"], 2)))
        block.rows.append(("有效试验数 N̂（特征值参与率）", _num(eff["participation"], 2)))
        block.rows.append(("报告主值用的 N", f"{ts['n_trials']}（最保守：等于组合数）"))
        block.rows.append(("期望的最大夏普（纯运气，每期）", _num(dsr_grid["SR0"])))
        block.rows.append(("DSR：扣掉运气之后真夏普 > 0 的概率", _prob(dsr_grid["DSR"])))
        if n_trials_total is not None and n_trials_total > ts["n_trials"]:
            wide = inf.dsr(mom["SR"], mom["T"], mom["skew"], mom["kurt"], ts["V"], n_trials_total)
            block.raw["dsr_all_trials"] = wide
            block.rows.append(
                (f"同样用试验日志里的全部 {n_trials_total} 次算 DSR", _prob(wide["DSR"]))
            )
            block.note = (
                f"试验日志里共 {n_trials_total} 次回测，比这张矩阵的 {ts['n_trials']} 列多——"
                "多出来的那些只留下汇总指标、没有逐日收益，不参与矩阵，但要计入 N（宁多勿少）。"
            )
        if picked_best:
            block.note += " 没有指定选定配置，这里对的是矩阵里夏普最高的那一列，属于事后选择，读 DSR 时要记住这一点。"

    return _guard(block, run)


def block_pbo(grid: pd.DataFrame, splits: list[int]) -> Block:
    block = Block(
        "pbo",
        "回测过拟合概率 PBO",
        "回答：把这段历史反复切成「训练一半 / 检验一半」，在训练段里挑出来的最优参数，有多大概率在检验段里连中游都排不到。",
        "不回答具体某一次回测的可信度，也不给置信区间——那些 logit 来自同一份数据的重排，高度相关，算不出标准误（所以这里不给区间）。",
    )

    def run():
        array = grid.to_numpy(float)
        results = {}
        for s in splits:
            got = inf.pbo_cscv(array, S=s)
            results[s] = got
            block.rows.append(
                (
                    f"S={s}（{got['T_used']} 天，丢掉最早的 {got['T_dropped']} 天，{got['combos']} 种切法）",
                    f"PBO={_prob(got['PBO'])}；样本内最优在样本外平均排第 {_num(got['lambda_mean'], 2)} 位（λ 均值）；"
                    f"样本外为负的概率 {_prob(got['best_out_sr_negative'])}",
                )
            )
        block.raw = {
            "splits": {
                str(s): {k: v for k, v in g.items() if k != "logits"} for s, g in results.items()
            },
            "no_standard_error": "C(S,S/2) 个 logit 不是独立样本，不给 PBO 的标准误；跨数据的散布见 review/U3_research_methods.md §4",
        }

    return _guard(block, run)


def block_bootstrap(series: pd.Series, chosen_label: str, B: int, seed: int) -> Block:
    block = Block(
        "bootstrap",
        f"这段历史的抽样误差有多大：平稳自助（{chosen_label}）",
        "回答：如果这段行情以另一种顺序重演（保持短周期的依赖结构），年化收益、夏普、最大回撤会散布在什么范围。",
        "不回答未来。自助法里没有「策略以后还会不会有效」这件事，它只是把同一段数据重排；样本量就这么多，区间就是这么宽。",
    )

    def run():
        r = series.to_numpy(float)
        length = inf.block_length(r)
        block.raw["block_length"] = length
        block.rows.append(
            (
                "推荐平均块长 b",
                f"{_num(length['b'], 1)} 天（由收益一阶自相关 {_num(length['rho_returns'], 3)} 与 "
                f"收益绝对值的一阶自相关 {_num(length['rho_abs'], 3)} 取大，下限 5、上限 T/10={length['T'] // 10}）",
            )
        )
        for tag, b in (("b", length["b"]), ("b/2", length["b"] / 2), ("2b", length["b"] * 2)):
            # 推荐 b 落在下限 5 时，b/2 会掉到 <5，stationary_bootstrap 会拒；
            # 这里跳过并明确写出来，不让整个 block 变 error
            if b < 5.0:
                block.rows.append(
                    (
                        f"块长 {tag}（{_num(b, 1)} 天）",
                        "跳过——b 已到 floor_b=5（一周交易日）的下限，b/2 无意义",
                    )
                )
                continue
            got = inf.stationary_bootstrap(r, b=b, B=B, seed=seed)
            key = f"b_{tag}"
            block.raw[key] = {k: v for k, v in got.items() if k not in {"first_indices"}}
            lo_a, hi_a = got["annual_return"]["ci95"]
            lo_s, hi_s = got["sharpe_annual"]["ci95"]
            lo_d, hi_d = got["max_drawdown"]["ci95"]
            block.rows.append(
                (
                    f"块长 {tag}（{_num(b, 1)} 天）",
                    f"年化收益 [{_pct(lo_a)}, {_pct(hi_a)}]、夏普 [{_num(lo_s, 2)}, {_num(hi_s, 2)}]、"
                    f"最大回撤 [{_pct(lo_d, 1)}, {_pct(hi_d, 1)}]（95% 分位）",
                )
            )
        nav = (1.0 + pd.Series(r, index=series.index)).cumprod()
        point = metrics.summarize(nav)
        block.raw["point"] = {k: point[k] for k in ("annual_return", "sharpe", "max_drawdown")}
        block.rows.append(
            (
                "实际样本点值（对照）",
                f"年化 {_pct(point['annual_return'])}、夏普 {_num(point['sharpe'], 2)}、"
                f"最大回撤 {_pct(point['max_drawdown'], 1)}",
            )
        )

    return _guard(block, run)


def block_walk_forward(grid: pd.DataFrame, W: int, H: int) -> Block:
    block = Block(
        "walk_forward",
        "滚动再选参：参数自己站不站得住",
        "回答：只用过去的数据选参数、在紧接着的未来执行，这样一路做下来，样本外拼起来的成绩是多少、选中的参数稳不稳。",
        "不回答「这个策略在全样本上有多好」——它故意只用过去，所以数字通常比全样本回测差，这是代价不是缺陷。",
    )

    def run():
        array = grid.to_numpy(float)
        names = list(grid.columns)
        results = {}
        for mode in ("anchored", "rolling"):
            got = inf.walk_forward(array, W=W, H=H, mode=mode)
            results[mode] = {k: v for k, v in got.items() if k != "oos_returns"}
            picks = [names[i] for i in got["picks"]]
            block.rows.append(
                (
                    f"{mode}（训练窗 {W} 天、测试窗 {H} 天，共 {len(got['segments'])} 段、{got['oos_T']} 个样本外交易日）",
                    f"样本外拼接后：年化 {_pct(got['annual_return'])}、夏普 {_num(got['sharpe_annual'], 2)}、"
                    f"最大回撤 {_pct(got['max_drawdown'], 1)}；换参 {got['changes']} 次；选中 {'、'.join(picks)}",
                )
            )
        anchor, roll = results["anchored"], results["rolling"]
        gap = abs(anchor["sharpe_annual"] - roll["sharpe_annual"])
        block.raw = {"modes": results, "gap": gap}
        if gap > 0.25:
            block.note = (
                f"锚定式与滚动式的样本外夏普差了 {gap:.2f}，这不是巧合：两种切法用的是同一段行情、同样的规则，"
                "差这么多说明结论取决于训练窗从哪一年开始，也就是参数不稳定。"
            )
        elif anchor["changes"] >= max(2, len(anchor["picks"]) - 1):
            block.note = "样本外几乎每段都在换参数，说明最优参数一直在漂。"

    return _guard(block, run)


def block_rc(grid: pd.DataFrame, bench: pd.Series, B: int, seed: int) -> Block:
    block = Block(
        "rc",
        "相对基准的整体检验（White Reality Check）",
        "回答：网格里最好的那个配置，相对无摩擦等权基准的超额收益，是不是「挑过之后仍然显著」。原假设是所有配置都没有超额。",
        "不回答最好的配置比第二好的配置好多少；也不替代对策略经济逻辑的判断。基准本身每日再平衡且零费用，偏乐观，所以这个检验偏严。",
    )

    def run():
        joined = pd.concat([grid, bench.rename("__bench__")], axis=1)
        # 检查日期对齐：基准与网格的日期必须完全一致，不能静默丢弃不匹配的行
        if joined.isna().any().any():
            missing_grid = joined[joined.columns[:-1]].isna().any().sum()
            missing_bench = joined["__bench__"].isna().sum()
            raise ValueError(
                f"基准与网格日期不对齐：网格缺 {missing_grid} 天，基准缺 {missing_bench} 天。"
                "RC 检验要求基准与网格的交易日完全一致，不能静默丢弃不匹配的行"
            )
        array = joined[grid.columns].to_numpy(float)
        curve = joined["__bench__"].to_numpy(float)
        length = inf.block_length(curve)["b"]
        got = inf.white_reality_check(array, curve, b=length, B=B, seed=seed)
        names = list(grid.columns)
        naive = inf.naive_t_test(array[:, got["best"]] - curve)
        block.raw = {
            "rc": {k: v for k, v in got.items()},
            "naive_best": naive,
            "best_column": names[got["best"]],
            "block_length": length,
            "n": len(joined),
        }
        block.rows.append(("统计量最大的配置", names[got["best"]]))
        block.rows.append(
            ("RC 的 p 值", f"{got['p_value']:.3f}（加一修正 {got['p_value_plus_one']:.3f}）")
        )
        block.rows.append(
            (
                "同一列朴素 t 检验的 p 值（对照）",
                f"{naive['p']:.3f}——它假设只有一个配置被考虑过，正是 RC 要纠正的那个错觉",
            )
        )
        verdict = "拒绝" if got["p_value"] < 0.05 else "不能拒绝"
        block.rows.append(("结论（按 5% 门槛）", f"{verdict}「所有配置都没有超额收益」的原假设"))

    return _guard(block, run)


def unavailable(reason: str, grid_label: str = "") -> dict:
    """设定或数据不齐时也给出一节完整结构的报告：状态是「数据不足」，原因写明白。

    研究流程里用这个而不是跳过这一节——「没有 [inference] 段」本身就是要告诉读者的信息。
    """
    block = Block(
        "setup",
        "这个结论有多可信：无法计算",
        "需要事先写定的推断设定与网格收益矩阵。",
        "—",
        status="insufficient",
        rows=[("数据不足", reason)],
        raw={"reason": reason},
    )
    return {
        "input": {
            "grid_label": grid_label,
            "T": 0,
            "N": 0,
            "start": "-",
            "end": "-",
            "columns": [],
            "chosen": None,
            "n_trials_total": None,
            "q": Q,
            "settings": None,
        },
        "blocks": [block],
        "summary": {"blocks": 1, "usable": 0, "insufficient": ["setup"]},
    }


# --------------------------------------------------------------------- 共用口径


def compute_sr_floor(sharpe_annual: float, min_ratio_vs_design: float) -> float:
    """PSR 的原假设门槛：选定配置的设计期年化夏普 × min_ratio_vs_design ÷ √244，得到每期值。

    为什么是设计期夏普的一半（min_ratio_vs_design 默认 0.5）？因为 PSR 要回答的是「真夏普是不是大于某个门槛」，
    门槛设成设计期夏普的一半，意思是「至少保住设计期表现的一半以上」——低于这个门槛的策略不值得部署。
    这条口径在 `quant study` 和 `quant inference` 上必须一致，所以抽成共用函数。
    """
    return sharpe_annual * min_ratio_vs_design / math.sqrt(Q)


# --------------------------------------------------------------------- 组装


def analyse(grid: pd.DataFrame, chosen: str | None = None, bench: pd.Series | None = None,
            n_trials_total: int | None = None, sr_floor: float = 0.0,
            pbo_splits: list[int] | None = None, walk_W: int = 732, walk_H: int = 244,
            bootstrap_B: int = 2000, seed: int = 20261122,
            grid_label: str = "") -> dict:  # fmt: skip
    """跑全套推断。任何一项失败只影响那一项的状态，其余照常给出。"""
    if grid.shape[1] < 2:
        raise inf.NotEnoughData(
            "推断至少需要 2 个配置（一张 T×N 矩阵的列）——只有一个配置时多重检验没有定义"
        )
    pbo_splits = pbo_splits or [8, 12, 16]
    names = list(grid.columns)
    if chosen is not None and chosen not in names:
        raise KeyError(f"选定配置 {chosen} 不在这张矩阵里，矩阵的列是：{names}")
    blocks = []
    if chosen is None:
        for key, title in (
            ("single", "单次回测本身有多可信"),
            ("bootstrap", "这段历史的抽样误差有多大：平稳自助"),
        ):
            blocks.append(
                Block(
                    key,
                    title,
                    "需要先指明选定配置（--chosen 或研究流程里的 chosen）。",
                    "—",
                    status="insufficient",
                    rows=[
                        (
                            "数据不足",
                            "没有指定选定配置：这两项是对「一条」收益序列做的，必须说清是哪一条",
                        )
                    ],
                    raw={"reason": "no chosen column"},
                )
            )
    else:
        blocks.append(block_single(grid[chosen], chosen, sr_floor))
        blocks.append(block_bootstrap(grid[chosen], chosen, bootstrap_B, seed))
    blocks.append(block_trials(grid, chosen, n_trials_total))
    blocks.append(block_pbo(grid, pbo_splits))
    blocks.append(block_walk_forward(grid, walk_W, walk_H))
    if bench is None:
        blocks.append(
            Block(
                "rc",
                "相对基准的整体检验（White Reality Check）",
                "见 inference 报告开头：这一项需要基准。",
                "—",
                status="insufficient",
                rows=[
                    (
                        "数据不足",
                        "没有给出基准收益序列（config/research.toml 的 [inference] 里写定基准）",
                    )
                ],
                raw={"reason": "no benchmark"},
            )
        )
    else:
        blocks.append(block_rc(grid, bench, bootstrap_B, seed))
    usable = sum(1 for b in blocks if b.usable)
    return {
        "input": {
            "grid_label": grid_label,
            "T": int(grid.shape[0]),
            "N": int(grid.shape[1]),
            "start": f"{grid.index.min():%Y-%m-%d}",
            "end": f"{grid.index.max():%Y-%m-%d}",
            "columns": names,
            "chosen": chosen,
            "n_trials_total": n_trials_total,
            "q": Q,
            "settings": {
                "pbo_splits": pbo_splits,
                "walk_W": walk_W,
                "walk_H": walk_H,
                "bootstrap_B": bootstrap_B,
                "seed": seed,
                "sr_floor": sr_floor,
            },
        },
        "blocks": blocks,
        "summary": {
            "blocks": len(blocks),
            "usable": usable,
            "insufficient": [b.key for b in blocks if b.status == "insufficient"],
            "error": [b.key for b in blocks if b.status == "error"],
        },
    }


# --------------------------------------------------------------------- 渲染


def to_json(result: dict, indent: int = 2) -> str:
    payload = {
        "input": _jsonable(result["input"]),
        "summary": _jsonable(result["summary"]),
        "blocks": [
            {
                "key": b.key,
                "title": b.title,
                "status": b.status,
                "answers": b.answers,
                "limits": b.limits,
                "note": b.note,
                "rows": [[k, v] for k, v in b.rows],
                "raw": _drop_arrays(b.raw),
            }
            for b in result["blocks"]
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=indent)


def render_markdown(result: dict) -> str:
    inp = result["input"]
    out = [
        "## 这个结论有多可信",
        "",
        f"输入：{inp['grid_label'] or '网格收益矩阵'}，{inp['start']} 至 {inp['end']}，"
        f"{inp['T']} 个交易日 × {inp['N']} 个配置；选定配置 {inp['chosen'] or '（未指定）'}；"
        f"试验日志里的全部试验数 {inp['n_trials_total'] or '（未知）'}。"
        f"公式与数值算例见 review/U3_research_methods.md、review/U3_test_vectors.json。",
        "",
        "> 这些数字全部是在同一段历史上算出来的，它们衡量的是「这段历史能支持多大的结论」，"
        "不是未来能赚多少。任何一项数据不够时会写明「数据不足」，不会给 0，也不会整节省略。",
    ]
    for block in result["blocks"]:
        out += [
            "",
            f"### {block.title}",
            "",
            f"*回答的问题：{block.answers}*",
            f"*不回答的问题：{block.limits}*",
        ]
        if not block.usable:
            out += [
                "",
                f"**{STATUS_LABEL[block.status]}**：{block.rows[0][1] if block.rows else '未知原因'}",
            ]
            continue
        out += ["", "| 指标 | 数值 |", "| --- | --- |"]
        out += [f"| {name} | {value} |" for name, value in block.rows]
        if block.note:
            out += ["", f"> {block.note}"]
    return "\n".join(out) + "\n"


def render_html(result: dict) -> str:
    from quant.ops import html as h

    inp = result["input"]
    parts = [
        "<h2>这个结论有多可信</h2>",
        f'<p class="muted">输入：{h.esc(inp["grid_label"] or "网格收益矩阵")}，'
        f"{inp['start']} 至 {inp['end']}，{inp['T']} 个交易日 × {inp['N']} 个配置；"
        f"选定配置 {h.esc(inp['chosen'] or '（未指定）')}；试验日志全部试验数 "
        f"{inp['n_trials_total'] if inp['n_trials_total'] is not None else '（未知）'}。"
        "公式与数值算例在 review/U3_research_methods.md 与 review/U3_test_vectors.json，"
        "实现逐条对过这些算例（tests/test_r4_inference.py、tests/test_r4_guards.py）。</p>",
        '<p class="warn">这些数字全部在同一段历史上算出，衡量的是「这段历史能支持多大的结论」，'
        "不是未来能赚多少。某一项数据不够时会写明「数据不足」，不会填 0，也不会把这一节省掉。</p>",
    ]
    for block in result["blocks"]:
        parts.append(f"<h3>{h.esc(block.title)}</h3>")
        parts.append(
            f'<p class="muted">回答的问题：{h.esc(block.answers)}<br>'
            f"不回答的问题：{h.esc(block.limits)}</p>"
        )
        if not block.usable:
            value = block.rows[0][1] if block.rows else "未知原因"
            parts.append(f'<p class="fail">{STATUS_LABEL[block.status]}：{h.esc(value)}</p>')
            continue
        parts.append(h.table(["指标", "数值"], [list(row) for row in block.rows], css="text"))
        if block.note:
            parts.append(f'<p class="warn">{h.esc(block.note)}</p>')
    return "".join(parts)
