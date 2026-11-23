"""第 4 轮：把 U3 各节列出的「常见实现错误」逐条钉住。

`review/U3_research_methods.md` 每一节末尾都写了这种方法是**怎么被做错的**。这里一条一个测试：
要么断言我们的实现给出的值等于独立转写的正确答案、并且与「错误写法」的结果明显不同；
要么断言错误写法会被直接拒绝，而不是安静地算出一个能看的结果。

公式与算例的唯一权威是 `review/U3_research_methods.md` + `review/U3_test_vectors.json`；
数值对照本身在 `tests/test_r4_inference.py`，这个文件只管「错法」。
"""

from __future__ import annotations

import inspect
import json
import math
import statistics as st
from pathlib import Path

import numpy as np
import pytest

from quant.research import inference as inf

Q = 244
VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "review" / "U3_test_vectors.json").read_text(
        encoding="utf-8"
    )
)


def series(key):
    return np.asarray(VECTORS["M1_sharpe_se"]["inputs"][key], float)


# ------------------------------------------------------------------------ §1 夏普标准误


def test_1a_the_annualized_sharpe_is_not_a_per_period_number():
    """错误 1：把年化夏普代进按每期写的公式，`SR²/2` 那一项会被放大 q 倍。

    我们没有「传年化值」这条路：`moments` 只给每期口径，标准误也按每期给，年化靠乘 √q。
    """
    r = series("series_iid")
    m = inf.moments(r)
    got = inf.sharpe_se(r)
    assert m["SR"] < 0.2 and m["SR"] * math.sqrt(Q) > 1.0  # 两个量级差 √q
    per_period = inf.shape_term(m["SR"], m["skew"], m["kurt"])
    as_if_annual = inf.shape_term(m["SR"] * math.sqrt(Q), m["skew"], m["kurt"])
    assert as_if_annual != pytest.approx(per_period, rel=1e-2)
    assert got["mertens"] * math.sqrt(Q) != pytest.approx(got["mertens"], rel=1e-3)


def test_1b_bessel_denominators_are_not_mixed():
    """错误 2：(1a) 的分母是 T，(1c) 是 T−1（Bessel），(1b) 两项各自还有自己的 T 或 T−1。"""
    r = series("series_iid")
    m = inf.moments(r)
    T = m["T"]
    got = inf.sharpe_se(r)
    assert got["iid_normal"] == pytest.approx(math.sqrt((1.0 + m["SR"] ** 2 / 2.0) / T), rel=1e-12)
    sr, skew, kurt = m["SR"], m["skew"], m["kurt"]
    shape = 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr**2
    assert got["mertens"] == pytest.approx(math.sqrt(shape / T), rel=1e-12)
    assert got["psr"] == pytest.approx(math.sqrt(shape / (T - 1)), rel=1e-12)
    assert got["psr"] != pytest.approx(got["mertens"], rel=1e-6)


def test_1c_annualizing_the_mean_is_not_the_sharpe():
    """错误 3：先把均值年化再除以每期标准差（或反过来），都不是年化夏普。"""
    r = series("series_iid")
    m = inf.moments(r)
    right = m["SR"] * math.sqrt(Q)
    mean_annual = (1.0 + float(r.mean())) ** Q - 1.0
    assert mean_annual / m["std_ddof1"] != pytest.approx(right, rel=1e-2)
    assert mean_annual != pytest.approx(float(r.mean()) * Q, rel=1e-2)  # 复利，不是线性
    # 正序列的 η 明显小于 1：不做自相关修正就等于把年化夏普抬高
    rho = inf.acf(r, 10)
    assert inf.eta_lo(Q, rho) <= 1.0 + 1e-9 or inf.eta_lo(Q, rho) >= 1.0 - 1e-3


def test_1d_hac_matches_an_independent_transcription():
    """错误 4：Γ_j 只加一边（`Ω = Γ_0 + Σ w_j Γ_j`）、或 Bartlett 权写成 1 − j/L。"""
    r = series("series_ar1")
    T = r.size
    L = 5
    mu = float(r.mean())
    d = r - mu
    var0 = float((d * d).mean())
    sig = math.sqrt(var0)
    sr = mu / sig
    h = np.column_stack([d, d * d - var0])
    omega = h.T @ h / T
    for j in range(1, L + 1):
        w = 1.0 - j / (L + 1.0)  # 不是 1 − j/L
        gj = h[j:].T @ h[:-j] / T
        omega = omega + w * (gj + gj.T)  # 两边都加
    g = np.array([1.0 / sig, -sr / (2.0 * var0)])
    manual = math.sqrt(float(g @ omega @ g) / T)
    got = inf.sharpe_se_hac(r, L=L)
    assert got["SE"] == pytest.approx(manual, rel=1e-9)
    # 漏加 Γ_jᵀ 是另一个数
    omega_one_side = h.T @ h / T
    for j in range(1, L + 1):
        omega_one_side = omega_one_side + (1.0 - j / (L + 1.0)) * (h[j:].T @ h[:-j] / T)
    assert math.sqrt(float(g @ omega_one_side @ g) / T) != pytest.approx(manual, rel=1e-3)
    # ρ1≈0.31 的正序列：HAC 要大于把它当 iid 的数；真 iid 序列上两者接近
    assert got["SE"] > inf.sharpe_se(r)["iid_normal"]
    assert inf.sharpe_se_hac(series("series_iid"), L=5)["SE"] == pytest.approx(
        inf.sharpe_se(series("series_iid"))["iid_normal"], rel=0.05
    )


def test_1e_the_delta_method_gradient_uses_the_same_sigma_as_the_estimates():
    """错误 5：`Var(μ̂)` 用 ddof=1、`Var(r²)` 用 ddof=0 之类的混用；g 的第二个分量也要用同一个 σ²。"""
    r = series("series_ar1")
    T = r.size
    d = r - float(r.mean())
    var0 = float((d * d).mean())
    s2 = float(np.var(r, ddof=1))
    sig = math.sqrt(var0)
    sr = float(r.mean()) / sig
    h = np.column_stack([d, d * d - var0])
    omega = h.T @ h / T
    for j in range(1, 6):
        gj = h[j:].T @ h[:-j] / T
        omega = omega + (1.0 - j / 6.0) * (gj + gj.T)
    right = np.array([1.0 / sig, -sr / (2.0 * var0)])
    wrong = np.array([1.0 / sig, -sr / (2.0 * s2)])
    se_right = math.sqrt(float(right @ omega @ right) / T)
    se_wrong = math.sqrt(float(wrong @ omega @ wrong) / T)
    assert inf.sharpe_se_hac(r, L=5)["SE"] == pytest.approx(se_right, rel=1e-12)
    assert se_right != pytest.approx(se_wrong, rel=1e-9)
    # Ω 的 (1,2) 元非零时，g 用错 σ² 不会被抵消掉
    assert abs(omega[0, 1] - omega[1, 0]) < 1e-12 and omega[0, 1] != 0.0


# --------------------------------------------------------------------- §2 PSR / MinTRL


def test_2_mintrl_counts_observations_not_years():
    """错误 2：MinTRL 是**观测数**，除了 q 才是年数（论文表 2.73 / 2.83 / 3.24 / 4.99）。"""
    day = VECTORS["M2_psr_mintrl"]["paper_examples"][0]
    q = day["periods_per_year"]
    sr = day["SR_annual"] / math.sqrt(q)
    sr0 = day["SR_ref_annual"] / math.sqrt(q)
    obs = inf.min_trl(sr, day["skew"], day["kurt"], sr0)
    assert obs == pytest.approx(day["MinTRL_obs"], rel=1e-6)
    assert obs > 100 and obs / q == pytest.approx(day["MinTRL_years"], rel=1e-3)
    assert obs != obs / q  # 把观测数当数字报出来就是另一个量级
    with pytest.raises(ValueError):
        inf.min_trl(sr, 0.0, 3.0, sr0, c=1.5)


def test_2_psr_is_a_number_not_an_interval_and_shape_is_not_dropped():
    """错误 3：PSR 不是置信区间——它是「真夏普 > 基准」的概率。错误 4：形状项为负报错不硬算。"""
    assert inf.psr(0.15, 500, 0.0, 3.0, 0.05) > 0.98 > inf.psr(0.06, 500, 0.0, 3.0, 0.05)
    # 基准抬高，把握单调下降（写成置信区间就没有这个「基准」参数）
    for ref in (0.0, 0.02, 0.05, 0.09):
        assert inf.psr(0.10, 500, 0.0, 3.0, ref) < inf.psr(0.10, 500, 0.0, 3.0, ref - 0.01)
    with pytest.raises(inf.NotEnoughData):
        inf.psr(1.0, 500, 5.0, 3.0, 0.0)  # 形状项 1 − 5 + 0.5 = −3.5
    with pytest.raises(inf.NotEnoughData):
        inf.min_trl(1.0, 5.0, 3.0, 0.0)
    # SR 低于基准时不短路成 0，而是 Φ(负 z) —— 它仍然是「真夏普 > 基准」的概率，只是很小
    low = inf.psr(0.05, 500, 0.0, 3.0, 0.06)
    assert 0.0 < low < 0.5, f"SR 低于基准时 PSR 应落在 (0, 0.5)：实际 {low}"
    assert low < inf.psr(0.06, 500, 0.0, 3.0, 0.06) == 0.5
    # 同一 SR、同一基准，形状参数不同 → 把握明显不同：形状项不能被悄悄扔掉
    lo, hi = inf.psr(0.3, 500, 0.0, 3.0, 0.2), inf.psr(0.3, 500, 3.0, 10.0, 0.2)
    assert abs(hi - lo) > 0.01
    assert hi > lo  # 正偏度 + 高峰度把标准误压小，把握反而更高


# ------------------------------------------------------------------------------ §3 DSR


def test_3_expected_max_quantile_argument_precedence():
    """错误 2：`Φ⁻¹(1 − 1/(N·e))` 写成 `Φ⁻¹(1 − e/N)`，或漏掉「1 −」写成 `Φ⁻¹(1/(N·e))`。"""
    g = inf.EULER_GAMMA
    inv = st.NormalDist().inv_cdf

    def wrong_forms(N):
        a = (1 - g) * inv(1 - 1 / N)
        return a + g * inv(1 - math.e / N), a + g * inv(1.0 / (N * math.e))

    for N in (14, 100):
        right = inf.expected_max_normal(N)
        w1, w2 = wrong_forms(N)
        assert right != pytest.approx(w1, rel=1e-3) and right != pytest.approx(w2, rel=1e-3)
    assert inf.expected_max_normal(100) == pytest.approx(2.53060, rel=1e-5)
    assert inf.expected_max_normal(14) == pytest.approx(1.73845, rel=1e-5)


def test_3_variance_and_sharpe_must_share_the_period_convention():
    """错误 1：V 用年化夏普的方差、SR 用每期值（或反过来）。"""
    sr_per, V_ann = 0.158114, 0.5
    right = inf.dsr(sr_per, 1250, -3.0, 10.0, V_ann, 100, var_sr_is_annual=True, q=250)
    wrong = inf.dsr(sr_per, 1250, -3.0, 10.0, V_ann, 100, var_sr_is_annual=False, q=250)
    assert right["DSR"] == pytest.approx(0.900397, rel=1e-3)
    assert wrong["SR0"] > right["SR0"] * 5  # 忘了除以 q → SR0 抬高约 √q 倍
    assert wrong["DSR"] < 0.2


def test_3_single_trial_does_not_invent_a_hurdle():
    """错误 4：N=1 时 Φ⁻¹(0) 是 −inf，DSR 应当退化成 PSR(0)。"""
    one = inf.dsr(0.05, 500, 0.2, 3.5, 0.004, 1)
    assert one["SR0"] == 0.0 and one["expected_max"] == 0.0
    assert one["DSR"] == pytest.approx(inf.psr(0.05, 500, 0.2, 3.5, 0.0))
    assert inf.dsr(0.05, 500, 0.2, 3.5, 0.004, 1.9)["DSR"] == pytest.approx(one["DSR"])
    # 而 N=2 的门槛已经高于 0：不是「跳过 1 就没事」
    assert inf.dsr(0.05, 500, 0.2, 3.5, 0.004, 2)["SR0"] > 0


# ------------------------------------------------------------------------- §4 PBO


def test_4_cscv_metric_is_sharpe_not_raw_mean():
    """错误 1：排序用未除以标准差的累计收益或平均收益。"""
    rng = np.random.default_rng(5)
    a = rng.normal(0.0, 0.01, (400, 4))
    a[:, 0] += 0.0009  # 稳
    a[:, 1] = a[:, 1] * 3.0 + 0.0006  # 均值小但波动大
    srs = a.mean(axis=0) / a.std(axis=0, ddof=1)
    means = a.mean(axis=0)
    assert int(srs.argmax()) != int(means.argmax())
    got = inf.pbo_cscv(a, S=8)
    assert got["picks"] != [int(means.argmax())] * len(got["picks"])


def test_4_single_configuration_is_refused():
    """错误 4：N=1 时名次恒为 1/2、λ 恒为 0，PBO 恒等于 1，没有信息。"""
    with pytest.raises(inf.NotEnoughData):
        inf.pbo_cscv(np.random.default_rng(0).normal(0, 0.01, (200, 1)), S=8)
    assert inf.pbo_cscv(np.random.default_rng(0).normal(0, 0.01, (200, 2)), S=8)["combos"] == 70


def test_4_a_flat_column_is_refused_not_ranked_at_infinity():
    """常量列的「夏普」是 1e17 量级：不进网格，也不参与样本内排序。"""
    m = np.random.default_rng(0).normal(0.0, 0.01, (200, 3))
    m[:, 2] = 0.001
    with pytest.raises(inf.NotEnoughData):
        inf.pbo_cscv(m, S=8)
    with pytest.raises(inf.NotEnoughData):
        inf.trials_sharpe(m)
    with pytest.raises(inf.NotEnoughData):
        inf.walk_forward(m, W=60, H=20)


def test_4_no_fake_sampling_error_over_the_combinations():
    """错误 6：把 C(S,S/2) 个 logit 当独立样本算标准误。

    它们来自同一份数据的重排，高度相关；所以返回值里没有 PBO 的标准误或置信区间，
    报告要引用 U3 §4 的模拟标准差（N=14 时约 0.21）。
    """
    got = inf.pbo_cscv(np.random.default_rng(0).normal(0, 0.01, (240, 6)), S=8)
    assert not {"PBO_se", "PBO_std", "PBO_ci", "PBO_ci95"} & set(got)
    assert got["combos"] == 70 and got["logits"].size == 70
    # 相关到不能当独立样本看：把 logit 当成 Bernoulli 会给出一个像模像样的假标准误
    fake = math.sqrt(got["PBO"] * (1 - got["PBO"]) / got["logits"].size)
    # 真做法：换 30 份互不相干的样本各跑一次，看 PBO 自己的散布
    spread = float(np.std([
        inf.pbo_cscv(np.random.default_rng(100 + s).normal(0, 0.01, (240, 6)), S=8)["PBO"]
        for s in range(30)], ddof=1))  # fmt: skip
    assert spread > 4 * fake  # 独立假设把不确定性低估了 4 倍以上，所以宁可不给
    assert fake < 0.05 < spread  # U3 §4 的模拟标准差约 0.21，报告里引用它


# --------------------------------------------------------------------- §5 平稳自助法


def test_5_block_lengths_are_geometric_not_fixed():
    """错误 3：`p` 写成 `b`，或每块固定长 b（那是移动块自助法，另一种方法）。"""
    T, p = 500, 0.2
    idx = inf.bootstrap_indices(T, p, np.random.default_rng(11))
    starts = [0] + [i for i in range(1, idx.size) if idx[i] != idx[i - 1] + 1]
    lengths = [
        (starts[i + 1] if i + 1 < len(starts) else idx.size) - s for i, s in enumerate(starts)
    ]
    assert max(lengths) - min(lengths) > 3  # 固定块长的话全相等
    assert abs(float(np.mean(lengths)) - 1.0 / p) < 3 * float(np.std(lengths))  # fmt: skip
    # p 与 b 不能混：p=0.2 → 平均 5 天；写成 b=0.2 会被拒绝（小于 1）
    with pytest.raises(ValueError):
        inf.stationary_bootstrap(np.random.default_rng(0).normal(0, 0.01, 200), b=0.2, B=20)


def test_5_seeding_once_and_the_fixed_draw_order_are_part_of_the_spec():
    """错误 4：循环里重新设种子（每个重复样本都一样），或改变了抽随机数的顺序。"""
    r = np.asarray(np.random.default_rng(20240605).standard_t(5, 500) * 0.008 + 0.0005, float)
    a = inf.stationary_bootstrap(r, b=10, B=50, seed=777)
    b = inf.stationary_bootstrap(r, b=10, B=50, seed=777)
    assert a["first_indices"][:5].tolist() == b["first_indices"][:5].tolist()
    assert inf.stationary_bootstrap(r, b=10, B=50, seed=778)["first_indices"][:5].tolist() != (
        a["first_indices"][:5].tolist())  # fmt: skip
    # 「两组随机数各抽满」写成交错时，第一份下标就会变；对照 U3 记下的 12 个下标
    assert a["first_indices"][:12].tolist() == [453, 454, 176, 177, 178, 179, 227, 228,
                                                160, 161, 162, 163]  # fmt: skip


def test_5_resampling_prices_changes_the_answer():
    """错误 2：对净值而不是收益重采样。"""
    r = np.asarray(np.random.default_rng(1).normal(0.0004, 0.012, 400), float)
    nav = np.cumprod(1.0 + r)
    assert inf.max_drawdown_returns(r) != inf.max_drawdown_returns(nav)
    assert inf.max_drawdown_returns(nav) == pytest.approx(0.0)  # 全正的「收益」→ 没有回撤


# ------------------------------------------------------------- §7 White's Reality Check


def test_7_recentering_is_the_only_reason_p_is_not_a_coin_flip():
    """错误 1：自助统计量没减 f̄_k → V* 的分布以 V 自己为中心，p 值永远在 0.5 附近，检验失去功效。"""
    shifts = np.array([0.0, 0.0002, 0.0004, 0.0030, 0.0001, 0.0003])
    strategies = np.asarray(np.random.default_rng(3).normal(0.0, 0.01, (400, 6)), float) + shifts
    bench = np.asarray(np.random.default_rng(4).normal(0.0003, 0.009, 400), float)
    got = inf.white_reality_check(strategies, bench, b=5, B=1000, seed=888)
    f = strategies - bench.reshape(-1, 1)
    n = f.shape[0]
    rng = np.random.default_rng(888)
    stats = np.array([
        math.sqrt(n) * f[inf.bootstrap_indices(n, 0.2, rng), :].mean(axis=0).max()
        for _ in range(300)])  # fmt: skip
    assert got["best"] == 3
    assert got["p_value"] < 0.05  # 最好的那列确实高于基准，重中心化后能拒绝
    wrong = float(np.mean(stats >= got["V"]))
    assert 0.35 < wrong < 0.85  # 不重中心化：再强的优势也只会得到 ≈ 0.5 的 p
    assert wrong > 5 * got["p_value"]


def test_7_the_grid_given_to_the_test_is_the_whole_grid():
    """错误 3：L 里只放事后看着不错的几个配置——被挑掉的列也要给基准。"""
    shifts = np.array([0.0, 0.0002, 0.0004, 0.0030, 0.0001, 0.0003])
    rng = np.random.default_rng(7)
    base = rng.normal(0.0, 0.01, (400, 6)) + shifts
    bench = rng.normal(0.0, 0.009, 400)
    only_good = base[:, [3, 4, 5]]
    p_all = inf.white_reality_check(base, bench, b=5, B=1000, seed=1)["p_value"]
    p_subset = inf.white_reality_check(only_good, bench, b=5, B=1000, seed=1)["p_value"]
    assert p_subset != p_all  # 换一批列 p 就动，所以「挑着给」必然改变结论
    assert p_subset < p_all  # 剔掉分散性大的落选列，显得更显著


def test_7_sqrt_n_on_both_sides_and_the_benchmark_line_up():
    """错误 5：两边的 √n 一边乘一边不乘。错误：基准漏一行还照算。"""
    strategies = np.random.default_rng(0).normal(0.0, 0.01, (120, 4))
    bench = np.random.default_rng(1).normal(0.0, 0.009, 120)
    got = inf.white_reality_check(strategies, bench, b=5, B=200, seed=1)
    f = strategies - bench.reshape(-1, 1)
    assert got["V"] == pytest.approx(math.sqrt(120) * float(f.mean(axis=0).max()))
    # V* 的第一个重复样本也带 √n：与手工转写逐位相同
    idx = inf.bootstrap_indices(120, 0.2, np.random.default_rng(1))
    assert got["V_star"][0] == pytest.approx(
        math.sqrt(120) * float((f[idx, :].mean(axis=0) - f.mean(axis=0)).max())
    )
    with pytest.raises(inf.NotEnoughData):
        inf.white_reality_check(strategies, bench[:-1], b=5, B=200, seed=1)


# --------------------------------------------------------------------- §8 前向跟踪


def test_8_the_bands_never_depend_on_the_realised_path():
    """错误 2：中途用模拟盘数据重估 μ、σ（或告警后改 z、k）。

    接口层面就断掉：`mu`、`sigma` 是必填参数，函数里没有估计它们的路径；
    换一条完全不同的收益序列，区间一条不变。
    """
    sig = inspect.signature(inf.forward_tracking)
    for name in ("mu", "sigma"):
        assert sig.parameters[name].default is inspect.Parameter.empty
    mu, sigma, z, k, n_min = 0.0004, 0.012, 2.3263478740408408, 5, 20
    a = inf.forward_tracking(np.zeros(80), mu, sigma, z, k, n_min)
    b = inf.forward_tracking(
        np.random.default_rng(0).normal(-0.01, 0.03, 80), mu, sigma, z, k, n_min
    )
    assert np.array_equal(a["lower"], b["lower"]) and np.array_equal(a["upper"], b["upper"])
    assert (a["mu"], a["sigma"], a["z"], a["k"], a["n_min"]) == (mu, sigma, z, k, n_min)


def test_8_calendar_days_are_not_trading_days():
    """错误 3：`n` 用日历日。这里 `n` 就是序列长度——停牌日、无成交日按 0 计入，仍然占一个 n。"""
    mu, sigma, z, k = 0.0004, 0.012, 2.3263478740408408, 5
    x = np.array([0.006] * 10 + [0.0] * 5 + [-0.006] * 10)
    got = inf.forward_tracking(x, mu, sigma, z, k=k, n_min=1)
    assert got["n"] == 25
    assert got["cum"][9] == pytest.approx(10 * 0.006)
    assert got["cum"][14] == pytest.approx(10 * 0.006)  # 停牌的 5 天不改变累计值
    assert got["cum"][24] == pytest.approx(10 * 0.006 - 10 * 0.006)
    assert got["lower"][14] == pytest.approx(mu * 15 - z * sigma * math.sqrt(15))


def test_8_simple_compound_value_is_the_wrong_thing_to_compare():
    """错误 1：拿简单收益的复利值去比 μn ± zσ√n（那个区间是对数收益之和的）。"""
    x = np.array([0.05, -0.04, 0.03, -0.02, 0.01] * 8)
    logs = inf.log_returns(x)
    assert logs.sum() != pytest.approx(float(np.prod(1.0 + x) - 1.0), rel=1e-3)
    got = inf.forward_tracking(logs, 0.0, 0.02, 1.0, 5, 1)
    assert got["cum"][-1] == pytest.approx(float(logs.sum()))


def test_8_the_alert_is_fired_by_the_rule_not_by_a_look_at_the_numbers():
    """连续 k 天才报警：回到区间内计数清零（错误 4），n_min 之前不判。"""
    mu, sigma, z = 0.0, 0.02, 2.3263478740408408
    breach_4 = np.array([-0.06, -0.06, -0.06, -0.06, 0.2])
    got = inf.forward_tracking(breach_4, mu, sigma, z, k=5, n_min=1)
    assert got["first_alert_day"] is None
    assert got["breach"][:4].tolist() == [True] * 4 and not got["breach"][4]
    again = np.concatenate([breach_4, [-0.06] * 5])
    partial = inf.forward_tracking(again, mu, sigma, z, k=5, n_min=1)
    assert partial["first_alert_day"] is None  # 第 6 天清零后只有 4 个连续越界日，不该报警
    longer = np.concatenate([breach_4, [-0.06] * 8])
    late = inf.forward_tracking(longer, mu, sigma, z, k=5, n_min=1)
    assert late["first_alert_day"] == 11 and late["streak"][4] == 0 and late["streak"][5] == 0
    assert [int(v) for v in late["streak"]] == [1, 2, 3, 4, 0, 0, 1, 2, 3, 4, 5, 6, 7]
    assert late["breach_days"] == 11
    # 同样的路径，样本数没到 n_min 之前不判：第 10、11 天还不够格
    assert inf.forward_tracking(longer, mu, sigma, z, k=5, n_min=12)["first_alert_day"] == 12
    assert inf.forward_tracking(longer, mu, sigma, z, k=5, n_min=14)["first_alert_day"] is None
