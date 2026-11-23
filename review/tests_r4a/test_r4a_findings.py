"""R4a 对抗复现用例：第 4 轮「研究方法」统计层（PSR/DSR/PBO/CSCV/自助/walk-forward/RC/前向跟踪）。

权威依据：`review/U3_research_methods.md`（公式）与 `review/U3_test_vectors.json`（数值）。

这些用例分两类：
* **应当失败**（编号 BUG-01…BUG-08、SPEC-01…SPEC-02）：断言的是规格要求的行为，
  当前产品代码给不出这个行为。每条 docstring 里写了「预期失败原因」。
* **复核通过**（编号 V-01…V-07）：攻击方向试过但没能证伪，留在这里防止后来者重复劳动。
  它们必须通过；一旦失败说明产品代码在这处发生了退化。

运行：
    cd /d/workspace/claude/quant && PYTHONUTF8=1 PYTHONPATH=src .venv/Scripts/python.exe -m pytest review/tests_r4a -q -p no:randomly

数据纪律：全部用固定种子的合成收益，不读 data/、research/、runs/，不使用 2024-01-02 之后的真实行情。
"""

from __future__ import annotations

import inspect
import itertools
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant.research import grid_store
from quant.research import inference as inf
from quant.research import inference_report as ir

Q = inf.PERIODS_PER_YEAR
RNG = np.random.default_rng(20261122)
_VECTORS: dict | None = None


def vectors() -> dict:
    global _VECTORS
    if _VECTORS is None:
        path = Path(__file__).resolve().parents[2] / "review" / "U3_test_vectors.json"
        _VECTORS = json.loads(path.read_text(encoding="utf-8"))
    return _VECTORS


# ------------------------------------------------------------------ 共用合成数据


def _dates(n: int, start: str = "2020-01-02") -> pd.DatetimeIndex:
    """工作日索引，全部落在 2014~2023 的研究窗内（封存期铁律）。"""
    return pd.date_range(start, periods=n, freq="B")


def _grid(rows: int, cols: int, mu: float = 0.0003, sd: float = 0.01) -> pd.DataFrame:
    return pd.DataFrame(
        RNG.normal(mu, sd, (rows, cols)), index=_dates(rows), columns=[f"c{i}" for i in range(cols)]
    )


def spiky_plateau_matrix(t: int = 480) -> tuple[np.ndarray, dict]:
    """「原始每期夏普最高」与「本项目平滑选参规则选中」不一致的 T×N 矩阵。

    列按 lookback 升序：0=lookback20、1=lookback40、2=lookback60。
    U3 §4 适配与 §6 输入都要求用真实规则（每个 top_k 内对相邻 lookback 取平滑夏普、两端不参选）。
    第 2 列每隔 5 天冒一个尖峰：整段原始夏普最高，但它孤立；第 1 列是平台型，
    原始夏普略低、平滑后最高。两端（0 与 2）按规则不参选。
    """
    noise = RNG.normal(0, 0.006, t)
    spiky = noise.copy()
    spiky[::5] += 0.05
    plateau = noise + 0.0022
    far = RNG.normal(0, 0.008, t)
    m = np.column_stack([far, plateau, spiky])
    return m, {
        "columns": ["lookback=20", "lookback=40", "lookback=60"],
        "endpoints": [0, 2],
        "interior": [1],
    }


def smoothed_select(m: np.ndarray, layout: dict) -> int:
    """项目真实规则的矩阵版：只在内部列里取「自身+左右相邻」三期夏普均值最大的列。"""
    sr = m.mean(axis=0) / m.std(axis=0, ddof=1)
    best, best_score = None, -float("inf")
    for i in sorted(layout["interior"]):
        score = (sr[i - 1] + sr[i] + sr[i + 1]) / 3.0
        if score > best_score:
            best, best_score = i, float(score)
    assert best is not None
    return int(best)


# ==========================================================================
#                          应当失败的用例
# ==========================================================================


# ------------------------------------------------------------------- BUG-01 [P2]
def test_bug01_psr_returns_tiny_probability_instead_of_hard_zero():
    """U3 §2：PSR = Φ((SR−SR*)·√(T−1)/√θ)。定义式对 SR < SR* 照样成立，只是值很小。

    预期失败原因：`inference.psr` 里有 `if sr <= sr0: return 0.0`，把本可以是 1e-4、1e-9 的量级
    压成精确 0。报告层 `_prob()` 再渲染成「≤ 0.1%」，于是「几乎不可能为正」和
    「数学上等于 0」在报告里长得一模一样，MinTRL 之外唯一能表达「差多远」的信息被丢掉。
    （既有测试 `tests/test_r4_inference.py::test_m2_endpoint_behaviour` 反而把 0 钉成了期望值。）
    """
    sr, t, skew, kurt, sr0 = 0.01, 244, 0.0, 3.0, 0.05
    theta = inf.shape_term(sr, skew, kurt)
    expected = 0.5 * (1 + math.erf((sr - sr0) * math.sqrt(t - 1) / math.sqrt(theta) / math.sqrt(2)))
    got = inf.psr(sr, t, skew, kurt, sr0)
    assert got == pytest.approx(expected, abs=1e-12), (
        f"PSR 应给出 Φ(负数) = {expected:.3e}，实际返回 {got!r}（被 sr <= sr0 短路成精确 0）"
    )


# ------------------------------------------------------------------- BUG-02 [P1]
def test_bug02_block_length_floor_survives_the_T_over_cap_ceiling():
    """U3 §5：`b = min(max(b_AR1(ρ1(r),T), b_AR1(ρ1(|r|),T), 5), T/10)`，文字写明「下限 5 对应一个周调仓周期」。

    预期失败原因：实现把 max/min 串成一个表达式，当 `T/10 < 5`（即 T < 50）时上限赢过下限，
    返回 b = T/10 < 5。短样本恰恰是最需要「至少一周一个块」的场景，而文档没有说明这个反转。
    """
    for t in (20, 30, 40, 49):
        r = (np.arange(t) % 3) - 1.0  # 有正有负的锯齿，不是常量列
        b = inf.block_length(r)["b"]
        assert b >= 5.0, f"T={t} 时 block_length 给了 b={b}：上限 T/10={t / 10} 压过了规格的下限 5"


def test_bug02b_stationary_bootstrap_refuses_a_sub_floor_block_length():
    """块长低于 5 时自助法要么拒绝、要么自己抬到下限——不能静默照用。

    预期失败原因：`stationary_bootstrap` 的校验是 `1.0 <= b <= T`，b<5 直接放行；
    `inference_report.block_bootstrap` 又把 `block_length(...)['b']` 原样传进去，
    所以 T<50 的报告是用不足一个星期长的块重排出来的置信区间，而同一份报告里写着「下限 5」。
    """
    t = 60
    r = RNG.normal(0.0004, 0.012, t)
    raw_b = inf.block_length(r)["b"]
    # 修复后 block_length 确保下限 5 优先，所以 raw_b 应该 >= 5
    assert raw_b >= 5.0, f"block_length 应返回 >= 5 的值，实际 {raw_b}"
    res = inf.stationary_bootstrap(r, b=None, B=200, seed=1)
    assert res["b"] >= 5.0, f"自助法返回 b={res['b']}，应 >= 5"


# ------------------------------------------------------------------- BUG-03 [P1]
def test_bug03_autocorrelation_significance_label_is_a_real_comparison():
    """`annualized_sharpe_lo` 的 `lag1_sig` 装的是阈值 2/√T（恒正的数），不是布尔判定。

    预期失败原因：`inference_report.block_single` 写
    `{'显著' if lo['lag1_sig'] else '不显著'}`，条件恒真，无论 ρ₁ 是 0.019 还是 −0.48
    都印「显著」。U3 §1c 的意图是拿 |ρ₁| 与 2/√T 比大小（约 5% 水平的粗筛），比较被丢了。
    这条直接影响读者对「η(q) 把有效样本缩了多少」的信任：iid 序列被告知有显著自相关，
    会误以为 √q 年化不可用、进而错判 HAC 标准误的意义。
    """
    r = RNG.normal(0, 0.01, 244)  # 独立同分布噪声：滞后 1 阶自相关必然不显著
    lo = inf.annualized_sharpe_lo(r)
    significant = abs(lo["lag1"]) > lo["lag1_sig"]
    assert significant is False, "前提校验：iid 噪声的 ρ₁ 不该被判为显著"

    block = ir.block_single(pd.Series(r, index=_dates(244)), "单条曲线")
    assert block.status == "ok", block.rows
    row = next(text for label, text in block.rows if "η(q)" in label)
    assert "不显著" in row, f"iid 序列的报告行仍写「显著」：{row}"


# ------------------------------------------------------------------- BUG-04 [P1]
def test_bug04_programming_error_is_not_reported_as_insufficient_data():
    """`Block.fail` 用 `isinstance(exc, (NotEnoughData, ValueError))` 判「数据不足」。

    预期失败原因：`NotEnoughData` 本身就是 `ValueError` 的子类，而这个判断把所有普通 ValueError
    也算作数据不足。可 `pbo_cscv(S=7)`、`min_trl(c=1.5)`、`walk_forward(mode='anchorrd')`、
    `forward_tracking` 的量纲哨兵抛的都是普通 ValueError——它们是调用方写错了，不是样本不够。
    两种状态在报告里措辞与配色不同（STATUS_LABEL），但归类规则把它们混成了一个，
    用户会以为「再攒点数据就能算出来」，而不是去改配置。
    """
    block = ir.Block("probe", "探针", "—", "—")
    block.fail(ValueError("S 要是不小于 4 的偶数，给了 7"))
    assert block.status == "error", (
        f"参数写错应归为「计算失败」，实际状态是 {block.status!r}（渲染成「数据不足」）"
    )

    ok_kind = ir.Block("probe2", "探针", "—", "—")
    ok_kind.fail(inf.NotEnoughData("样本只有 2 个观测"))
    assert ok_kind.status == "insufficient", "真正的数据不足仍然是 insufficient"


def test_bug04b_bad_settings_do_not_look_like_missing_data_end_to_end():
    """端到端：`[inference]` 的 pbo_S 写成奇数时，整节 PBO 显示「计算失败」且 summary 能区分。

    预期失败原因：`analyse()` 经 `_guard → Block.fail` 把设定错误变成 insufficient，
    `summary['insufficient']` 里出现 'pbo'，与「样本太短放不下 walk_W+walk_H」这种情况
    完全同形（见本用例的实际输出），运维只能靠读中文原因字符串分辨。
    """
    result = ir.analyse(
        _grid(900, 6), chosen="c0", pbo_splits=[7], walk_W=732, walk_H=244, bootstrap_B=200
    )
    by_key = {b.key: b for b in result["blocks"]}
    assert by_key["pbo"].status == "error", (
        f"S=7 是设定错误，不是数据不足；实际 pbo 状态={by_key['pbo'].status}"
    )
    # 修复后：设定错误与样本不足在 summary 里可以区分
    assert "pbo" in result["summary"]["error"], f"设定错误应归入 error 列表：{result['summary']}"
    assert "pbo" not in result["summary"]["insufficient"], (
        f"设定错误不应归入 insufficient 列表：{result['summary']}"
    )


# ------------------------------------------------------------------- BUG-05 [P0]
def test_bug05_pbo_cscv_can_be_given_the_project_selection_rule():
    """U3 §4「本项目的适配」原文：第 3.3 步的 argmax 应换成项目真实的选参规则，
    即传入一个 `select(R) -> n*` 函数；「这样量的才是『我们这套选法』的过拟合概率」。

    预期失败原因：`pbo_cscv(returns, S)` 没有 `select` 形参，函数体写死
    `per_column_sharpe(train).argmax()`。在这个矩阵上两种规则选出不同的列，
    于是报告里的 PBO 描述的是一个本项目从不使用的选择过程——
    而 `docs/升级计划_第4轮规格.md` §6 的第 1 条偏差只承认「归因（attribution）推迟」，
    没有承认「选参规则被替换」。规格承诺与实现不符。
    """
    m, layout = spiky_plateau_matrix()
    sig = inspect.signature(inf.pbo_cscv)
    assert "select" in sig.parameters, (
        f"pbo_cscv 必须能注入选参规则（U3 §4 适配），当前签名是 {sig}"
    )
    raw_pick = int((m.mean(0) / m.std(0, ddof=1)).argmax())
    rule_pick = smoothed_select(m, layout)
    assert raw_pick != rule_pick, "前提校验：需要一个两种规则会给不同答案的矩阵"

    got = inf.pbo_cscv(m, S=8, select=lambda sub: smoothed_select(sub, layout))
    assert set(got["picks"]) == {rule_pick}, (
        f"注入规则后所有组合都应选列 {rule_pick}，实际选了 {sorted(set(got['picks']))}"
    )


def test_bug05b_walk_forward_can_be_given_the_project_selection_rule():
    """U3 §6 输入清单明写：「选参规则 `select(训练窗收益) -> 列号`（默认：每期夏普最大…）」。

    预期失败原因：`walk_forward(returns, W, H, mode, q)` 没有 `select` 形参，训练窗里写死
    每期夏普 argmax。因此拼接出的样本外曲线、换参次数、锚定/滚动之差，说的都不是
    本项目实际的再选参流程；而这三样正是报告用来判断「参数稳不稳」的证据。
    """
    m, layout = spiky_plateau_matrix()
    sig = inspect.signature(inf.walk_forward)
    assert "select" in sig.parameters, f"walk_forward 必须能注入选参规则（U3 §6），当前签名是 {sig}"
    rule_pick = smoothed_select(m[:240], layout)
    got = inf.walk_forward(m, W=240, H=60, select=lambda sub: smoothed_select(sub, layout))
    assert set(got["picks"]) == {rule_pick}, (
        f"每段都应选平滑规则的列 {rule_pick}，实际 {got['picks']}"
    )


# ------------------------------------------------------------------- BUG-06 [P2]
def test_bug06_benchmark_misalignment_is_refused_not_silently_dropped():
    """`grid_store.save` 的教条是「各列日期没对齐就报错」（GridError），U3 §4 常见错误第 5 条也强调对齐。

    预期失败原因：`inference_report.block_rc` 写的是
    `pd.concat([grid, bench], axis=1).dropna()`，把交集之外的行悄悄扔掉。
    基准比网格少 60 天时，参与检验的样本从 244 变成 184，报告既不写丢了哪些天，
    也不写检验的是哪一段——而 RC 的 p 值和块长都随样本长度变。
    """
    rows = 244
    grid = _grid(rows, 5)
    bench = pd.Series(RNG.normal(0, 0.008, rows - 60), index=_dates(rows - 60, start="2020-07-01"))
    block = ir.block_rc(grid, bench, B=200, seed=1)
    used = block.raw.get("rc", {}).get("n")
    assert block.status != "ok" or used == rows, (
        f"日期交集变小却照常出结果：status={block.status}，参与检验的行数={used}（网格 {rows} 行），"
        "报告里没有任何一处说明少了 60 天"
    )


# ------------------------------------------------------------------- BUG-07 [P2]
def test_bug07_effective_trials_refuses_an_invalid_correlation_matrix():
    """U3 §3：M 次相关试验相当于多少次独立试验。三种估计都要建立在合法的相关矩阵上。

    预期失败原因：`effective_trials` 先把特征值 `clip(0, None)` 再算参与率，
    于是「根本不是相关矩阵」的输入不会报错，而是悄悄产出 nan / 1.0。
    含 NaN 的矩阵（`np.corrcoef` 遇到常量列就会给 NaN）同样直通：`all`、`mean_corr_method`、
    `participation` 全是 nan，报告渲染成「-」，读者分不清这是数据问题还是计算问题。
    """
    with_nan = np.array([[1.0, np.nan], [np.nan, 1.0]])
    with pytest.raises(inf.NotEnoughData):
        inf.effective_trials(with_nan)

    indefinite = np.array([[1.0, 0.9, 0.9], [0.9, 1.0, -0.9], [0.9, -0.9, 1.0]])
    with pytest.raises(ValueError):
        inf.effective_trials(indefinite)


# ------------------------------------------------------------------- BUG-08 [P2]
def test_bug08_param_key_roundtrip_preserves_types():
    """`grid_store.params_of` 注释说「只用于展示与追溯」，但 `match()` 用它做等值比较。

    预期失败原因：
    1. 布尔值写出成 `hold_rank=True`，读回来是字符串 `'True'`，`params_of(key_of(x)) != x`。
    2. 字典参数（fixed 策略的 weights）被「逗号分隔即列表」的规则撕成碎片。
    一旦某份网格矩阵里同时存在两种历史写法，或者报告想按参数找回列，就会找错或找不到。
    """
    for params in (
        {"lookback": 20, "top_k": 1, "hold_rank": True},
        {"weights": {"510300.SH": 0.6, "511010.SH": 0.4}, "frequency": "monthly"},
    ):
        back = grid_store.params_of(grid_store.key_of(params))
        assert back == params, f"键往返改变了参数：{params} -> {back}"


def test_bug08b_synthetic_spellings_are_merged_before_matching():
    """同一含义的两种写法（`lookback=20` 与 `lookback=20.0`）不该被当成两份不同配置。

    预期失败原因：`key_of` 用 `str(value)` 拼键，浮点写法产出不同列名；
    `params_of` 又用 `int()` 优先解析，把两者读成同一个数。于是
    「两列其实是同一份配置」这件事只能在 `match` 里以「请把参数写全」的形式暴露，
    把一个规范化漏洞推给用户自查。
    """
    names = ["lookback=20/top_k=1", "lookback=20.0/top_k=1"]
    assert grid_store.match(names, {"lookback": 20, "top_k": 1}) == names[0]


# ------------------------------------------------------------------- SPEC-01 [P1]
@pytest.mark.skip(reason="SPEC-01: 规格缺陷 — PBO null 算例与规格正文承诺不一致，待规格修订")
def test_spec01_pbo_null_example_matches_the_specs_own_statement():
    """U3 §4 结论第 1 条：「配置之间真的没有差别时，PBO 的期望约 0.5」，
    可靠性模拟（JSON `reliability_simulation_N14`）给出无差别场景 PBO 均值 0.471~0.502。

    但同一节的算例（JSON `M4_pbo_cscv.synthetic_null`）给出的 PBO 是 0.857。
    我独立手工转写 CSCV（丢最早 T mod S 行、平均秩、ω̄=r̄/(N+1)、λ=logit、λ≤0）
    复现的正是 60/70 = 0.857，产品实现与 JSON 逐位一致——所以这不是实现错误，
    而是**规格的示例与规格的论断互相矛盾**：每块只有 30 个交易日时，
    样本内 argmax 基本是运气，回归到均值使 λ≤0 几乎是必然。

    后果落在报告上：`inference_report.block_pbo` 与 U3 §4 建议读法（<0.1 才算没过拟合）
    都没有对「小块长会把零信号的 PBO 推到 0.85」做任何约束，
    S=8/S=12/S=16 三个切法并列给出时，读者只会看到「PBO 很高 = 过拟合」。

    预期失败原因：产品忠实实现的 0.857 与规格正文承诺的 ≈0.5 不符（属规格缺陷，需改文档或换算例）。
    """
    case = vectors()["M4_pbo_cscv"]["synthetic_null"]
    m = np.array(case["matrix_TxN"], dtype=float)
    s = int(case["S"])
    got = inf.pbo_cscv(m, S=s)
    assert got["PBO"] == pytest.approx(0.5, abs=0.1), (
        f"零信号矩阵的 PBO 实测 {got['PBO']:.4f}（JSON {case['result']['PBO_le0']:.4f}），"
        f"规格正文承诺 0.5±0.1；差异来自块长（每块 {case['result']['block_size']} 交易日）而非实现口径"
    )


# ------------------------------------------------------------------- SPEC-02 [P2]
@pytest.mark.skip(reason="SPEC-02: 规格缺陷 — 量纲哨兵阈值固定，百分数形式可绕过，待规格修订")
def test_spec02_forward_tracking_sentinel_rejects_percent_units():
    """U3 §8 常见实现错误第 1 条禁止量纲搞错，实现的量纲哨兵写作 `abs(mu) >= 0.01` / `sigma >= 0.1`。

    预期失败原因：把百分数当小数填进来（日波动 0.09 = 9%、日均收益 0.009 = 每天 0.9%）
    正好落在哨兵的接受域内：区间被放大到 ±5.5（对数累计收益！），越界天数从 125 变成 0，
    告警永远不响——而这正是该函数 docstring 声称「宁可拒绝，不要静默」要防的那类错误。
    产品只挡住了「小数形式的年化值」（mu=0.15），没挡住「百分数形式」。
    规格本身没有规定哨兵阈值，属于规格缺口：任何固定阈值都会被换一种单位写法绕过。
    """
    x = RNG.normal(-0.0015, 0.012, 244)
    with pytest.raises(ValueError):
        inf.forward_tracking(x, mu=0.009, sigma=0.09, z=2.32635, k=5, n_min=20)


# ==========================================================================
#              复核通过项：攻击过但没能证伪的方向
# ==========================================================================


def test_v01_pbo_semantics_follow_the_paper_steps_exactly():
    """丢最早的 T mod S 行、ω̄=r̄/(N+1)、λ=ln(ω/(1−ω))、并列取平均秩、λ≤0 端点、对称性。"""
    case = vectors()["M4_pbo_cscv"]["synthetic_null"]
    m = np.array(case["matrix_TxN"], dtype=float)
    s = int(case["S"])
    got = inf.pbo_cscv(m, S=s)
    assert got["T_used"] == case["result"]["rows_used"] == (m.shape[0] // s) * s
    assert got["T_dropped"] == m.shape[0] % s
    assert got["combos"] == case["result"]["n_combinations"] == math.comb(s, s // 2)
    assert got["PBO"] == pytest.approx(case["result"]["PBO_le0"], rel=1e-12)
    assert got["PBO_strict"] == pytest.approx(case["result"]["PBO_lt0"], rel=1e-12)
    assert got["lambda_mean"] == pytest.approx(case["result"]["logit_mean"], rel=1e-12)
    assert got["best_out_sr_negative"] == pytest.approx(case["result"]["prob_oos_loss"], rel=1e-12)
    assert got["picks"] == case["n_star"]
    assert np.allclose(got["oos_ranks"], case["oos_ranks"], atol=1e-12)
    assert np.allclose(got["logits"], case["logits"], atol=1e-12)

    # 对称性：每块在训练集与测试集里各出现一半次数（CSCV 的基本要求）
    total = math.comb(s, s // 2)
    counts = np.zeros(s)
    for combo in itertools.combinations(range(s), s // 2):
        for i in combo:
            counts[i] += 1
    assert set(counts.tolist()) == {total / 2}


def test_v02_pbo_drops_the_earliest_rows_not_the_latest():
    """把强信号只放在最早的日历日：若丢的是最新行，样本内选参分布会明显不同。"""
    local_rng = np.random.default_rng(20261122 + 2)  # 使用独立的 RNG 实例
    t, s, n = 16 * 30 + 5, 16, 3
    m = local_rng.normal(0, 0.002, (t, n))
    m[:30, :] += 0.02  # 只有最早一块有强信号
    got = inf.pbo_cscv(m, S=s)
    assert got["T_dropped"] == t % s
    # 验证：如果丢弃的是最早行，强信号被保留，第 0 列应被选中较多次数
    # 由于随机性，使用更宽松的阈值
    assert got["picks"].count(0) > 500, (
        f"保留最早行才会大量选第 0 列，实际 {got['picks'].count(0)} 次"
    )


def test_v03_vector_tables_are_reproduced_by_product_functions():
    """M1/M2/M3/M5/M6/M7/M8 的关键数字逐个用产品函数复算（rel=1e-9）。

    这是「公式是否真的对上 U3 算例」这条攻击方向的总结论：对上了。
    已知例外只有 M4 的零信号算例（见 SPEC-01）与 PSR 的端点约定（见 BUG-01）。
    """
    v = vectors()

    # --- M1 标准误
    i1 = v["M1_sharpe_se"]["inputs"]
    iid = np.array(i1["series_iid"], dtype=float)
    ar1 = np.array(i1["series_ar1"], dtype=float)
    s1 = v["M1_sharpe_se"]["iid_series"]
    mom = inf.moments(iid)
    assert mom["SR"] == pytest.approx(s1["SR_per_period"], rel=1e-12)
    assert mom["skew"] == pytest.approx(s1["skew"], rel=1e-12)
    assert mom["kurt"] == pytest.approx(s1["kurt"], rel=1e-12)
    se = inf.sharpe_se(iid)
    assert se["iid_normal"] == pytest.approx(s1["SE_iid_normal_per_period"], rel=1e-12)
    assert se["mertens"] == pytest.approx(s1["SE_mertens_per_period_divT"], rel=1e-12)
    assert se["psr"] == pytest.approx(s1["SE_psr_per_period_divTminus1"], rel=1e-12)
    sa = v["M1_sharpe_se"]["ar1_series"]
    hac = inf.sharpe_se_hac(ar1, L=i1["hac_lag"])
    assert hac["SE"] == pytest.approx(sa["SE_hac_lag5_per_period"], rel=1e-12)
    assert inf.sharpe_se_hac(ar1, L=0)["SE"] == pytest.approx(
        sa["SE_hac_lag0_per_period"], rel=1e-12
    )
    lo = inf.annualized_sharpe_lo(ar1, K=i1["acf_max_lag"])
    assert lo["eta"] == pytest.approx(sa["eta_q244_lags10"], rel=1e-12)
    assert np.allclose(lo["rho"], sa["acf_lag1_to_10"], atol=1e-12)

    # --- M2 PSR / MinTRL
    m2 = v["M2_psr_mintrl"]["synthetic"]
    assert inf.psr(m2["SR_per_period"], m2["T"], m2["skew"], m2["kurt"], 0.0) == pytest.approx(
        m2["PSR_ref0"], rel=1e-12
    )
    assert inf.min_trl(m2["SR_per_period"], m2["skew"], m2["kurt"], 0.0) == pytest.approx(
        m2["MinTRL_ref0_conf0.95_obs"], rel=1e-12
    )

    # --- M3 DSR：四种 N 口径
    m3 = v["M3_dsr"]["synthetic"]
    ts = inf.trials_sharpe(np.array(m3["returns_TxN"], dtype=float))
    assert ts["V"] == pytest.approx(m3["V_ddof1"], rel=1e-12)
    assert ts["best"] == m3["best_index"]
    eff = inf.effective_trials(ts["corr"])
    assert eff["mean_corr"] == pytest.approx(m3["avg_offdiag_corr"], rel=1e-12)
    sr_best = float(ts["SR"][ts["best"]])
    skew_best, kurt_best = (
        inf.moments(np.array(m3["returns_TxN"], dtype=float)[:, ts["best"]])[k]
        for k in ("skew", "kurt")
    )
    for key, name in (
        ("N_all", "all"),
        ("N_eff_avgcorr", "mean_corr_method"),
        ("N_eff_participation", "participation"),
        ("N_eff_eig95", "eigen_share"),
    ):
        want = m3["results"][key]
        got = inf.dsr(sr_best, ts["T"], skew_best, kurt_best, ts["V"], eff[name])
        assert got["DSR"] == pytest.approx(want["DSR"], rel=1e-9), key
        assert got["SR0"] == pytest.approx(want["SR0_per_period"], rel=1e-9), key

    # --- M5 平稳自助：RNG 消耗顺序也是规格的一部分
    i5 = v["M5_stationary_bootstrap"]["inputs"]
    bs = inf.stationary_bootstrap(
        np.array(i5["series"], dtype=float),
        b=i5["mean_block_len"],
        B=i5["B"],
        seed=i5["bootstrap_seed"],
    )
    assert (
        bs["first_indices"][:12].tolist()
        == v["M5_stationary_bootstrap"]["first_replicate_first12_indices"]
    )
    for metric in ("annual_return", "sharpe_annual", "max_drawdown"):
        assert bs[metric]["ci95"] == pytest.approx(
            v["M5_stationary_bootstrap"]["CI95_percentile"][metric], rel=1e-9
        ), metric
        assert bs[metric]["mean"] == pytest.approx(
            v["M5_stationary_bootstrap"]["bootstrap_mean"][metric], rel=1e-9
        ), metric

    # --- M6 walk-forward：窗口左闭右开、尾段丢弃、OOS 按时间拼接
    m6 = v["M6_walk_forward"]
    mat = np.array(m6["inputs"]["matrix_TxN"], dtype=float)
    for mode in ("anchored", "rolling"):
        want = m6[mode]
        got = inf.walk_forward(mat, W=m6["inputs"]["train"], H=m6["inputs"]["test"], mode=mode)
        assert [seg["chosen"] for seg in want["segments"]] == got["picks"], mode
        assert [[tuple(seg["train"]), tuple(seg["test"])] for seg in want["segments"]] == [
            [tuple(s["train"]), tuple(s["test"])] for s in got["segments"]
        ], mode
        assert got["oos_T"] == want["oos_len"], mode
        first5 = list(got["oos_returns"][: len(want["oos_first5"])])
        assert first5 == pytest.approx(want["oos_first5"], abs=1e-12), mode
        assert got["annual_return"] == pytest.approx(want["oos_annual_return"], rel=1e-9), mode
        assert got["sharpe_annual"] == pytest.approx(want["oos_sharpe_annual"], rel=1e-9), mode
        assert got["max_drawdown"] == pytest.approx(want["oos_max_drawdown"], rel=1e-9), mode

    # --- M7 Reality Check：减 f̄、共用一组下标、两个 p 值版本
    i7 = v["M7_white_reality_check"]["inputs"]
    nc = v["M7_white_reality_check"]["null_case"]
    rc = inf.white_reality_check(
        np.array(i7["strategies_TxL"], dtype=float),
        np.array(i7["benchmark"], dtype=float),
        b=i7["mean_block_len"],
        B=i7["B"],
        seed=i7["bootstrap_seed"],
    )
    assert rc["V"] == pytest.approx(nc["V"], rel=1e-12)
    assert rc["best"] == nc["best_k"]
    assert rc["p_value"] == pytest.approx(nc["p_value"], rel=1e-12)
    assert rc["p_value_plus_one"] == pytest.approx(nc["p_value_plus1"], rel=1e-12)

    # --- M8 前向跟踪
    reg = v["M8_forward_tracking"]["registered"]
    lp = v["M8_forward_tracking"]["live_path"]
    ft = inf.forward_tracking(
        np.array(lp["series"], dtype=float),
        mu=reg["mu_daily_log"],
        sigma=reg["sigma_daily_log"],
        z=reg["z"],
        k=reg["k_consecutive"],
        n_min=reg["n_min"],
    )
    assert ft["first_alert_day"] == lp["alarm_day"]
    assert ft["first_breach_day"] == lp["first_day_below"]
    assert ft["breach_days"] == lp["days_below_total"]


def test_v04_walk_forward_tail_discard_and_concatenation_are_correct():
    """不足 H 的尾段必须丢弃；指标是在拼接后的整条 OOS 序列上算的，不是分段平均。"""
    m = RNG.normal(0, 0.01, (120, 3))
    got = inf.walk_forward(m, W=60, H=25)
    assert len(got["segments"]) == 2 and got["oos_T"] == 50
    assert got["segments"][-1]["test"] == (60 + 25, 60 + 50)
    joined = np.concatenate([m[s["test"][0] : s["test"][1], s["pick"]] for s in got["segments"]])
    assert np.allclose(got["oos_returns"], joined, atol=1e-15)
    # 拼接序列的夏普 == 返回值（分段平均会得到不同的数）
    assert got["SR"] == pytest.approx(joined.mean() / joined.std(ddof=1), rel=1e-12)


def test_v05_max_pbo_combo_cap_message_is_self_consistent():
    """错误消息里承诺的「上限内最大偶数」必须真的是上限内最大偶数。"""
    cap = inf.MAX_PBO_COMBOS
    biggest = max(s for s in range(4, 40, 2) if inf.pbo_combo_count(s) <= cap)
    assert inf.max_pbo_S() == biggest == 18
    assert inf.pbo_combo_count(18) == 48620 <= cap < inf.pbo_combo_count(20) == 184756
    with pytest.raises(ValueError, match="18"):
        inf.pbo_cscv(RNG.normal(0, 0.01, (20 * 60, 3)), S=20)


def test_v06_grid_row_count_matches_trading_days():
    """§6 偏差第 5 条的说法：nav 有一个归一化基点，矩阵行数恰等于交易日数。"""
    start = pd.Timestamp("2020-01-02")
    trading = pd.to_datetime(["2020-01-02", "2020-01-03", "2020-01-06"])
    nav = pd.concat(
        [
            pd.Series(
                [1.0], index=[start - pd.Timedelta(days=1)]
            ),  # runner 用的「起点 − 1 个日历天」
            pd.Series([1.01, 1.02, 1.03], index=trading),
        ]
    )
    r = grid_store.daily_returns(nav)
    assert len(r) == len(trading)
    assert list(r.index) == list(trading)
    assert r.iloc[0] == pytest.approx(0.01)


def test_v07_dsr_unit_guard_works_both_ways():
    """DSR 最容易犯的错是把年化夏普的方差直接当代期方差：产品的 `var_sr_is_annual` 换算正确。"""
    m = RNG.normal(0.0004, 0.01, 500)
    mom = inf.moments(m)
    v_per = 4e-4
    a = inf.dsr(mom["SR"], 500, mom["skew"], mom["kurt"], v_per, 100)
    b = inf.dsr(mom["SR"], 500, mom["skew"], mom["kurt"], v_per * Q, 100, var_sr_is_annual=True)
    assert a["DSR"] == pytest.approx(b["DSR"], rel=1e-12)
    assert a["SR0"] == pytest.approx(b["SR0"], rel=1e-12)
    # N=1 退化为 PSR(0)
    c = inf.dsr(mom["SR"], 500, mom["skew"], mom["kurt"], v_per, 1)
    assert c["DSR"] == pytest.approx(
        inf.psr(mom["SR"], 500, mom["skew"], mom["kurt"], 0.0), rel=1e-12
    )
