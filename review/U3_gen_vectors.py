"""U3 算例生成脚本：按 U3_research_methods.md 的公式直接计算，写出 U3_test_vectors.json。

只用 numpy + 标准库（math / statistics.NormalDist / itertools），全部是合成数据。
运行：cd /d/workspace/claude/quant && PYTHONUTF8=1 .venv/Scripts/python.exe review/U3_gen_vectors.py
JSON 里的输入数组是先四舍五入到 10 位小数再参与计算的，所以以 JSON 中的数组为准。
"""

from __future__ import annotations

import json
import math
from itertools import combinations
from pathlib import Path
from statistics import NormalDist

import numpy as np

ND = NormalDist()
Z = ND.cdf
ZINV = ND.inv_cdf
EMC = 0.5772156649015329  # 欧拉-马歇罗尼常数
Q = 244  # 每年交易日数（与 src/quant/backtest/metrics.py 一致）
OUT = Path(__file__).with_name("U3_test_vectors.json")


def rnd(x):
    return np.round(np.asarray(x, float), 10)


def moments(r):
    """均值、ddof=1 标准差、总体矩偏度 m3/m2^1.5、总体矩峰度 m4/m2^2（非超额，正态=3）。"""
    r = np.asarray(r, float)
    mu = r.mean()
    d = r - mu
    m2, m3, m4 = (d**2).mean(), (d**3).mean(), (d**4).mean()
    return {"T": len(r), "mean": float(mu), "std_ddof1": float(r.std(ddof=1)),
            "std_ddof0": float(math.sqrt(m2)), "skew": float(m3 / m2**1.5), "kurt": float(m4 / m2**2)}


def acf(x, max_lag):
    x = np.asarray(x, float)
    d = x - x.mean()
    c0 = float((d * d).sum())
    return [float((d[k:] * d[:-k]).sum() / c0) for k in range(1, max_lag + 1)]


def lo_eta(q, rho):
    """Lo (2002) 的年化因子 eta(q) = q / sqrt(q + 2*sum_{k=1}^{q-1}(q-k)rho_k)；rho 只给到前 K 阶，其余当 0。"""
    s = sum((q - k) * rho[k - 1] for k in range(1, min(q - 1, len(rho)) + 1))
    return q / math.sqrt(q + 2 * s)


def hac_se(x, lag):
    """每期夏普（ddof=0）的 HAC 标准误：delta 方法 + Newey-West（Bartlett 核）。lag=0 时等于 Mertens 公式。"""
    x = np.asarray(x, float)
    T = len(x)
    mu = x.mean()
    s2 = x.var(ddof=0)
    sd = math.sqrt(s2)
    h = np.column_stack([x - mu, (x - mu) ** 2 - s2])
    S = h.T @ h / T
    for j in range(1, lag + 1):
        w = 1 - j / (lag + 1)
        G = h[j:].T @ h[:-j] / T
        S += w * (G + G.T)
    g = np.array([1 / sd, -(mu / sd) / (2 * s2)])
    return float(math.sqrt(g @ S @ g / T)), float(mu / sd)


def psr(sr, sr_ref, T, skew, kurt):
    return Z((sr - sr_ref) * math.sqrt(T - 1) / math.sqrt(1 - skew * sr + (kurt - 1) / 4 * sr * sr))


def mintrl(sr, sr_ref, skew, kurt, conf=0.95):
    return 1 + (1 - skew * sr + (kurt - 1) / 4 * sr * sr) * (ZINV(conf) / (sr - sr_ref)) ** 2


def expected_max_z(n):
    return (1 - EMC) * ZINV(1 - 1 / n) + EMC * ZINV(1 - 1 / (n * math.e))


def sr0(var_sr, n):
    return math.sqrt(var_sr) * expected_max_z(n)


def sharpe_cols(X):
    return X.mean(0) / X.std(0, ddof=1)


def avg_rank(v):
    """升序平均秩：1=最差，N=最好；并列取平均（与 scipy.stats.rankdata 默认一致）。"""
    v = np.asarray(v, float)
    return np.array([(v < x).sum() + ((v == x).sum() + 1) / 2 for x in v])


def pbo_cscv(M, S):
    M = np.asarray(M, float)
    T, N = M.shape
    M = M[T % S:]  # T 不能被 S 整除：丢掉最早的 T mod S 行（与 pypbo 一致）
    size = len(M) // S
    blocks = [M[i * size:(i + 1) * size] for i in range(S)]
    detail = []
    for c in combinations(range(S), S // 2):
        J = np.vstack([blocks[i] for i in c])
        Jbar = np.vstack([blocks[i] for i in range(S) if i not in c])
        r_is, r_oos = sharpe_cols(J), sharpe_cols(Jbar)
        n_star = int(np.argmax(r_is))
        rank_oos = float(avg_rank(r_oos)[n_star])
        w = rank_oos / (N + 1)
        detail.append({"train_blocks": list(c), "n_star": n_star, "oos_rank": rank_oos,
                       "logit": math.log(w / (1 - w)), "oos_sharpe_of_chosen": float(r_oos[n_star])})
    lam = np.array([d["logit"] for d in detail])
    return {"rows_used": len(M), "block_size": size, "n_combinations": len(detail),
            "PBO_le0": float((lam <= 0).mean()), "PBO_lt0": float((lam < 0).mean()),
            "logit_mean": float(lam.mean()),
            "prob_oos_loss": float(np.mean([d["oos_sharpe_of_chosen"] < 0 for d in detail])),
            "detail": detail}


def sb_indices(rng, T, p):
    """平稳自助法的一组下标。随机数消耗顺序固定：先 T 个起点整数，再 T 个均匀数。"""
    starts = rng.integers(0, T, size=T)
    u = rng.random(T)
    idx = np.empty(T, dtype=np.int64)
    idx[0] = starts[0]
    for t in range(1, T):
        idx[t] = starts[t] if u[t] < p else (idx[t - 1] + 1) % T
    return idx


def perf(r, q=Q):
    """年化收益（复利）、年化夏普（ddof=1，不扣无风险）、最大回撤（净值起点为 1）。"""
    r = np.asarray(r, float)
    T = len(r)
    nav = np.concatenate([[1.0], np.cumprod(1 + r)])
    ann = nav[-1] ** (q / T) - 1
    sharpe = r.mean() / r.std(ddof=1) * math.sqrt(q)
    mdd = float((nav / np.maximum.accumulate(nav) - 1).min())
    return float(ann), float(sharpe), mdd


def walk_forward(P, train, test, anchored):
    T, N = P.shape
    segs, oos = [], []
    start = train
    while start + test <= T:
        a = 0 if anchored else start - train
        s_tr = sharpe_cols(P[a:start])
        k = int(np.argmax(s_tr))
        segs.append({"train": [a, start], "test": [start, start + test], "chosen": k,
                     "train_sharpe_per_period": s_tr.tolist()})
        oos.append(P[start:start + test, k])
        start += test
    oos = np.concatenate(oos)
    ann, sh, mdd = perf(oos)
    return {"segments": segs, "oos_len": len(oos), "oos_first5": oos[:5].tolist(),
            "oos_annual_return": ann, "oos_sharpe_annual": sh, "oos_max_drawdown": mdd}


def reality_check(F, bench, B, mean_block, seed):
    f = F - bench[:, None]
    n = len(f)
    fbar = f.mean(0)
    V = float(math.sqrt(n) * fbar.max())
    rng = np.random.default_rng(seed)
    vs = np.array([math.sqrt(n) * (f[sb_indices(rng, n, 1 / mean_block)].mean(0) - fbar).max() for _ in range(B)])
    return {"n": n, "fbar": fbar.tolist(), "best_k": int(np.argmax(fbar)), "V": V,
            "Vstar_first5": vs[:5].tolist(), "Vstar_q90": float(np.percentile(vs, 90)),
            "Vstar_q95": float(np.percentile(vs, 95)),
            "p_value": float((vs >= V).mean()), "p_value_plus1": float(((vs >= V).sum() + 1) / (B + 1))}


def any_run(below, k):
    """每行是否出现过连续 k 个 True。"""
    c = np.cumsum(np.concatenate([np.zeros((below.shape[0], 1)), below.astype(float)], axis=1), axis=1)
    return ((c[:, k:] - c[:, :-k]) >= k - 0.5).any(axis=1)


def main():
    out = {"_meta": {"periods_per_year": Q, "note": "合成数据；数组已四舍五入到 10 位小数后再计算；夏普均为不扣无风险利率"}}

    # ---------------- M1 夏普标准误 ----------------
    r1 = rnd(np.random.default_rng(20240601).normal(0.0005, 0.01, 500))
    m = moments(r1)
    T = m["T"]
    sr = m["mean"] / m["std_ddof1"]
    se_iid = math.sqrt((1 + sr * sr / 2) / T)
    se_mer = math.sqrt((1 - m["skew"] * sr + (m["kurt"] - 1) / 4 * sr * sr) / T)
    se_psr = math.sqrt((1 - m["skew"] * sr + (m["kurt"] - 1) / 4 * sr * sr) / (T - 1))
    z975 = ZINV(0.975)
    eps = np.random.default_rng(20240602).normal(0, 0.01, 500)
    r2 = np.empty(500)
    r2[0] = eps[0]
    for t in range(1, 500):
        r2[t] = 0.0003 + 0.3 * r2[t - 1] + eps[t]
    r2 = rnd(r2)
    m2 = moments(r2)
    sr2 = m2["mean"] / m2["std_ddof1"]
    rho = acf(r2, 10)
    eta = lo_eta(Q, rho)
    se_hac5, sr2_d0 = hac_se(r2, 5)
    se_hac0, _ = hac_se(r2, 0)
    se_mer_d0 = math.sqrt((1 - m2["skew"] * sr2_d0 + (m2["kurt"] - 1) / 4 * sr2_d0**2) / 500)
    out["M1_sharpe_se"] = {
        "inputs": {"series_iid": r1.tolist(), "series_ar1": r2.tolist(), "acf_max_lag": 10, "hac_lag": 5,
                   "gen_iid": "np.random.default_rng(20240601).normal(0.0005, 0.01, 500)",
                   "gen_ar1": "eps=default_rng(20240602).normal(0,0.01,500); r[0]=eps[0]; r[t]=0.0003+0.3*r[t-1]+eps[t]"},
        "iid_series": {**m, "SR_per_period": sr, "SR_annual": sr * math.sqrt(Q),
                       "SE_iid_normal_per_period": se_iid, "SE_iid_normal_annual": se_iid * math.sqrt(Q),
                       "CI95_iid_normal_annual": [(sr - z975 * se_iid) * math.sqrt(Q), (sr + z975 * se_iid) * math.sqrt(Q)],
                       "SE_mertens_per_period_divT": se_mer, "SE_mertens_annual_divT": se_mer * math.sqrt(Q),
                       "SE_psr_per_period_divTminus1": se_psr,
                       "CI95_mertens_annual": [(sr - z975 * se_mer) * math.sqrt(Q), (sr + z975 * se_mer) * math.sqrt(Q)]},
        "ar1_series": {**m2, "SR_per_period": sr2, "acf_lag1_to_10": rho, "eta_q244_lags10": eta,
                       "SR_annual_naive": sr2 * math.sqrt(Q), "SR_annual_lo": sr2 * eta,
                       "SR_per_period_ddof0": sr2_d0, "SE_hac_lag5_per_period": se_hac5,
                       "SE_hac_lag0_per_period": se_hac0, "SE_mertens_ddof0_per_period": se_mer_d0},
        "analytic_eta_ar1": [{"q": q, "rho": rr, "eta": lo_eta(q, [rr**k for k in range(1, q)]), "sqrt_q": math.sqrt(q)}
                             for q, rr in [(12, 0.1), (12, -0.1), (244, 0.1), (244, 0.3)]],
    }

    # ---------------- M2 PSR / MinTRL ----------------
    ex = []
    for qq, lab in [(250, "daily"), (52, "weekly"), (12, "monthly")]:
        n = mintrl(2 / math.sqrt(qq), 1 / math.sqrt(qq), 0, 3)
        ex.append({"freq": lab, "periods_per_year": qq, "SR_annual": 2, "SR_ref_annual": 1, "skew": 0, "kurt": 3,
                   "MinTRL_obs": n, "MinTRL_years": n / qq})
    n_hfr = mintrl(2 / math.sqrt(12), 1 / math.sqrt(12), -0.72, 5.78)
    ex.append({"freq": "monthly_nonnormal", "periods_per_year": 12, "SR_annual": 2, "SR_ref_annual": 1, "skew": -0.72, "kurt": 5.78,
               "MinTRL_obs": n_hfr, "MinTRL_years": n_hfr / 12,
               "note": "偏度/峰度在论文 PDF 的公式字体里抽不出，-0.72/5.78 是凭记忆取的；算出 4.99 年与论文正文一致，反向确认"})
    out["M2_psr_mintrl"] = {
        "synthetic": {"input": "M1_sharpe_se.inputs.series_iid", "T": T, "SR_per_period": sr, "skew": m["skew"],
                      "kurt": m["kurt"], "PSR_ref0": psr(sr, 0, T, m["skew"], m["kurt"]),
                      "SR_ref_annual_0.5_per_period": 0.5 / math.sqrt(Q),
                      "PSR_ref_annual_0.5": psr(sr, 0.5 / math.sqrt(Q), T, m["skew"], m["kurt"]),
                      "MinTRL_ref0_conf0.95_obs": mintrl(sr, 0, m["skew"], m["kurt"]),
                      "MinTRL_ref0_conf0.95_years": mintrl(sr, 0, m["skew"], m["kurt"]) / Q},
        "paper_examples": ex, "paper_states_years": {"daily": 2.73, "weekly": 2.83, "monthly": 3.24, "monthly_nonnormal": 4.99},
    }

    # ---------------- M3 DSR ----------------
    srp, vp = 2.5 / math.sqrt(250), 0.5 / 250
    paper = {"N": 100, "V_annualized": 0.5, "V_per_period": vp, "T": 1250, "SR_annual": 2.5, "SR_per_period": srp,
             "skew": -3, "kurt": 10, "expected_max_z_N100": expected_max_z(100), "SR0_per_period": sr0(vp, 100),
             "DSR": psr(srp, sr0(vp, 100), 1250, -3, 10), "DSR_if_N46": psr(srp, sr0(vp, 46), 1250, -3, 10),
             "DSR_if_N88_and_normal": psr(srp, sr0(vp, 88), 1250, 0, 3),
             "paper_states": "PDF 正文可抽出的数字：N=46 → 0.9505；正态且 N=88 → 约 0.95；'only a 90% chance'。输入 N=100、V=1/2（年化夏普的方差）、skew=-3、kurt=10 在 PDF 公式字体里抽不出，凭记忆取值，由上述三个数字全部复现而反向确认"}
    rng = np.random.default_rng(20240603)
    common = rng.normal(0, 0.008, 300)
    R = rnd(np.column_stack([0.0002 + 0.00005 * j + 0.6 * common + rng.normal(0, 0.007, 300) for j in range(14)]))
    srs = sharpe_cols(R)
    best = int(np.argmax(srs))
    V = float(srs.var(ddof=1))
    C = np.corrcoef(R.T)
    Mn = 14
    rho_bar = float((C.sum() - Mn) / (Mn * (Mn - 1)))
    lam = np.sort(np.linalg.eigvalsh(C))[::-1]
    n_avg = rho_bar + (1 - rho_bar) * Mn
    n_pr = float(lam.sum() ** 2 / (lam**2).sum())
    n_95 = int(np.searchsorted(np.cumsum(lam) / lam.sum(), 0.95) + 1)
    mb = moments(R[:, best])
    res = {}
    for lab, nk in [("N_all", Mn), ("N_eff_avgcorr", n_avg), ("N_eff_participation", n_pr), ("N_eff_eig95", n_95)]:
        s0 = sr0(V, nk)
        res[lab] = {"N_used": nk, "SR0_per_period": s0, "DSR": psr(float(srs[best]), s0, 300, mb["skew"], mb["kurt"])}
    out["M3_dsr"] = {
        "paper_example": paper,
        "synthetic": {"returns_TxN": R.tolist(),
                      "gen": "rng=default_rng(20240603); common=rng.normal(0,0.008,300); 第 j 列(0..13)=0.0002+0.00005*j+0.6*common+rng.normal(0,0.007,300)，按列依次抽",
                      "T": 300, "N": 14, "SR_per_period_each": srs.tolist(), "best_index": best,
                      "SR_best_per_period": float(srs[best]), "V_ddof1": V, "skew_best": mb["skew"], "kurt_best": mb["kurt"],
                      "PSR_ref0_best": psr(float(srs[best]), 0, 300, mb["skew"], mb["kurt"]),
                      "avg_offdiag_corr": rho_bar, "corr_eigvals_desc": lam.tolist(), "results": res},
    }

    # ---------------- M4 PBO / CSCV ----------------
    tiny = np.array([[0.01, -0.02, 0.005], [0.02, 0.01, -0.01], [-0.01, 0.03, 0.02], [0.015, -0.005, 0.0],
                     [0.0, 0.02, 0.01], [-0.02, 0.01, 0.03], [0.01, 0.0, -0.02], [0.03, -0.01, 0.015]])
    rng = np.random.default_rng(20240604)
    c4 = rng.normal(0, 0.006, 243)
    R4 = rnd(np.column_stack([0.0001 + 0.4 * c4 + rng.normal(0, 0.009, 243) for _ in range(14)]))
    p4 = pbo_cscv(R4, 8)
    R4b = R4.copy()
    R4b[:, 5] += 0.0015
    p4b = pbo_cscv(R4b, 8)
    strip = lambda d: {k: v for k, v in d.items() if k != "detail"}  # noqa: E731
    out["M4_pbo_cscv"] = {
        "tiny": {"matrix_TxN": tiny.tolist(), "S": 4, "result": pbo_cscv(tiny, 4)},
        "synthetic_null": {"matrix_TxN": R4.tolist(), "S": 8,
                           "gen": "rng=default_rng(20240604); c=rng.normal(0,0.006,243); 14 列依次 0.0001+0.4*c+rng.normal(0,0.009,243)",
                           "note": "T=243 不能被 8 整除：丢最早 3 行，用后 240 行，每块 30 行",
                           "result": strip(p4), "logits": [d["logit"] for d in p4["detail"]],
                           "oos_ranks": [d["oos_rank"] for d in p4["detail"]],
                           "n_star": [d["n_star"] for d in p4["detail"]]},
        "synthetic_skill": {"change": "同一矩阵，第 5 列（从 0 数）每期 +0.0015", "S": 8, "result": strip(p4b)},
    }

    # ---------------- M5 平稳自助法 ----------------
    r5 = rnd(np.random.default_rng(20240605).standard_t(5, 500) * 0.008 + 0.0005)
    B, mean_block = 1000, 10
    rngb = np.random.default_rng(777)
    reps, first = [], None
    block_lens = []
    for i in range(B):
        idx = sb_indices(rngb, 500, 1 / mean_block)
        if i == 0:
            first = idx[:12].tolist()
        block_lens.append(500 / (1 + int((np.diff(idx) % 500 != 1).sum())))
        reps.append(perf(r5[idx]))
    reps = np.array(reps)
    names = ["annual_return", "sharpe_annual", "max_drawdown"]
    pt = perf(r5)
    out["M5_stationary_bootstrap"] = {
        "inputs": {"series": r5.tolist(), "gen": "default_rng(20240605).standard_t(5,500)*0.008+0.0005", "T": 500, "B": B,
                   "mean_block_len": mean_block, "p": 1 / mean_block, "bootstrap_seed": 777,
                   "index_algorithm": "rng=default_rng(777)；每个重复样本依次：starts=rng.integers(0,T,size=T); u=rng.random(T); idx[0]=starts[0]; t>=1: idx[t]=starts[t] if u[t]<p else (idx[t-1]+1)%T"},
        "point": dict(zip(names, pt)),
        "first_replicate_first12_indices": first,
        "first_replicate_stats": dict(zip(names, reps[0].tolist())),
        "bootstrap_mean": dict(zip(names, reps.mean(0).tolist())),
        "bootstrap_std": dict(zip(names, reps.std(0, ddof=1).tolist())),
        "CI95_percentile": {nm: [float(np.percentile(reps[:, j], 2.5)), float(np.percentile(reps[:, j], 97.5))]
                            for j, nm in enumerate(names)},
        "realized_mean_block_len_over_B": float(np.mean(block_lens)),
        "block_length_rule": {"formula": "b=(2*rho/(1-rho^2))^(2/3)*T^(1/3)",
                              "checks": [{"rho": rr, "T": tt, "b": (2 * abs(rr) / (1 - rr * rr)) ** (2 / 3) * tt ** (1 / 3), "paper_table1": ref}
                                         for rr, tt, ref in [(0.7, 200, 11.47), (0.7, 800, 18.20), (0.1, 200, 2.01), (0.1, 800, 3.20), (-0.4, 200, 5.66), (-0.4, 800, 8.99)]]},
    }

    def b_ar1(rho_, t_):
        return (2 * abs(rho_) / (1 - rho_ * rho_)) ** (2 / 3) * t_ ** (1 / 3)

    def block_rule(x):
        x = np.asarray(x, float)
        ra, rb = acf(x, 1)[0], acf(np.abs(x), 1)[0]
        raw = max(b_ar1(ra, len(x)), b_ar1(rb, len(x)), 5.0)
        return {"rho1_r": ra, "rho1_abs_r": rb, "b_ar1_r": b_ar1(ra, len(x)), "b_ar1_abs_r": b_ar1(rb, len(x)), "b": min(raw, len(x) / 10)}

    out["M5_stationary_bootstrap"]["block_length_rule"]["rule"] = "b = min(max(b_AR1(rho1(r),T), b_AR1(rho1(|r|),T), 5), T/10)"
    out["M5_stationary_bootstrap"]["block_length_rule"]["examples"] = {
        "M5_series": block_rule(r5), "M1_series_ar1": block_rule(r2), "M1_series_iid": block_rule(r1)}

    # ---------------- M6 walk-forward ----------------
    rng = np.random.default_rng(20240606)
    f = rng.normal(0, 0.007, 360)
    P = np.column_stack([0.0003 + 0.5 * f + rng.normal(0, 0.006, 360), 0.0005 + 0.5 * f + rng.normal(0, 0.008, 360),
                         -0.0001 + 0.5 * f + rng.normal(0, 0.005, 360)])
    P[180:, 1] -= 0.001
    P = rnd(P)
    full = sharpe_cols(P)
    kf = int(np.argmax(full))
    single = int(np.argmax(sharpe_cols(P[:240])))
    out["M6_walk_forward"] = {
        "inputs": {"matrix_TxN": P.tolist(), "train": 120, "test": 60, "select_by": "训练窗内每期夏普（ddof=1）最大者，并列取下标最小",
                   "gen": "rng=default_rng(20240606); f=rng.normal(0,0.007,360); 列0=0.0003+0.5f+N(0,0.006); 列1=0.0005+0.5f+N(0,0.008); 列2=-0.0001+0.5f+N(0,0.005)（三列依次抽 360 个）; 然后 P[180:,1]-=0.001"},
        "anchored": walk_forward(P, 120, 60, True), "rolling": walk_forward(P, 120, 60, False),
        "full_sample_best": {"index": kf, "sharpe_per_period": full.tolist()},
        "single_split_240_120": {"chosen_on_first_240": single, "oos_stats_last_120": dict(zip(["annual_return", "sharpe_annual", "max_drawdown"], perf(P[240:, single])))},
    }

    # ---------------- M7 White Reality Check ----------------
    rng = np.random.default_rng(20240607)
    bench = rnd(rng.normal(0.0003, 0.01, 250))
    F = rnd(np.column_stack([bench + rng.normal(0, 0.004, 250) for _ in range(14)]))
    F2 = F.copy()
    F2[:, 3] += 0.0012
    out["M7_white_reality_check"] = {
        "inputs": {"benchmark": bench.tolist(), "strategies_TxL": F.tolist(), "B": 1000, "mean_block_len": 5, "bootstrap_seed": 888,
                   "gen": "rng=default_rng(20240607); bench=rng.normal(0.0003,0.01,250); 14 列依次 bench+rng.normal(0,0.004,250)（基准与各列都先四舍五入 10 位）",
                   "index_algorithm": "同 M5；每个重复样本的同一组下标用于全部 14 列"},
        "null_case": reality_check(F, bench, 1000, 5, 888),
        "skill_case": {"change": "第 3 列（从 0 数）每期 +0.0012", "result": reality_check(F2, bench, 1000, 5, 888)},
    }

    fb = F[:, 1] - bench  # 原矩阵里事后最好的那一列，单独做 t 检验（不考虑挑选）
    t_naive = float(fb.mean() / (fb.std(ddof=1) / math.sqrt(len(fb))))
    out["M7_white_reality_check"]["naive_single_test_of_best"] = {"column": 1, "t_stat": t_naive, "p_one_sided_normal": 1 - Z(t_naive)}

    # ---------------- M8 前向跟踪 ----------------
    mu, sig = 0.0004, 0.012
    zs = {"0.95": ZINV(0.95), "0.975": ZINV(0.975), "0.99": ZINV(0.99), "0.995": ZINV(0.995)}
    band = {str(n): {"expected": mu * n, "lower_z1.645": mu * n - zs["0.95"] * sig * math.sqrt(n),
                     "lower_z2.326": mu * n - zs["0.99"] * sig * math.sqrt(n),
                     "upper_z2.326": mu * n + zs["0.99"] * sig * math.sqrt(n)} for n in (20, 40, 60, 120, 244)}
    live = rnd(np.random.default_rng(20240608).normal(-0.0015, 0.012, 244))
    cum = np.cumsum(live)
    days = np.arange(1, 245)
    n_min, k_run = 20, 5
    lower = mu * days - zs["0.99"] * sig * np.sqrt(days)
    below = (cum < lower) & (days >= n_min)
    alarm, run = None, 0
    for t in range(244):
        run = run + 1 if below[t] else 0
        if run >= k_run:
            alarm = t + 1
            break
    sims, H = 20000, 244
    Zs = np.random.default_rng(20240609).standard_normal((sims, H)).cumsum(1)  # 标准化随机游走 W_n
    sq = np.sqrt(days)[None, :]
    table = []
    for zl, zv in zs.items():
        for k in (1, 3, 5, 10):
            for h in (60, 120, 244):
                b = (Zs[:, :h] < -zv * sq[:, :h]) & (days[None, :h] >= n_min)
                table.append({"conf_one_sided": float(zl), "z": zv, "k_consecutive": k, "horizon": h, "false_alarm_prob": float(any_run(b, k).mean())})
    power = []
    for true_mu in (0.0, -0.0004, -0.0015):
        drift = (true_mu - mu) / sig
        W = Zs + drift * days[None, :]
        for h in (60, 120, 244):
            b = (W[:, :h] < -zs["0.99"] * sq[:, :h]) & (days[None, :h] >= n_min)
            power.append({"true_mu": true_mu, "horizon": h, "detect_prob": float(any_run(b, k_run).mean())})
    out["M8_forward_tracking"] = {
        "registered": {"mu_daily_log": mu, "sigma_daily_log": sig, "z": zs["0.99"], "conf_one_sided": 0.99, "k_consecutive": k_run, "n_min": n_min, "horizon": 244},
        "bands_cum_log_return": band,
        "live_path": {"series": live.tolist(), "gen": "default_rng(20240608).normal(-0.0015,0.012,244)（真实漂移为负的模拟盘）",
                      "cum_at_20_60_120": [float(cum[19]), float(cum[59]), float(cum[119])],
                      "lower_at_20_60_120": [float(lower[19]), float(lower[59]), float(lower[119])],
                      "first_day_below": int(np.argmax(below)) + 1 if below.any() else None,
                      "days_below_total": int(below.sum()), "alarm_day": alarm},
        "false_alarm_table": {"sims": sims, "seed": 20240609, "n_min": n_min,
                              "method": "W=default_rng(20240609).standard_normal((20000,244)).cumsum(1)；第 n 天越界 = W_n < -z*sqrt(n) 且 n>=n_min；告警 = 出现连续 k 天越界",
                              "rows": table},
        "power_at_registered_rule": power,
    }

    t_bt = 1456  # 假设回测样本长度，用来演示「把 mu 的估计误差也算进去」的加宽区间
    out["M8_forward_tracking"]["bands_with_mu_uncertainty"] = {
        "formula": "lower_n = mu*n - z*sigma*sqrt(n*(1+n/T_bt))", "T_bt": t_bt, "z": zs["0.99"],
        "lower": {str(n): mu * n - zs["0.99"] * sig * math.sqrt(n * (1 + n / t_bt)) for n in (20, 60, 120, 244)}}

    # ---------------- 附：期望最大值近似的误差（M3 用） ----------------
    xs = np.linspace(-10, 10, 200001)
    pdf = np.exp(-xs * xs / 2) / math.sqrt(2 * math.pi)
    cdf = np.array([Z(v) for v in xs[::100]])
    cdf = np.interp(xs, xs[::100], cdf)  # 先粗算再插值只为省时间；下面再用精确 cdf 复算一遍
    erf = np.vectorize(math.erf)
    cdf = 0.5 * (1 + erf(xs / math.sqrt(2)))
    dx = xs[1] - xs[0]
    rows = []
    for n in (2, 5, 10, 14, 21, 50, 100, 1000):
        exact = float((xs * n * pdf * cdf ** (n - 1)).sum() * dx)
        rows.append({"N": n, "approx_formula": expected_max_z(n), "exact_numeric": exact, "rel_error": expected_max_z(n) / exact - 1})
    out["M3_dsr"]["expected_max_approx_vs_exact"] = {"method": "exact = ∫ x·N·φ(x)·Φ(x)^(N-1) dx，[-10,10] 上 200001 点矩形求和", "rows": rows}

    # ---------------- 附：N=14 时 PBO 本身的抽样波动（M4 用，蒙特卡洛） ----------------
    def pbo_fast(M, S):
        Tn, N = M.shape
        size = Tn // S
        B_ = M[Tn % S:].reshape(S, size, N)
        s1, s2 = B_.sum(1), (B_**2).sum(1)
        combos = np.array(list(combinations(range(S), S // 2)))
        mask = np.zeros((len(combos), S))
        mask[np.arange(len(combos))[:, None], combos] = 1
        n = size * S // 2

        def sharpe(msk):
            a, b = msk @ s1, msk @ s2
            mean = a / n
            return mean / np.sqrt((b - n * mean**2) / (n - 1))

        r_is, r_oos = sharpe(mask), sharpe(1 - mask)
        star = r_is.argmax(1)
        chosen = r_oos[np.arange(len(combos)), star]
        rank = (r_oos < chosen[:, None]).sum(1) + 1
        return float((rank / (N + 1) <= 0.5).mean())

    chk = pbo_fast(R4, 8)
    assert abs(chk - p4["PBO_le0"]) < 1e-12, (chk, p4["PBO_le0"])  # 快速版与逐组合版一致
    rng = np.random.default_rng(20240610)
    Tn, N, sd, n_data = 1456, 14, 0.01, 300
    unit = sd / math.sqrt(Q)  # 每期均值里「年化夏普 1」对应的量
    scen = {"A_null_indep": (0.0, np.zeros(N)), "B_null_rho0.6": (0.6, np.zeros(N)), "C_null_rho0.9": (0.9, np.zeros(N)),
            "D_one_better_by_SR0.5_rho0.6": (0.6, np.eye(N)[5] * 0.5), "E_one_better_by_SR1.0_rho0.6": (0.6, np.eye(N)[5] * 1.0),
            "F_one_better_by_SR1.0_rho0.9": (0.9, np.eye(N)[5] * 1.0), "G_gradient_SR0_to_0.7_rho0.6": (0.6, np.linspace(0, 0.7, N))}
    sim = []
    for name, (rho_c, sr_add) in scen.items():
        for S in (8, 16):
            vals = []
            for _ in range(n_data):
                common_f = rng.standard_normal(Tn)
                X = sd * (math.sqrt(rho_c) * common_f[:, None] + math.sqrt(1 - rho_c) * rng.standard_normal((Tn, N))) + sr_add * unit
                vals.append(pbo_fast(X, S))
            v = np.array(vals)
            sim.append({"scenario": name, "S": S, "mean": float(v.mean()), "std": float(v.std(ddof=1)),
                        "q05": float(np.percentile(v, 5)), "q50": float(np.percentile(v, 50)), "q95": float(np.percentile(v, 95)),
                        "share_below_0.1": float((v < 0.1).mean()), "share_below_0.2": float((v < 0.2).mean()), "share_above_0.5": float((v > 0.5).mean())})
    out["M4_pbo_cscv"]["reliability_simulation_N14"] = {
        "setup": "T=1456, N=14, 日波动 1%，等相关 rho；每个场景 300 组独立数据；seed=20240610；场景按字典顺序、S=8 再 S=16 依次消耗随机数",
        "note": "蒙特卡洛结果，三位小数以内可复现；用途是说明 PBO 这个数自己有多大抽样波动，不作为单元测试的精确答案",
        "rows": sim}

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


if __name__ == "__main__":
    o = main()
    a = o["M1_sharpe_se"]
    print("M1", {k: a["iid_series"][k] for k in ("SR_per_period", "SE_iid_normal_per_period", "SE_mertens_per_period_divT")})
    print("M1 ar1", {k: a["ar1_series"][k] for k in ("SR_per_period", "eta_q244_lags10", "SE_hac_lag5_per_period", "SE_hac_lag0_per_period", "SE_mertens_ddof0_per_period")})
    print("M1 eta", a["analytic_eta_ar1"])
    print("M2", o["M2_psr_mintrl"]["synthetic"], [e["MinTRL_years"] for e in o["M2_psr_mintrl"]["paper_examples"]])
    print("M3 paper", o["M3_dsr"]["paper_example"])
    s = o["M3_dsr"]["synthetic"]
    print("M3 syn", s["best_index"], s["SR_best_per_period"], s["V_ddof1"], s["avg_offdiag_corr"], s["PSR_ref0_best"], s["results"])
    p = o["M4_pbo_cscv"]
    print("M4 tiny", p["tiny"]["result"])
    print("M4 null", p["synthetic_null"]["result"], "skill", p["synthetic_skill"]["result"])
    b = o["M5_stationary_bootstrap"]
    print("M5", b["point"], b["first_replicate_first12_indices"], b["CI95_percentile"], b["realized_mean_block_len_over_B"], b["block_length_rule"]["checks"])
    w = o["M6_walk_forward"]
    for nm in ("anchored", "rolling"):
        print("M6", nm, [g["chosen"] for g in w[nm]["segments"]], w[nm]["oos_annual_return"], w[nm]["oos_sharpe_annual"], w[nm]["oos_max_drawdown"])
    print("M6 full", w["full_sample_best"], w["single_split_240_120"])
    r = o["M7_white_reality_check"]
    print("M7 null", {k: v for k, v in r["null_case"].items() if k != "fbar"})
    print("M7 skill", {k: v for k, v in r["skill_case"]["result"].items() if k != "fbar"})
    t8 = o["M8_forward_tracking"]
    print("M8", t8["bands_cum_log_return"], {k: v for k, v in t8["live_path"].items() if k not in ("series",)})
    for row in t8["false_alarm_table"]["rows"]:
        if row["horizon"] == 244:
            print("   FA", row)
    print("M8 power", t8["power_at_registered_rule"])
    print("M8 widened", t8["bands_with_mu_uncertainty"]["lower"])
    for row in o["M3_dsr"]["expected_max_approx_vs_exact"]["rows"]:
        print("   EMAX", {k: round(v, 6) for k, v in row.items()})
    for row in p["reliability_simulation_N14"]["rows"]:
        print("   PBOSIM", {k: (round(v, 3) if isinstance(v, float) else v) for k, v in row.items()})
