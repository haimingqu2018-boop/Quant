"""U3 算例的独立复核：换一套写法（scipy.stats / pandas / 逐元素循环）重算 U3_test_vectors.json 里的答案。

项目 .venv 里没有 scipy，所以这个脚本要用带 scipy 的解释器跑（只读 JSON，不写任何文件）：
    cd /d/workspace/claude/quant && /c/Users/15221/anaconda3/python -X utf8 review/U3_verify_vectors.py
它与 U3_gen_vectors.py 不共享任何函数。最后一行打印 FAILED: [] 表示全部一致。
"""

import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd
import scipy.special as sp
import scipy.stats as ss

J = json.loads(Path(__file__).with_name("U3_test_vectors.json").read_text(encoding="utf-8"))
Q = 244
bad = []


def chk(name, a, b, tol=1e-9):
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    ok = a.shape == b.shape and np.allclose(a, b, rtol=tol, atol=1e-12)
    print("OK  " if ok else "FAIL", name, a.ravel()[:3], b.ravel()[:3])
    if not ok:
        bad.append(name)


def sbidx(rng, T, p):
    starts = rng.integers(0, T, size=T)
    u = rng.random(T)
    out = [int(starts[0])]
    for k in range(1, T):
        out.append(int(starts[k]) if u[k] < p else (out[-1] + 1) % T)
    return np.array(out)


def perf(x):
    nav = pd.Series(np.r_[1.0, np.cumprod(1 + x)])
    return nav.iloc[-1] ** (Q / len(x)) - 1, x.mean() / x.std(ddof=1) * np.sqrt(Q), (nav / nav.cummax() - 1).min()


# ---- M1
d = J["M1_sharpe_se"]
r = np.array(d["inputs"]["series_iid"])
e = d["iid_series"]
s = pd.Series(r)
sr = s.mean() / s.std()
chk("M1 SR", sr, e["SR_per_period"])
chk("M1 skew", ss.skew(r), e["skew"])
chk("M1 kurt", ss.kurtosis(r, fisher=False), e["kurt"])
chk("M1 SE iid", np.sqrt((1 + sr**2 / 2) / len(r)), e["SE_iid_normal_per_period"])
# Pav 的写法：1 + SR^2/2 - skew*SR + 超额峰度/4*SR^2
chk("M1 SE mertens", np.sqrt((1 + sr**2 / 2 - ss.skew(r) * sr + ss.kurtosis(r) / 4 * sr**2) / len(r)), e["SE_mertens_per_period_divT"])
r2 = np.array(d["inputs"]["series_ar1"])
a = d["ar1_series"]
x = r2 - r2.mean()
rho = [(x[k:] * x[:-k]).sum() / (x * x).sum() for k in range(1, 11)]
chk("M1 acf", rho, a["acf_lag1_to_10"])
chk("M1 eta", Q / np.sqrt(Q + 2 * sum((Q - k) * rho[k - 1] for k in range(1, 11))), a["eta_q244_lags10"])
T = len(r2)
mu = r2.mean()
s2 = ((r2 - mu) ** 2).mean()
h = np.c_[r2 - mu, (r2 - mu) ** 2 - s2]
L = 5
S = np.zeros((2, 2))
for i in range(T):  # 双重循环版 Newey-West
    for j in range(max(0, i - L), min(T, i + L + 1)):
        S += (1 - abs(i - j) / (L + 1)) * np.outer(h[i], h[j])
S /= T
g = np.array([1 / np.sqrt(s2), -mu / (2 * s2**1.5)])
chk("M1 HAC se", np.sqrt(g @ S @ g / T), a["SE_hac_lag5_per_period"])
chk("M1 HAC lag0 == Mertens", a["SE_hac_lag0_per_period"], a["SE_mertens_ddof0_per_period"])
for row in d["analytic_eta_ar1"]:
    q, rr = row["q"], row["rho"]
    # AR(1) 的闭式：Var(q 期之和)/Var(单期) = q(1+rho)/(1-rho) - 2rho(1-rho^q)/(1-rho)^2
    chk(f"M1 eta AR1 closed form q={q} rho={rr}", q / np.sqrt(q * (1 + rr) / (1 - rr) - 2 * rr * (1 - rr**q) / (1 - rr) ** 2), row["eta"])

# ---- M2
m = J["M2_psr_mintrl"]["synthetic"]
den = np.sqrt(1 - ss.skew(r) * sr + (ss.kurtosis(r, fisher=False) - 1) / 4 * sr**2)
chk("M2 PSR(0)", ss.norm.cdf(sr * np.sqrt(len(r) - 1) / den), m["PSR_ref0"])
chk("M2 PSR(0.5 年化)", ss.norm.cdf((sr - 0.5 / np.sqrt(Q)) * np.sqrt(len(r) - 1) / den), m["PSR_ref_annual_0.5"])
chk("M2 MinTRL", 1 + den**2 * (ss.norm.ppf(0.95) / sr) ** 2, m["MinTRL_ref0_conf0.95_obs"])
yrs = [x["MinTRL_years"] for x in J["M2_psr_mintrl"]["paper_examples"]]
chk("M2 论文正文的 MinTRL（2.73/2.83/3.24/4.99 年）", np.round(yrs, 2), [2.73, 2.83, 3.24, 4.99])

# ---- M3
p = J["M3_dsr"]["paper_example"]
em = lambda n: (1 - np.euler_gamma) * ss.norm.ppf(1 - 1 / n) + np.euler_gamma * ss.norm.ppf(1 - 1 / (n * np.e))  # noqa: E731
chk("M3 论文 SR0", np.sqrt(0.5 / 250) * em(100), p["SR0_per_period"])
# 论文 PDF 正文能抽出的只有：N=46 → 0.9505；正态且 N=88 → 约 0.95；"only a 90% chance"
chk("M3 论文正文数字（N=46 → 0.9505；N=88 正态 → 0.95；N=100 → 0.90）", [round(p["DSR_if_N46"], 4), round(p["DSR_if_N88_and_normal"], 2), round(p["DSR"], 2)], [0.9505, 0.95, 0.90])
y = J["M3_dsr"]["synthetic"]
R = np.array(y["returns_TxN"])
df = pd.DataFrame(R)
srs = df.mean() / df.std()
chk("M3 各试验夏普", srs.values, y["SR_per_period_each"])
chk("M3 V", srs.var(), y["V_ddof1"])
C = df.corr().values
rb = C[np.triu_indices(14, 1)].mean()
chk("M3 平均相关", rb, y["avg_offdiag_corr"])
b = int(srs.values.argmax())
col = R[:, b]
for lab, N in [("N_all", 14), ("N_eff_avgcorr", rb + (1 - rb) * 14)]:
    s0 = srs.std() * em(N)
    v = ss.norm.cdf((srs[b] - s0) * np.sqrt(299) / np.sqrt(1 - ss.skew(col) * srs[b] + (ss.kurtosis(col, fisher=False) - 1) / 4 * srs[b] ** 2))
    chk("M3 DSR " + lab, v, y["results"][lab]["DSR"])
ev = np.linalg.eigvalsh(C)
chk("M3 参与率", ev.sum() ** 2 / (ev**2).sum(), y["results"]["N_eff_participation"]["N_used"])


# ---- M4（按 pypbo 的写法：rankdata + logit）
def pbo(M, S):
    T, N = M.shape
    M = M[T % S:]
    sub = len(M) // S
    idx = set(range(S))
    lg, loss = [], []
    f = lambda X: pd.DataFrame(X).mean().values / pd.DataFrame(X).std().values  # noqa: E731
    for c in itertools.combinations(range(S), S // 2):
        Jm = np.concatenate([M[i * sub:(i + 1) * sub] for i in c])
        Jb = np.concatenate([M[i * sub:(i + 1) * sub] for i in sorted(idx - set(c))])
        n = np.argmax(ss.rankdata(f(Jm)))
        lg.append(sp.logit(ss.rankdata(f(Jb))[n] / (N + 1)))
        loss.append(f(Jb)[n] < 0)
    lg = np.array(lg)
    return (lg <= 0).mean(), (lg < 0).mean(), lg, float(np.mean(loss))


t = J["M4_pbo_cscv"]
a_, b_, lg, _ = pbo(np.array(t["tiny"]["matrix_TxN"]), 4)
chk("M4 tiny PBO(<=0, <0)", [a_, b_], [t["tiny"]["result"]["PBO_le0"], t["tiny"]["result"]["PBO_lt0"]])
M4 = np.array(t["synthetic_null"]["matrix_TxN"])
a_, b_, lg, pl = pbo(M4, 8)
chk("M4 null PBO", a_, t["synthetic_null"]["result"]["PBO_le0"])
chk("M4 null logits", lg, t["synthetic_null"]["logits"])
chk("M4 null prob_oos_loss", pl, t["synthetic_null"]["result"]["prob_oos_loss"])
M4b = M4.copy()
M4b[:, 5] += 0.0015
rs = pbo(M4b, 8)
chk("M4 skill PBO / prob_oos_loss", [rs[0], rs[3]], [t["synthetic_skill"]["result"]["PBO_le0"], t["synthetic_skill"]["result"]["prob_oos_loss"]])

# ---- M5
b5 = J["M5_stationary_bootstrap"]
r5 = np.array(b5["inputs"]["series"])
rng = np.random.default_rng(777)
res = []
for i in range(1000):
    ix = sbidx(rng, 500, 0.1)
    if i == 0:
        chk("M5 第一组下标", ix[:12], b5["first_replicate_first12_indices"])
    res.append(perf(r5[ix]))
res = np.array(res)
chk("M5 点估计", perf(r5), list(b5["point"].values()))
for j, nm in enumerate(["annual_return", "sharpe_annual", "max_drawdown"]):
    chk("M5 CI " + nm, np.percentile(res[:, j], [2.5, 97.5]), b5["CI95_percentile"][nm])

ex5 = b5["block_length_rule"]["examples"]
for nm, arr in [("M5_series", r5), ("M1_series_ar1", r2), ("M1_series_iid", r)]:
    ra = pd.Series(arr - arr.mean())
    rb = pd.Series(np.abs(arr) - np.abs(arr).mean())
    r1a = (ra * ra.shift(1)).sum() / (ra * ra).sum()
    r1b = (rb * rb.shift(1)).sum() / (rb * rb).sum()
    bb = [(2 * abs(v) / (1 - v * v)) ** (2 / 3) * len(arr) ** (1 / 3) for v in (r1a, r1b)]
    chk("M5 块长规则 " + nm, min(max(bb + [5.0]), len(arr) / 10), ex5[nm]["b"])
chk("M5 块长公式对 PPW 2009 Table 1", [round(x_["b"], 2) for x_ in b5["block_length_rule"]["checks"]], [x_["paper_table1"] for x_ in b5["block_length_rule"]["checks"]])

# ---- M6
w = J["M6_walk_forward"]
P = pd.DataFrame(w["inputs"]["matrix_TxN"])
for nm, anch in [("anchored", True), ("rolling", False)]:
    ch, oo = [], []
    for st in range(120, 360, 60):
        tr = P.iloc[(0 if anch else st - 120):st]
        k = (tr.mean() / tr.std()).idxmax()
        ch.append(k)
        oo.append(P.iloc[st:st + 60, k].values)
    oo = np.concatenate(oo)
    chk("M6 选参 " + nm, ch, [g_["chosen"] for g_ in w[nm]["segments"]])
    chk("M6 指标 " + nm, perf(oo), [w[nm]["oos_annual_return"], w[nm]["oos_sharpe_annual"], w[nm]["oos_max_drawdown"]])

# ---- M7
c = J["M7_white_reality_check"]
be = np.array(c["inputs"]["benchmark"])
F = np.array(c["inputs"]["strategies_TxL"])
for lab, FF, ref in [("null", F, c["null_case"]), ("skill", F + np.eye(14)[3] * 0.0012, c["skill_case"]["result"])]:
    f = FF - be[:, None]
    fb = f.mean(0)
    V = np.sqrt(250) * fb.max()
    rng = np.random.default_rng(888)
    cnt = 0
    for i in range(1000):
        ix = sbidx(rng, 250, 0.2)
        cnt += np.sqrt(250) * (f[ix].mean(0) - fb).max() >= V
    chk("M7 V " + lab, V, ref["V"])
    chk("M7 p " + lab, cnt / 1000, ref["p_value"])

# ---- M8
f8 = J["M8_forward_tracking"]
live = np.array(f8["live_path"]["series"])
mu, sg, z = 0.0004, 0.012, ss.norm.ppf(0.99)
cum = live.cumsum()
run, al = 0, None
for n in range(1, 245):
    run = run + 1 if (n >= 20 and cum[n - 1] < mu * n - z * sg * np.sqrt(n)) else 0
    if run >= 5:
        al = n
        break
chk("M8 告警日", al, f8["live_path"]["alarm_day"])
W = np.random.default_rng(20240609).standard_normal((20000, 244)).cumsum(1)
n = np.arange(1, 245)
bel = (W < -z * np.sqrt(n)) & (n >= 20)
fa = 0
for row in bel:
    run = 0
    for v in row:
        run = run + 1 if v else 0
        if run >= 5:
            fa += 1
            break
ref = [x_ for x_ in f8["false_alarm_table"]["rows"] if abs(x_["conf_one_sided"] - 0.99) < 1e-9 and x_["k_consecutive"] == 5 and x_["horizon"] == 244][0]
chk("M8 误报率", fa / 20000, ref["false_alarm_prob"])
print("FAILED:", bad)
