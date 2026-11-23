"""第 4 轮：`research/inference.py` 逐一对 `review/U3_test_vectors.json` 的算例。

这些测试的意义不是「函数返回了个数」，而是**公式与 U3 那两份文件（原文核对 + 独立复核脚本）一致**：
U3 的 `U3_verify_vectors.py` 用 scipy/pandas 换一套写法重算过 49 项，本文件用这里的实现再算一遍。
解析类容差 `rel=1e-6`；自助法与 Reality Check 按 U3 §0 的说法对到指定位（种子与随机数消耗顺序是规格的一部分）。

各节标题对应 `review/U3_research_methods.md` 的 §1…§8；「常见实现错误」那几条单独有回归测试，
集中在 `tests/test_r4_guards.py`。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant.research import inference as inf

Q = 244
VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "review" / "U3_test_vectors.json").read_text(
        encoding="utf-8"
    )
)


def close(a, b, rel=1e-6):
    assert a == pytest.approx(b, rel=rel, abs=1e-12), f"{a!r} != {b!r}"


def arr(x):
    return np.asarray(x, dtype=float)


# ------------------------------------------------------------------- U3 §1 夏普标准误


@pytest.mark.parametrize(
    ("series_key", "want_key"), [("series_iid", "iid_series"), ("series_ar1", "ar1_series")]
)
def test_m1_moments_match_the_vectors(series_key, want_key):
    m = VECTORS["M1_sharpe_se"]
    want = m[want_key]
    got = inf.moments(m["inputs"][series_key])
    for name in ("T", "mean", "std_ddof1", "std_ddof0", "skew", "kurt"):
        close(got[name], want[name])
    close(got["SR"], want["SR_per_period"])
    if "SR_per_period_ddof0" in want:
        close(got["SR_ddof0"], want["SR_per_period_ddof0"])


def test_m1_sharpe_standard_errors():
    m = VECTORS["M1_sharpe_se"]
    want, series = m["iid_series"], m["inputs"]["series_iid"]
    got = inf.sharpe_se(series)
    close(got["iid_normal"], want["SE_iid_normal_per_period"])
    close(got["mertens"], want["SE_mertens_per_period_divT"])
    close(got["psr"], want["SE_psr_per_period_divTminus1"])
    # 年化时两端与标准误都乘 √q。把年化夏普代进 SR²/2 会把那一项放大 244 倍。
    close(got["iid_normal"] * math.sqrt(Q), want["SE_iid_normal_annual"])
    close(got["mertens"] * math.sqrt(Q), want["SE_mertens_annual_divT"])
    z = 1.959964
    close(want["SR_annual"] - z * want["SE_iid_normal_annual"], want["CI95_iid_normal_annual"][0])
    close(want["SR_annual"] + z * want["SE_iid_normal_annual"], want["CI95_iid_normal_annual"][1])
    close(want["SR_annual"] - z * want["SE_mertens_annual_divT"], want["CI95_mertens_annual"][0])
    close(want["SR_annual"] + z * want["SE_mertens_annual_divT"], want["CI95_mertens_annual"][1])


def test_m1_autocorrelation_and_lo_annualization():
    m = VECTORS["M1_sharpe_se"]
    series, want = m["inputs"]["series_ar1"], m["ar1_series"]
    K = m["inputs"]["acf_max_lag"]
    np.testing.assert_allclose(inf.acf(series, K), want["acf_lag1_to_10"], rtol=1e-6, atol=1e-12)
    got = inf.annualized_sharpe_lo(series, K=K, q=Q)
    close(got["eta"], want["eta_q244_lags10"])
    close(got["naive"], want["SR_annual_naive"])
    close(got["lo"], want["SR_annual_lo"])


@pytest.mark.parametrize("case", VECTORS["M1_sharpe_se"]["analytic_eta_ar1"])
def test_m1_eta_matches_the_ar1_closed_form(case):
    """η(q) 用 AR(1) 的闭式自校验：ρ_k = ρ^k（k = 1..q−1），不截断。"""
    rho = [case["rho"] ** k for k in range(1, case["q"])]
    close(inf.eta_lo(case["q"], rho), case["eta"])


def test_m1_hac_standard_error():
    m = VECTORS["M1_sharpe_se"]
    series, want = m["inputs"]["series_ar1"], m["ar1_series"]
    close(inf.sharpe_se_hac(series, L=m["inputs"]["hac_lag"])["SE"],
          want["SE_hac_lag5_per_period"])  # fmt: skip
    close(inf.sharpe_se_hac(series, L=0)["SE"], want["SE_hac_lag0_per_period"])
    # L=0 时必须与 Mertens 的 ddof=0 版逐位相等，否则 Ω 或 g 写错了
    shape = inf.shape_term(want["SR_per_period_ddof0"], want["skew"], want["kurt"])
    close(inf.sharpe_se_hac(series, L=0)["SE"], math.sqrt(shape / want["T"]))


def test_m1_hac_default_lag_is_within_bounds():
    got = inf.sharpe_se_hac(arr(VECTORS["M1_sharpe_se"]["inputs"]["series_ar1"]))
    assert got["L"] == math.floor(4.0 * (got["T"] / 100.0) ** (2.0 / 9.0))
    assert got["SE"] > 0


# ------------------------------------------------------------------ U3 §2 PSR / MinTRL


def test_m2_psr_and_mintrl_on_the_iid_series():
    v = VECTORS["M1_sharpe_se"]["iid_series"]
    m = VECTORS["M2_psr_mintrl"]["synthetic"]
    close(inf.psr(v["SR_per_period"], m["T"], v["skew"], v["kurt"], 0.0), m["PSR_ref0"])
    sr0 = m["SR_ref_annual_0.5_per_period"]
    close(inf.psr(v["SR_per_period"], m["T"], v["skew"], v["kurt"], sr0), m["PSR_ref_annual_0.5"])
    obs = inf.min_trl(v["SR_per_period"], v["skew"], v["kurt"], 0.0, 0.95)
    close(obs, m["MinTRL_ref0_conf0.95_obs"])
    close(obs / Q, m["MinTRL_ref0_conf0.95_years"])
    # 两式互为反函数：T = MinTRL 时 PSR = c
    close(inf.psr(v["SR_per_period"], math.ceil(obs), v["skew"], v["kurt"], 0.0), 0.95, rel=1e-3)


@pytest.mark.parametrize("case", VECTORS["M2_psr_mintrl"]["paper_examples"])
def test_m2_paper_mintrl_examples(case):
    """论文 §5 的四个数（日/周/月 + 最后一行非正态）。年化夏普要先除以 √q 再代公式。"""
    q = case["periods_per_year"]
    sr = case["SR_annual"] / math.sqrt(q)
    sr0 = case["SR_ref_annual"] / math.sqrt(q)
    obs = inf.min_trl(sr, case["skew"], case["kurt"], sr0, 0.95)
    close(obs, case["MinTRL_obs"])
    close(obs / q, case["MinTRL_years"])
    for name, stated in VECTORS["M2_psr_mintrl"]["paper_states_years"].items():
        if name == case["freq"]:
            assert round(obs / q, 2) == stated


def test_m2_endpoint_behaviour():
    assert inf.min_trl(0.05, 0.0, 3.0, 0.05) == math.inf  # SR ≤ SR* 时无意义
    # SR 低于基准时 PSR 不短路成 0，而是 Φ(负 z) —— 语义上"真夏普 > 基准"的概率，很小但不为 0
    low = inf.psr(0.05, 500, 0.0, 3.0, 0.06)
    assert 0.0 < low < 0.5, f"SR 低于基准时 PSR 应落在 (0, 0.5)：实际 {low}"
    with pytest.raises(inf.NotEnoughData):
        inf.psr(1.0, 500, 5.0, 3.0, 0.0)  # 形状项 1 − γ3·SR + (γ4−1)/4·SR² = −3.5 ≤ 0，报错不硬算
    with pytest.raises(ValueError):
        inf.min_trl(0.05, 0.0, 3.0, 0.0, c=1.5)


# ------------------------------------------------------------------------- U3 §3 DSR


def test_m3_expected_max_and_paper_example():
    p = VECTORS["M3_dsr"]["paper_example"]
    close(inf.expected_max_normal(p["N"]), p["expected_max_z_N100"])
    got = inf.dsr(p["SR_per_period"], p["T"], p["skew"], p["kurt"], p["V_annualized"], p["N"],
                  var_sr_is_annual=True, q=250)  # fmt: skip
    close(got["V"], p["V_per_period"])
    close(got["SR0"], p["SR0_per_period"])
    close(got["DSR"], p["DSR"])
    for n, want in ((46, p["DSR_if_N46"]), (88, p["DSR_if_N88_and_normal"])):
        skew, kurt = (p["skew"], p["kurt"]) if n == 46 else (0.0, 3.0)
        one = inf.dsr(p["SR_per_period"], p["T"], skew, kurt, p["V_annualized"], n,
                      var_sr_is_annual=True, q=250)  # fmt: skip
        close(one["DSR"], want)


@pytest.mark.parametrize("case", VECTORS["M3_dsr"]["expected_max_approx_vs_exact"]["rows"])
def test_m3_expected_max_approximation_column(case):
    close(inf.expected_max_normal(case["N"]), case["approx_formula"])
    assert inf.expected_max_normal(1) == 0.0  # N<2 时 Φ⁻¹(0) 是 −inf，DSR 退化成 PSR(0)
    assert inf.expected_max_normal(0) == 0.0


def test_m3_dsr_from_a_trial_matrix():
    s = VECTORS["M3_dsr"]["synthetic"]
    m = arr(s["returns_TxN"])
    got = inf.trials_sharpe(m)
    np.testing.assert_allclose(got["SR"], s["SR_per_period_each"], rtol=1e-6)
    assert (got["best"], got["T"], got["n_trials"]) == (s["best_index"], s["T"], s["N"])
    close(got["V"], s["V_ddof1"])
    best = inf.moments(m[:, got["best"]])
    close(best["skew"], s["skew_best"])
    close(best["kurt"], s["kurt_best"])
    close(inf.psr(best["SR"], s["T"], best["skew"], best["kurt"], 0.0), s["PSR_ref0_best"])
    et = inf.effective_trials(got["corr"])
    close(et["mean_corr"], s["avg_offdiag_corr"])
    np.testing.assert_allclose(et["eigenvalues"], s["corr_eigvals_desc"], rtol=1e-6)
    for name, want in s["results"].items():
        one = inf.dsr(best["SR"], s["T"], best["skew"], best["kurt"], got["V"], want["N_used"])
        assert one["n_trials"] == want["N_used"], name
        close(one["SR0"], want["SR0_per_period"])
        close(one["DSR"], want["DSR"])
    # 读法：PSR(0) = 0.9993 好看，把「14 选 1」算进去就不到 0.95
    assert s["PSR_ref0_best"] > 0.99 and s["results"]["N_all"]["DSR"] < 0.95


def test_m3_n_trials_smaller_than_the_grid_understates_it():
    """只数最终网格、不数被放弃的探索，是最常见的低估：N 越小 DSR 越高。"""
    s = VECTORS["M3_dsr"]["synthetic"]
    m = arr(s["returns_TxN"])
    got = inf.trials_sharpe(m)
    best = inf.moments(m[:, got["best"]])
    few = inf.dsr(best["SR"], s["T"], best["skew"], best["kurt"], got["V"], 4)["DSR"]
    many = inf.dsr(best["SR"], s["T"], best["skew"], best["kurt"], got["V"], 40)["DSR"]
    assert few > many


# -------------------------------------------------------------------------- U3 §4 PBO


def test_m4_pbo_tiny_example():
    t = VECTORS["M4_pbo_cscv"]["tiny"]
    got = inf.pbo_cscv(arr(t["matrix_TxN"]), S=t["S"])
    r = t["result"]
    assert (got["T_used"], got["block"], got["combos"]) == (
        r["rows_used"], r["block_size"], r["n_combinations"])  # fmt: skip
    close(got["PBO"], r["PBO_le0"])
    close(got["PBO_strict"], r["PBO_lt0"])
    close(got["lambda_mean"], r["logit_mean"])
    close(got["best_out_sr_negative"], r["prob_oos_loss"])
    for detail, pick, rank, logit in zip(
        r["detail"], got["picks"], got["oos_ranks"], got["logits"], strict=True
    ):
        assert pick == detail["n_star"]
        close(rank, detail["oos_rank"])
        close(logit, detail["logit"])


def test_m4_pbo_endpoint_at_lambda_zero():
    """N 为奇数时 `λ ≤ 0` 与 `λ < 0` 会差一个组合（本文取 ≤ 0，pypbo 同）。"""
    r = VECTORS["M4_pbo_cscv"]["tiny"]["result"]
    assert r["n_combinations"] == 6
    assert r["PBO_le0"] != r["PBO_lt0"]


def test_m4_pbo_drops_the_earliest_rows_when_T_is_not_divisible():
    n = VECTORS["M4_pbo_cscv"]["synthetic_null"]
    m = arr(n["matrix_TxN"])
    assert m.shape[0] == 243 and n["S"] == 8
    got = inf.pbo_cscv(m, S=n["S"])
    assert got["T_dropped"] == 3
    assert (got["T_used"], got["block"], got["combos"]) == (240, 30, 70)
    close(got["PBO"], n["result"]["PBO_le0"])
    close(got["PBO_strict"], n["result"]["PBO_lt0"])
    close(got["lambda_mean"], n["result"]["logit_mean"])
    close(got["best_out_sr_negative"], n["result"]["prob_oos_loss"])
    assert got["picks"] == n["n_star"]
    np.testing.assert_allclose(got["logits"], arr(n["logits"]), rtol=1e-6)
    np.testing.assert_allclose(got["oos_ranks"], arr(n["oos_ranks"]), rtol=1e-6)


def test_m4_pbo_sees_a_real_edge():
    """同一份数据，第 5 列每期加 0.0015：PBO 从 0.857 掉到 0.286。"""
    s = VECTORS["M4_pbo_cscv"]
    m = arr(s["synthetic_null"]["matrix_TxN"])
    close(inf.pbo_cscv(m, S=8)["PBO"], s["synthetic_null"]["result"]["PBO_le0"])
    m2 = m.copy()
    m2[:, 5] += 0.0015
    got = inf.pbo_cscv(m2, S=8)
    close(got["PBO"], s["synthetic_skill"]["result"]["PBO_le0"])
    close(got["best_out_sr_negative"], s["synthetic_skill"]["result"]["prob_oos_loss"])


def test_m4_rank_average_handles_ties():
    close(inf.rank_average([0.3, -0.2, 0.1], 0), 3)
    close(inf.rank_average([0.3, 0.3, 0.1], 0), 2.5)
    close(inf.rank_average([0.3, 0.3, 0.1], 2), 1)


# --------------------------------------------------------------------- U3 §5 平稳自助法


@pytest.mark.parametrize("case", VECTORS["M5_stationary_bootstrap"]["block_length_rule"]["checks"])
def test_m5_block_length_ar1_reproduces_the_paper_table(case):
    close(inf.b_ar1(case["rho"], case["T"]), case["b"])
    close(inf.b_ar1(case["rho"], case["T"]), case["paper_table1"], rel=1e-2)


@pytest.mark.parametrize(
    ("example", "series_key"),
    [("M5_series", "series_iid"), ("M1_series_ar1", "series_ar1"), ("M1_series_iid", "series_iid")],
)
def test_m5_block_length_rule_on_the_vectors(example, series_key):
    """M5 那条序列的 ρ1 取自 U3 的 JSON；另两条取自 M1 的输入序列。"""
    want = VECTORS["M5_stationary_bootstrap"]["block_length_rule"]["examples"][example]
    if example == "M5_series":
        series = arr(VECTORS["M5_stationary_bootstrap"]["inputs"]["series"])
    else:
        series = arr(VECTORS["M1_sharpe_se"]["inputs"][series_key])
    got = inf.block_length(series)
    close(got["rho_returns"], want["rho1_r"])
    close(got["rho_abs"], want["rho1_abs_r"])
    close(got["b_from_returns"], want["b_ar1_r"])
    close(got["b_from_abs"], want["b_ar1_abs_r"])
    close(got["b"], want["b"])


def test_m5_bootstrap_point_estimates_and_replicates():
    v = VECTORS["M5_stationary_bootstrap"]
    got = inf.stationary_bootstrap(arr(v["inputs"]["series"]), b=v["inputs"]["mean_block_len"],
                                   B=v["inputs"]["B"], seed=v["inputs"]["bootstrap_seed"])  # fmt: skip
    for key in ("annual_return", "sharpe_annual", "max_drawdown"):
        close(got["point"][key], v["point"][key])
        close(got[key]["mean"], v["bootstrap_mean"][key])
        close(got[key]["std"], v["bootstrap_std"][key])
        close(got[key]["ci95"][0], v["CI95_percentile"][key][0])
        close(got[key]["ci95"][1], v["CI95_percentile"][key][1])
        close(got["first_replicate"][key], v["first_replicate_stats"][key])
    np.testing.assert_array_equal(got["first_indices"][:12], v["first_replicate_first12_indices"])


def test_m5_block_boundaries_wrap_around():
    """下标必须取模绕回开头（常见错误 1：到末尾不绕回，尾部被抽到的机会偏少）。"""
    idx = inf.bootstrap_indices(500, 0.1, np.random.default_rng(777))
    assert list(idx[:12]) == [453, 454, 176, 177, 178, 179, 227, 228, 160, 161, 162, 163]
    assert idx.min() >= 0 and idx.max() < 500
    # 平均块长大于样本长度时每段都会走到末尾，紧接着的下一个下标必须是 0
    long_run = inf.bootstrap_indices(40, 0.02, np.random.default_rng(3))
    ends = [i for i in range(len(long_run) - 1) if long_run[i] == 39]
    assert ends and all(long_run[i + 1] == 0 for i in ends)


def test_m5_sampling_from_nav_instead_of_returns_is_a_different_answer():
    """常见错误 2：对净值而不是收益做重采样。这里钉住「重采样的对象是收益」。"""
    r = arr(VECTORS["M5_stationary_bootstrap"]["inputs"]["series"])[:120]
    nav = np.cumprod(1.0 + r)
    a = inf.max_drawdown_returns(r)
    b = inf.max_drawdown_returns(np.diff(nav) / nav[:-1])  # 从净值反推收益，结果必须相同
    close(a, b)
    assert inf.max_drawdown_returns(nav) != a  # 直接把净值当收益，答案是错的


def test_m5_block_length_changes_the_interval():
    """报告要另给 2b 与 4b 两档：区间对块长敏感时说明结论不稳。

    base 常常落在 floor_b=5 的下限上；b/2=2.5 会被 stationary_bootstrap 拒绝，
    所以对比从 b、2b、4b 三档入手——敏感性验证的是"块长变大后区间怎么变"，
    比 b/2 更贴 U3 §5 的原意（H政 建议至少给出两档）。
    """
    v = VECTORS["M5_stationary_bootstrap"]
    r = arr(v["inputs"]["series"])
    base = inf.block_length(r)["b"]
    one = inf.stationary_bootstrap(r, b=base, B=200, seed=777)["max_drawdown"]["ci95"]
    dbl = inf.stationary_bootstrap(r, b=2 * base, B=200, seed=777)["max_drawdown"]["ci95"]
    quad = inf.stationary_bootstrap(r, b=4 * base, B=200, seed=777)["max_drawdown"]["ci95"]
    assert one != dbl != quad
    assert (one[1] - one[0]) > 0


# --------------------------------------------------------------------- U3 §6 walk-forward


def wf_matrix():
    return arr(VECTORS["M6_walk_forward"]["inputs"]["matrix_TxN"])


@pytest.mark.parametrize("mode", ["anchored", "rolling"])
def test_m6_walk_forward_matches_the_vectors(mode):
    v = VECTORS["M6_walk_forward"]
    got = inf.walk_forward(wf_matrix(), W=v["inputs"]["train"], H=v["inputs"]["test"], mode=mode)
    want = v[mode]
    assert got["oos_T"] == want["oos_len"] == got["T"]
    np.testing.assert_allclose(got["oos_returns"][:5], want["oos_first5"], rtol=1e-6)
    close(got["annual_return"], want["oos_annual_return"])
    close(got["sharpe_annual"], want["oos_sharpe_annual"])
    close(got["max_drawdown"], want["oos_max_drawdown"])
    assert got["picks"] == [s["chosen"] for s in want["segments"]]
    for seg, wseg in zip(got["segments"], want["segments"], strict=True):
        assert list(seg["train"]) == wseg["train"] and list(seg["test"]) == wseg["test"]
        np.testing.assert_allclose(seg["train_sr"], wseg["train_sharpe_per_period"], rtol=1e-6)


def test_m6_training_window_never_includes_the_first_test_day():
    """区间左闭右开：训练窗止点 == 测试窗起点（把测试窗第一天算进训练窗是最常见的错）。"""
    for mode in ("anchored", "rolling"):
        got = inf.walk_forward(wf_matrix(), W=120, H=60, mode=mode)
        for seg in got["segments"]:
            assert seg["train"][1] == seg["test"][0]
            assert seg["test"][1] - seg["test"][0] == 60
        if mode == "rolling":
            assert [s["train"][0] for s in got["segments"]] == [0, 60, 120, 180]
        else:
            assert {s["train"][0] for s in got["segments"]} == {0}


def test_m6_the_hair_thin_pick_in_segment_three():
    """锚定式第 3 段：列 2 的每期夏普 0.0216737 险胜列 1 的 0.0216311（第 5 位小数）。

    ddof、区间端点或选参规则一错，这里就会翻成列 1。
    """
    seg = VECTORS["M6_walk_forward"]["anchored"]["segments"][2]
    sr = seg["train_sharpe_per_period"]
    assert seg["chosen"] == 2
    assert sr[2] > sr[1] and sr[2] - sr[1] < 1e-4
    got = inf.walk_forward(wf_matrix(), W=120, H=60, mode="anchored")
    assert got["segments"][2]["pick"] == 2
    np.testing.assert_allclose(got["segments"][2]["train_sr"], sr, rtol=1e-6)


def test_m6_the_tail_segment_shorter_than_h_is_dropped():
    m = wf_matrix()
    assert m.shape[0] == 360
    got = inf.walk_forward(m, W=120, H=70)  # 120 + 3×70 = 330，剩下 30 天不足 70 → 丢弃
    assert len(got["segments"]) == 3
    assert got["segments"][-1]["test"] == (260, 330)
    assert got["oos_T"] == 210


def test_m6_concatenates_returns_not_nav_and_measures_the_whole_series():
    """常见错误 3、4：拼接净值、或分段年化后取平均。这里验证是在拼接后的序列上算一次。"""
    v = VECTORS["M6_walk_forward"]["anchored"]
    joined = np.concatenate(
        [wf_matrix()[s["test"][0] : s["test"][1], s["chosen"]] for s in v["segments"]]
    )
    assert joined.size == v["oos_len"]
    np.testing.assert_allclose(inf.walk_forward(wf_matrix(), W=120, H=60)["oos_returns"], joined)
    per_segment = [inf.annual_stats(joined[i * 60 : (i + 1) * 60])["sharpe_annual"]
                   for i in range(4)]  # fmt: skip
    assert inf.annual_stats(joined)["sharpe_annual"] != pytest.approx(
        float(np.mean(per_segment)), rel=1e-2
    )


def test_m6_full_sample_and_single_split_references():
    v = VECTORS["M6_walk_forward"]
    m = wf_matrix()
    sr = m.mean(axis=0) / m.std(axis=0, ddof=1)
    assert int(sr.argmax()) == v["full_sample_best"]["index"]
    np.testing.assert_allclose(sr, v["full_sample_best"]["sharpe_per_period"], rtol=1e-6)
    train, test = m[:240, :], m[240:, :]
    chosen = int((train.mean(axis=0) / train.std(axis=0, ddof=1)).argmax())
    assert chosen == v["single_split_240_120"]["chosen_on_first_240"]
    got = inf.annual_stats(test[:, chosen])
    for key, want in v["single_split_240_120"]["oos_stats_last_120"].items():
        close(got[key], want)


def test_m6_changes_are_counted():
    for mode in ("anchored", "rolling"):
        got = inf.walk_forward(wf_matrix(), W=120, H=60, mode=mode)
        want = got["picks"]
        assert got["changes"] == sum(1 for i in range(1, len(want)) if want[i] != want[i - 1])
        assert sum(s["changed"] for s in got["segments"]) == got["changes"]


# ------------------------------------------------------------- U3 §7 White's Reality Check


def rc_inputs():
    v = VECTORS["M7_white_reality_check"]
    return arr(v["inputs"]["strategies_TxL"]), arr(v["inputs"]["benchmark"])


@pytest.mark.parametrize("key", ["null_case", "skill_case"])
def test_m7_reality_check_matches_the_vectors(key):
    v = VECTORS["M7_white_reality_check"]
    strategies, bench = rc_inputs()
    want = v[key]
    if key == "skill_case":
        strategies = strategies.copy()
        strategies[:, 3] += 0.0012
        want = want["result"]
    got = inf.white_reality_check(strategies, bench, b=5, B=1000, seed=888)
    np.testing.assert_allclose(got["mean_excess"], want["fbar"], rtol=1e-6)
    assert got["best"] == want["best_k"]
    close(got["V"], want["V"])
    np.testing.assert_allclose(got["V_star"][:5], want["Vstar_first5"], rtol=1e-6)
    close(got["V_star_p90"], want["Vstar_q90"])
    close(got["V_star_p95"], want["Vstar_q95"])
    assert got["p_value"] == pytest.approx(want["p_value"], abs=1e-12)
    close(got["p_value_plus_one"], want["p_value_plus1"])


def test_m7_recentering_makes_the_two_cases_share_their_null_distribution():
    """两种情形的 V* 完全相同：`f̄*_k − f̄_k` 把整列加上的常数消掉了。

    这正是「忘了减 f̄_k」（§7 错误 1）会让 p 值永远在 0.5 附近的原因。
    """
    strategies, bench = rc_inputs()
    a = inf.white_reality_check(strategies, bench, b=5, B=1000, seed=888)
    s2 = strategies.copy()
    s2[:, 3] += 0.0012
    b = inf.white_reality_check(s2, bench, b=5, B=1000, seed=888)
    np.testing.assert_allclose(a["V_star"], b["V_star"], rtol=1e-9)


def test_m7_one_index_set_for_all_columns():
    """各列各抽各的下标会破坏配置之间的相关（§7 错误 2）。这里核对下标是共享的。"""
    strategies, bench = rc_inputs()
    n = strategies.shape[0]
    idx = inf.bootstrap_indices(n, 0.2, np.random.default_rng(888))
    f = strategies - bench.reshape(-1, 1)
    fbar = f.mean(axis=0)
    manual = math.sqrt(n) * float((f[idx, :].mean(axis=0) - fbar).max())
    got = inf.white_reality_check(strategies, bench, b=5, B=1, seed=888)
    close(got["V_star"][0], manual)


def test_m7_naive_single_test_looks_significant_while_rc_does_not():
    v = VECTORS["M7_white_reality_check"]
    strategies, bench = rc_inputs()
    col = v["naive_single_test_of_best"]["column"]
    assert col == 1
    got = inf.naive_t_test(strategies[:, col] - bench)
    close(got["t"], v["naive_single_test_of_best"]["t_stat"])
    close(got["p"], v["naive_single_test_of_best"]["p_one_sided_normal"])
    rc = inf.white_reality_check(strategies, bench, b=5, B=1000, seed=888)
    assert got["p"] < 0.05 < rc["p_value"]  # 「14 选 1」的代价


def test_m7_takes_the_maximum_not_the_absolute_value():
    """§7 错误 4：对 |f̄| 取最大会变成双侧检验。这里造一个「最差的那列偏离最大」的矩阵。"""
    m = np.column_stack([np.full(60, -0.002), np.full(60, 0.0001)])
    bench = np.zeros(60)
    got = inf.white_reality_check(m, bench, b=5, B=20, seed=1)
    assert got["best"] == 1  # 而不是绝对值更大的第 0 列
    assert got["V"] == pytest.approx(math.sqrt(60) * 0.0001)


def test_m7_benchmark_must_line_up_with_the_matrix():
    strategies, bench = rc_inputs()
    with pytest.raises(inf.NotEnoughData):
        inf.white_reality_check(strategies, bench[:100], b=5, B=50, seed=1)


# -------------------------------------------------------------------- U3 §8 前向跟踪


def m8_registered():
    r = VECTORS["M8_forward_tracking"]["registered"]
    return r["mu_daily_log"], r["sigma_daily_log"], r["z"], r["k_consecutive"], r["n_min"]


def test_m8_bands_on_cumulative_log_returns():
    mu, sigma, z, k, n_min = m8_registered()
    for n_str, want in VECTORS["M8_forward_tracking"]["bands_cum_log_return"].items():
        n = int(n_str)
        got = inf.forward_tracking(np.zeros(n), mu, sigma, z, k, n_min)
        close(got["lower"][-1], want["lower_z2.326"])
        close(got["upper"][-1], want["upper_z2.326"])
        low1645 = inf.forward_tracking(np.zeros(n), mu, sigma, 1.6448536269514715, k, n_min)
        close(low1645["lower"][-1], want["lower_z1.645"])
        # 区间的中心是 μn（对数收益之和的期望），不是简单收益的复利值
        close((got["lower"][-1] + got["upper"][-1]) / 2.0, want["expected"])


def test_m8_the_live_path_alerts_only_on_day_155():
    """第 43 天首次越界，随后回到区间内，第 155 天才第一次凑满连续 5 天。"""
    path = VECTORS["M8_forward_tracking"]["live_path"]
    mu, sigma, z, k, n_min = m8_registered()
    got = inf.forward_tracking(arr(path["series"]), mu, sigma, z, k, n_min)
    for idx, want in zip([19, 59, 119], path["cum_at_20_60_120"], strict=True):
        close(got["cum"][idx], want)
    for idx, want in zip([19, 59, 119], path["lower_at_20_60_120"], strict=True):
        close(got["lower"][idx], want)
    assert got["first_breach_day"] == path["first_day_below"]
    assert got["breach_days"] == path["days_below_total"]
    assert got["first_alert_day"] == path["alarm_day"]
    assert got["streak"][got["first_alert_day"] - 1] == k
    assert got["streak"][got["first_alert_day"] - 2] == k - 1
    # 简单收益的复利值比对数收益之和：两者不同，规则用的是后者
    simple = float(np.prod(1.0 + arr(path["series"])) - 1.0)
    assert got["cum"][-1] != pytest.approx(simple, rel=1e-3)


def test_m8_streak_resets_when_back_inside_the_band():
    x = np.array([-0.06, -0.06, -0.06, 0.12] + [-0.06] * 6)
    got = inf.forward_tracking(x, 0.0, 0.02, 2.3263478740408408, k=5, n_min=1)
    assert list(got["streak"]) == [1, 2, 3, 0, 1, 2, 3, 4, 5, 6]
    assert got["first_alert_day"] == 9
    assert got["alert_days"] == [9, 10]
    assert got["breach_days"] == 9


def test_m8_n_min_gates_the_alert_and_counts_trading_days():
    x = np.array([0.0] * 3 + [-0.05] * 7)
    early = inf.forward_tracking(x, 0.0, 0.02, 2.3263478740408408, k=5, n_min=20)
    assert early["first_alert_day"] is None and early["breach_days"] == 0
    ok = inf.forward_tracking(x, 0.0, 0.02, 2.3263478740408408, k=5, n_min=6)
    assert ok["first_alert_day"] == 10 and ok["breach_days"] == 5
    # 停牌与无成交的交易日要计入（收益记 0），不能删掉
    with_zero = np.concatenate([[0.0] * 3, x])
    shifted = inf.forward_tracking(with_zero, 0.0, 0.02, 2.3263478740408408, k=5, n_min=6)
    assert shifted["first_alert_day"] == 13 and shifted["n"] == 13


def test_m8_mu_uncertainty_widens_the_band():
    v = VECTORS["M8_forward_tracking"]["bands_with_mu_uncertainty"]
    mu, sigma, z, k, n_min = m8_registered()
    for n_str, want in v["lower"].items():
        n = int(n_str)
        got = inf.forward_tracking(np.zeros(n), mu, sigma, z, k, n_min, t_mu=v["T_bt"])
        plain = inf.forward_tracking(np.zeros(n), mu, sigma, z, k, n_min)
        close(got["lower"][-1], want)
        assert got["lower"][-1] < plain["lower"][-1]  # 只会更宽


def test_m8_log_returns_refuses_impossible_days():
    close(inf.log_returns([0.05, -0.02, 0.01])[0], math.log(1.05))
    with pytest.raises(inf.NotEnoughData):
        inf.log_returns([0.01, 0.02, -1.2, 0.0])


def test_m8_the_registered_rule_is_the_one_with_5_percent_false_alarms():
    """登记值 z=2.326、k=5、n_min=20：244 天里误报 0.0495；每天拿单侧 95% 下界去比是 0.254。"""
    rows = {(r["conf_one_sided"], r["k_consecutive"], r["horizon"]): r["false_alarm_prob"]
            for r in VECTORS["M8_forward_tracking"]["false_alarm_table"]["rows"]}  # fmt: skip
    assert rows[(0.99, 5, 244)] == pytest.approx(0.0495, abs=5e-3)
    assert rows[(0.95, 1, 244)] == pytest.approx(0.25445, abs=5e-3)
    assert rows[(0.99, 1, 244)] < rows[(0.95, 1, 244)]  # z 越大越不容易误报
    assert rows[(0.99, 10, 244)] < rows[(0.99, 1, 244)]  # k 越大越不容易误报
    assert m8_registered()[2:] == (2.3263478740408408, 5, 20)


# ------------------------------------------------------------------------ 输入与边界


def test_inputs_are_checked_not_silently_zeroed():
    with pytest.raises(inf.NotEnoughData):
        inf.moments([0.01, 0.02])
    with pytest.raises(inf.NotEnoughData):
        inf.moments([0.01, float("nan"), 0.02])
    with pytest.raises(inf.NotEnoughData):
        inf.moments([1.0, 1.0, 1.0])  # 零波动
    with pytest.raises(inf.NotEnoughData):
        inf.moments(np.zeros((3, 3)))  # 一维序列不接受二维输入
    with pytest.raises(inf.NotEnoughData):
        inf.pbo_cscv(np.zeros((6, 3)), S=4)  # 每块不到 2 天
    with pytest.raises(inf.NotEnoughData):
        inf.pbo_cscv(np.ones((3, 3)), S=8)  # 每块不到 1 天
    with pytest.raises(ValueError):
        inf.pbo_cscv(np.random.default_rng(0).normal(0, 0.01, (40, 3)), S=7)
    with pytest.raises(inf.NotEnoughData):
        inf.walk_forward(np.zeros((10, 2)), W=8, H=5)
    with pytest.raises(ValueError):
        inf.walk_forward(np.zeros((30, 2)), W=10, H=5, mode="forward")
    with pytest.raises(ValueError):
        inf.stationary_bootstrap(np.random.default_rng(0).normal(0, 0.01, 60), b=0.5, B=20, seed=1)
    with pytest.raises(ValueError):
        inf.stationary_bootstrap(np.random.default_rng(0).normal(0, 0.01, 60), b=200, B=20, seed=1)
    with pytest.raises(ValueError):
        inf.stationary_bootstrap(np.random.default_rng(0).normal(0, 0.01, 60), b=5, B=5, seed=1)
    with pytest.raises(inf.NotEnoughData):
        inf.stationary_bootstrap([0.01] * 60, b=5, B=20, seed=1)  # 恒等收益：夏普无定义
    with pytest.raises(ValueError):
        inf.forward_tracking(np.zeros(30), 0.0, 0.0, 2.3, 5, 20)
    with pytest.raises(ValueError):
        inf.forward_tracking(np.zeros(30), 0.0, 0.02, 2.3, 0, 20)


def test_matrix_shape_convention_is_dates_by_trials():
    m = np.array([[0.01, 0.0], [0.02, 0.01], [-0.01, 0.0], [0.0, 0.02], [0.03, -0.01]])
    got = inf.trials_sharpe(m)
    assert (got["T"], got["n_trials"]) == (5, 2)
    assert got["corr"].shape == (2, 2)
    assert inf.effective_trials(got["corr"])["M"] == 2
    with pytest.raises(inf.NotEnoughData):
        inf.trials_sharpe(np.array([0.01, 0.02, 0.03]))  # 一维不是矩阵
    with pytest.raises(inf.NotEnoughData):
        inf.effective_trials(np.ones((3, 4)))


def test_matrix_with_missing_dates_is_refused_not_dropped():
    m = np.array([[0.01, 0.0], [0.02, float("nan")], [-0.01, 0.0], [0.0, 0.02]])
    with pytest.raises(inf.NotEnoughData):
        inf.pbo_cscv(m, S=4)
    with pytest.raises(inf.NotEnoughData):
        inf.trials_sharpe(m)


def test_max_drawdown_and_annual_stats_line_up_with_the_engine():
    from quant.backtest import metrics

    nav = np.array([1.0, 1.2, 0.9, 1.0, 1.3])
    r = np.diff(nav) / nav[:-1]
    close(inf.max_drawdown_returns(r), float((nav / np.maximum.accumulate(nav) - 1.0).min()))
    series = pd.Series(nav, index=pd.date_range("2023-01-03", periods=nav.size))
    close(metrics.max_drawdown_info(series)["max_drawdown"], inf.max_drawdown_returns(r), rel=1e-9)
    got = inf.annual_stats(r)
    close(got["annual_return"], (nav[-1] / nav[0]) ** (Q / r.size) - 1.0)
    close(got["sharpe_annual"], metrics.summarize(series)["sharpe"], rel=1e-3)
