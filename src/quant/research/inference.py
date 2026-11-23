"""研究推断：一个业绩数字有多少是被「试过很多次挑出来的」。

纯计算模块。输入一律是**每期（日）简单收益率**，或「交易日 × 试验」的收益矩阵
（行 = 日期，列 = 试验/参数组合；与 `review\\U3_research_methods.md` 的 `T×N` 一致）。
不碰行情、不碰账户、不碰券商，方便逐个对算例复核。

公式、出处、算例、常见实现错误的唯一权威是 `review\\U3_research_methods.md`，
数值对 `review\\U3_test_vectors.json`（顶层键 `M1_…`～`M8_…`）。本模块不自己发明公式。

## 全模块的口径（与 `backtest/metrics.py` 一致）

- 每年期数 `q = 244`。
- 每期夏普 `SR = mean(r) / std(r, ddof=1)`，年化 `= SR·√q`。
  **PSR / MinTRL / DSR 的公式里全部代每期夏普**；`metrics.summarize()["sharpe"]` 是年化值，代入前先除以 `√q`。
- 偏度 `γ3 = m3 / m2^1.5`、峰度 `γ4 = m4 / m2^2`，其中 `m_k = mean((r − mean)^k)`（除以 T，不是 T−1）。
  正态时 `γ4 = 3`，**不是超额峰度**。pandas 的 `.skew()` 做了小样本修正、`.kurt()` 是超额峰度，
  数值与这里不同，不要混用（这是 U3 §2「常见实现错误」第 3 条）。
- 正态分布函数用 `statistics.NormalDist`，不引入 scipy。
- 样本不够、含 NaN/inf 时抛 `NotEnoughData`，不返回 0 冒充结果。
"""

from __future__ import annotations

import math
from itertools import combinations
from statistics import NormalDist

import numpy as np
import numpy.typing as npt

PERIODS_PER_YEAR = 244
EULER_GAMMA = 0.5772156649
_NORMAL = NormalDist()
Z_90 = float(_NORMAL.inv_cdf(0.95))  # 单侧 95%，1.6448536…
Z_95 = float(_NORMAL.inv_cdf(0.975))  # 双侧 95%，1.9599640…


class NotEnoughData(ValueError):
    """样本太短、含缺失，或输入的形状不对，这个统计量算不出来。"""


# 所有统计量的共同下限：少于此连均值和（ddof=1 的）方差都拼不出一个可用的估计。
# 各处判「数据不足」都用这一个数，别的地方不要再写死 3。
MIN_OBS = 3


def _clean(r: npt.ArrayLike, name: str = "收益序列") -> np.ndarray:
    """转成一维 float 数组：至少 `MIN_OBS` 个观测、没有 NaN/inf、不能是二维。"""
    a = np.asarray(r, dtype=float)
    if a.ndim != 1:
        raise NotEnoughData(f"{name}要一维序列，给了 {a.ndim} 维；矩阵请用 (交易日 × 试验) 的形式")
    a = a.reshape(-1)
    if a.size < MIN_OBS:
        raise NotEnoughData(f"{name}只有 {a.size} 个观测，至少需要 {MIN_OBS} 个")
    if not np.all(np.isfinite(a)):
        raise NotEnoughData(f"{name}里有 NaN 或 inf，先补齐再算")
    return a


def _matrix(returns: npt.ArrayLike) -> np.ndarray:
    """(交易日 × 试验) 的收益矩阵：各列日期对齐、无缺失、至少 3 行。"""
    m = np.asarray(returns, dtype=float)
    if m.ndim != 2:
        raise NotEnoughData(f"收益矩阵要二维 (交易日 × 试验)，给了 {m.ndim} 维")
    if m.shape[1] < 1 or m.shape[0] < 3:
        raise NotEnoughData(f"收益矩阵是 {m.shape}，至少 3 行（交易日）")
    if not np.all(np.isfinite(m)):
        raise NotEnoughData("收益矩阵里有 NaN 或 inf：各试验的日期必须对齐且无缺失")
    return m


# ------------------------------------------------------------------ U3 §0/§1 基础量


def _flat(a: np.ndarray, sd: float) -> bool:
    """「没有波动」的判据：常量序列的 std 不是精确 0，而是 1e-18 量级的舍入噪声。

    不这样判的话，一段恒等收益会算出 SR ≈ 1e17 并一路传到 DSR、PBO 的排序里。
    阈值取数值量级的 1e-9：日频收益的真实波动在 1e-3 量级，差着 16 个数量级。
    """
    scale = max(float(np.abs(a).max()), abs(float(a.mean())), 1e-30)
    return not (sd > 1e-9 * scale)


def moments(r: npt.ArrayLike) -> dict:
    """U3 §0。均值、两种标准差、每期夏普、偏度、峰度、观测数。"""
    a = _clean(r)
    mean = float(a.mean())
    var0 = float(a.var(ddof=0))  # 除以 T
    if _flat(a, math.sqrt(max(var0, 0.0))):
        raise NotEnoughData("收益完全没有波动，夏普与标准误都没有定义")
    m2, m3, m4 = var0, float(((a - mean) ** 3).mean()), float(((a - mean) ** 4).mean())
    return {
        "T": int(a.size),
        "mean": mean,
        "std_ddof1": math.sqrt(float(a.var(ddof=1))),
        "std_ddof0": math.sqrt(var0),
        "SR": mean / math.sqrt(float(a.var(ddof=1))),
        "SR_ddof0": mean / math.sqrt(var0),
        "skew": m3 / m2**1.5,
        "kurt": m4 / m2**2,
    }


def shape_term(sr: float, skew: float, kurt: float) -> float:
    """Mertens / PSR 标准误根号里那一项 `1 − γ3·SR + (γ4−1)/4·SR²`（SR 用每期值）。"""
    return 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr**2


def sharpe_se(r: npt.ArrayLike) -> dict:
    """U3 §1a、§1b。每期夏普的标准误。

    `iid_normal` 假定独立正态；`mertens` 允许偏度与峰度（默认用它）。两者差别大说明分布形状在起作用。
    `psr` 那一项的分母是 `T − 1`（Bessel 修正，论文原式），只在做 PSR / DSR 时用。
    """
    m = moments(r)
    SR, T = m["SR"], m["T"]
    shape = shape_term(SR, m["skew"], m["kurt"])
    if shape <= 0:
        raise NotEnoughData(f"标准误的根号内是 {shape:.6g} ≤ 0（极端偏度的小样本），不取绝对值硬算")
    return {**m, "iid_normal": math.sqrt((1.0 + SR**2 / 2.0) / T),
            "mertens": math.sqrt(shape / T), "psr": math.sqrt(shape / (T - 1)),
            "shape": shape}  # fmt: skip


def acf(r: npt.ArrayLike, K: int = 10) -> np.ndarray:
    """U3 §1c 的 `ρ_1..ρ_K`：`ρ_k = Σ_{t≥k}(r_t−μ)(r_{t−k}−μ) / Σ_t (r_t−μ)²`（分母是全样本平方和）。"""
    a = _clean(r, "收益序列（自相关）")
    d = a - a.mean()
    denom = float(d @ d)
    if _flat(a, math.sqrt(max(denom / a.size, 0.0))):
        raise NotEnoughData("收益没有波动，算不出自相关")
    K = min(int(K), a.size - 1)
    return np.array([float(d[k:] @ d[:-k] / denom) for k in range(1, K + 1)])


def eta_lo(q: int, rho: npt.ArrayLike) -> float:
    """U3 §1c 的年化修正因子 `η(q) = q / sqrt(q + 2Σ_{k}(q−k)ρ_k)`。

    只取前 K 阶（`rho` 给几阶就用到几阶），其余当 0：高阶自相关的估计噪声约 `1/√T`，
    乘上 `(q−k)` 的权重会把噪声放大，一路加到 `q−1` 阶甚至会让根号里出现负数。
    """
    rs = np.asarray(rho, dtype=float).reshape(-1)
    if rs.size and not np.all(np.isfinite(rs)):
        raise NotEnoughData("自相关里有 NaN")
    s = float(q + 2.0 * sum((q - k) * float(r) for k, r in enumerate(rs, start=1)))
    if s <= 0:
        raise NotEnoughData(f"η(q) 的根号内是 {s:.6g} ≤ 0：自相关项太多或太乱，截断到更低的 K")
    return q / math.sqrt(s)


def annualized_sharpe_lo(r: npt.ArrayLike, K: int = 10, q: int = PERIODS_PER_YEAR) -> dict:
    """U3 §1c：收益有自相关时，年化夏普不是 `SR·√q` 而是 `η(q)·SR`。"""
    m = moments(r)
    rho = acf(r, K)
    return {"SR": m["SR"], "rho": rho, "eta": eta_lo(q, rho), "T": m["T"],
            "naive": m["SR"] * math.sqrt(q), "lo": m["SR"] * eta_lo(q, rho),
            "lag1": float(rho[0]), "lag1_sig": 2.0 / math.sqrt(m["T"])}  # fmt: skip


def sharpe_se_hac(r: npt.ArrayLike, L: int | None = None) -> dict:
    """U3 §1d：Newey–West 长期方差 + delta 方法的每期夏普标准误。

    矩向量 `h_t = (r_t − μ, (r_t − μ)² − σ²)`，其中 `σ²` 用 **ddof=0**；
    `Ω = Γ_0 + Σ_{j=1..L} (1 − j/(L+1))·(Γ_j + Γ_jᵀ)`，`Γ_j = (1/T)·Σ_{t=j}^{T−1} h_t h_{t−j}ᵀ`；
    `g = (1/σ, −SR/(2σ²))`，`SE = sqrt(gᵀΩg / T)`。`L = 0` 时与 §1b 的 ddof=0 版逐位相等（有测试）。

    `L` 不给时取 `floor(4·(T/100)^(2/9))`。
    """
    a = _clean(r, "收益序列（HAC）")
    T = a.size
    if L is None:
        L = max(1, math.floor(4.0 * (T / 100.0) ** (2.0 / 9.0)))
    L = int(L)
    if L < 0 or L >= T - 1:
        raise NotEnoughData(f"HAC 滞后阶 {L} 超出范围（样本 {T} 天）")
    mu = float(a.mean())
    d = a - mu
    var0 = float((d * d).mean())
    if _flat(a, math.sqrt(max(var0, 0.0))):
        raise NotEnoughData("收益没有波动，算不出 HAC 标准误")
    sd = math.sqrt(var0)
    sr0 = mu / sd
    h = np.column_stack([d, d * d - var0])
    omega = (h.T @ h) / T
    for j in range(1, L + 1):
        gamma = (h[j:].T @ h[:-j]) / T
        omega += (1.0 - j / (L + 1.0)) * (gamma + gamma.T)
    g = np.array([1.0 / sd, -sr0 / (2.0 * var0)])
    val = float(g @ omega @ g) / T
    if val <= 0:
        raise NotEnoughData(f"HAC 方差是 {val:.6g} ≤ 0，样本太短或滞后阶太大")
    return {"SE": math.sqrt(val), "L": L, "SR_ddof0": sr0, "omega": omega, "T": int(T)}


# ---------------------------------------------------------------------- U3 §2 PSR / MinTRL


def psr(sr: float, T: int, skew: float, kurt: float, sr0: float = 0.0) -> float:
    """U3 §2a：真实夏普大于 `sr0` 的把握。`sr`、`sr0` 都用**每期**值。

    它只回答抽样误差，不管这个夏普是不是从很多次尝试里挑出来的——那是 `dsr` 的事。
    定义式对 SR < SR* 照样成立，只是值很小（Φ(负数)）。不再短路成 0，保留完整信息。
    """
    if T < 3:
        raise NotEnoughData(f"PSR 需要至少 3 个观测，给了 {T}")
    shape = shape_term(sr, skew, kurt)
    if shape <= 0:
        raise NotEnoughData(f"PSR 根号内是 {shape:.6g} ≤ 0，不取绝对值硬算")
    return float(_NORMAL.cdf((sr - sr0) * math.sqrt(T - 1) / math.sqrt(shape)))


def min_trl(sr: float, skew: float, kurt: float, sr0: float = 0.0, c: float = 0.95) -> float:
    """U3 §2b：让 `PSR(sr0) ≥ c` 需要的**观测数**（除以 q 才是年数）。`sr ≤ sr0` 时无意义，返回 inf。"""
    if not 0.0 < c < 1.0:
        raise ValueError(f"置信水平 c 要在 0 与 1 之间，给了 {c}")
    if sr <= sr0:
        return math.inf
    shape = shape_term(sr, skew, kurt)
    if shape <= 0:
        raise NotEnoughData(f"MinTRL 根号内是 {shape:.6g} ≤ 0")
    return 1.0 + shape * (float(_NORMAL.inv_cdf(c)) / (sr - sr0)) ** 2


# -------------------------------------------------------------------------- U3 §3 DSR


def expected_max_normal(n_trials: float) -> float:
    """U3 §3a：N 个独立标准正态最大值的期望（大 N 近似）。

    近似式在 N ≥ 5 时比精确值高 1%～3%（对 DSR 来说偏保守，可接受），N = 2 时反而低约 8%。
    `N < 2` 返回 0——`Φ⁻¹(1 − 1/N)` 在 N=1 时是 −inf，此时 DSR 应当退化成 PSR(0)。
    N 可以是「有效试验次数」那种小数（U3 §3 的相关修正估计），不做取整。
    """
    n = float(n_trials)
    if n < 2:
        return 0.0
    a = float(_NORMAL.inv_cdf(1.0 - 1.0 / n))
    b = float(_NORMAL.inv_cdf(1.0 - 1.0 / (n * math.e)))
    return (1.0 - EULER_GAMMA) * a + EULER_GAMMA * b


def dsr(
    sr: float, T: int, skew: float, kurt: float, var_sr: float, n_trials: float,
    var_sr_is_annual: bool = False, q: int = PERIODS_PER_YEAR,
) -> dict:  # fmt: skip
    """U3 §3b、§3c：把「从 N 次试验里挑了最好的」算进基准之后的 PSR。

    `sr, skew, kurt` 是**被选中的那个试验**的每期值；`var_sr` 与 `n_trials` 是整批试验的。
    `var_sr` 必须是**每期**夏普的方差（`ddof=1`）；手上是年化夏普的方差时传 `var_sr_is_annual=True`
    （内部除以 q）。两边口径不一致是最常见的错误。
    `n_trials` 取所有为了选出这个策略而看过结果的配置数，宁多勿少——只数最终网格会低估。
    用 `effective_trials` 的相关修正估计时它是小数，这里原样代入，不取整。
    """
    v = float(var_sr)
    if v < 0:
        raise ValueError(f"夏普的方差不能是负数，给了 {var_sr}")
    if var_sr_is_annual:
        v = v / q
    n = float(n_trials)
    emax = expected_max_normal(n)
    sr0 = math.sqrt(v) * emax if n >= 2 else 0.0
    return {"DSR": psr(sr, T, skew, kurt, sr0), "SR0": sr0, "expected_max": emax,
            "n_trials": n, "V": v, "PSR0": psr(sr, T, skew, kurt, 0.0)}  # fmt: skip


def effective_trials(corr: npt.ArrayLike, share: float = 0.95) -> dict:
    """U3 §3：M 次相关试验相当于多少次独立试验。几种估计一起给，主报告用最保守的那个。

    - `all`：就是 M。把相关性当 0，最保守。
    - `mean_corr`：`ρ̄ + (1 − ρ̄)·M`（论文附录 A.3 式 (9)，按正文文字「ρ→0 时 →M、ρ→1 时 →1」还原）。
      线性插值本身没有理论依据，ρ̄ 中等时明显高估。
    - `participation`：相关矩阵特征值的参与率 `(Σλ)² / Σλ²`。一个强公共因子就能把它压得很低，可能低估。
    - `eigen_share`：解释 `share` 方差所需的特征值个数。阈值是任意的；弱相关时几乎等于 M。
    """
    c = np.asarray(corr, dtype=float)
    if c.ndim != 2 or c.shape[0] != c.shape[1] or c.shape[0] < 2:
        raise NotEnoughData(f"相关矩阵是 {c.shape}，至少 2×2")
    # 检查 NaN 值
    if np.isnan(c).any():
        raise NotEnoughData("相关矩阵里有 NaN 值，无法计算有效试验数")
    # 检查对角线是否为 1（相关矩阵的基本要求）
    if not np.allclose(np.diag(c), 1.0):
        raise ValueError("相关矩阵的对角线必须为 1")
    # 检查对称性
    if not np.allclose(c, c.T):
        raise ValueError("相关矩阵必须对称")
    M = c.shape[0]
    rho = float(c[~np.eye(M, dtype=bool)].mean())
    # 检查矩阵是否正定（特征值是否都非负）
    eigenvalues = np.linalg.eigvalsh((c + c.T) / 2.0)
    if (eigenvalues < -1e-10).any():
        raise ValueError(
            f"相关矩阵不是半正定矩阵：最小特征值 {eigenvalues.min():.6g} < 0。"
            "这通常意味着输入的不是合法的相关矩阵"
        )
    lam = np.clip(eigenvalues[::-1], 0.0, None)
    total = float(lam.sum())
    if total <= 0:
        raise NotEnoughData("相关矩阵的特征值合计为 0")
    cum = np.cumsum(lam) / total
    return {"M": M, "mean_corr": rho, "all": float(M),
            "mean_corr_method": rho + (1.0 - rho) * M,
            "participation": total**2 / float((lam**2).sum()),
            "eigen_share": float(np.searchsorted(cum, share) + 1),
            "eigenvalues": lam}  # fmt: skip


def trials_sharpe(returns: npt.ArrayLike) -> dict:
    """(交易日 × 试验) 矩阵 → 每列的每期夏普、`V`（ddof=1）、相关矩阵、最优列。DSR 的输入。"""
    m = _matrix(returns)
    sd = m.std(axis=0, ddof=1)
    bad = [int(j) for j in range(m.shape[1]) if _flat(m[:, j], float(sd[j]))]
    if bad:
        raise NotEnoughData(f"第 {bad} 列的收益没有波动，夏普没有定义；这些列不该进网格")
    srs = m.mean(axis=0) / sd
    corr = np.corrcoef(m, rowvar=False) if m.shape[1] > 1 else np.ones((1, 1))
    return {
        "SR": srs,
        "T": int(m.shape[0]),
        "V": float(srs.var(ddof=1)),
        "corr": corr,
        "n_trials": int(m.shape[1]),
        "best": int(srs.argmax()),
    }


# --------------------------------------------------------------------------- U3 §4 PBO


def rank_average(values: npt.ArrayLike, index: int) -> float:
    """升序名次（1 = 最小），并列取平均秩，等同 `scipy.stats.rankdata`。"""
    v = np.asarray(values, dtype=float).reshape(-1)
    x = float(v[index])
    return float((v < x).sum()) + (float((v == x).sum()) + 1.0) / 2.0


# CSCV 要枚举 C(S, S/2) 种切法，而这个数是按 2^S 涨的：S=16 是一万三千次，S=20 就十七万八，
# S=32 是六亿——直接跑会把内存吃光（列表先把六亿个元组全建出来）。PBO 的估计在 S=16 前后
# 已经稳定（U3 §4：logit 之间高度相关，切法再多也不增加独立信息），所以这里设一个上限，
# 越过上限说明是有人把参数当旋钮乱调，不是真要算。上限同时被 config/research.toml 的校验用。
MAX_PBO_COMBOS = 50_000


def pbo_combo_count(S: int) -> int:
    """S 块对半切一共有多少种切法，即 C(S, S/2)。"""
    S = int(S)
    if S < 2 or S % 2:
        raise ValueError(f"要偶数个块，给了 {S}")
    return math.comb(S, S // 2)


def max_pbo_S() -> int:
    """上限内最大的偶数 S，写进报错和配置校验，免得让人自己试。"""
    S = 4
    while pbo_combo_count(S + 2) <= MAX_PBO_COMBOS:
        S += 2
    return S


def pbo_cscv(returns: npt.ArrayLike, S: int = 16, select: callable | None = None) -> dict:
    """U3 §4：回测过拟合概率（CSCV）。

    问的是「一半数据上选出来的出来的最优配置，在另一半数据上排到中位数以下的频率」。
    它评价的是**选参这个过程**，不是策略赚不赚钱。指标用每期夏普（`ddof=1`）。

    - `T` 不能被 `S` 整除时丢掉**最早**的 `T mod S` 行（pypbo 的做法）。
    - 每个组合里训练集、测试集都是**按原时间顺序**拼接的 `S/2` 块。
    - 样本内最优并列时取下标最小；样本外名次并列时取平均秩。
    - `λ = 0` 的端点：论文写 `∫_{−∞}^{0}` 没说含不含端点，pypbo 用 `≤ 0`。
      只在 N 为奇数（且无并列）时与 `< 0` 有差别；本文取 `≤ 0`，同时返回 `< 0` 的值。
    - 可靠性：`C(S, S/2)` 个 logit 来自同一份数据的重排，高度相关，**不能**把它们当独立样本算 PBO 的抽样误差。
      N 只有 14 时，PBO 的模拟标准差约 0.21（见 U3 §4 的可靠性模拟），所以 0.4 与 0.6 的差别说明不了什么。
    - `select` 参数：可选的选参规则函数，输入训练集收益矩阵，输出最优列的索引。
      默认使用每期夏普 argmax。项目真实规则（如平滑选参）可通过此参数注入。
    """
    m = _matrix(returns)
    T, N = m.shape
    if N < 2:
        raise NotEnoughData(
            "PBO 至少要有 2 个配置——只有一个配置时「样本内最优在样本外排第二」没有定义"
        )
    S = int(S)
    if S < 4 or S % 2:
        raise ValueError(f"S 要是不小于 4 的偶数，给了 {S}")
    if T < 2 * S:
        raise NotEnoughData(f"{T} 行切成 {S} 块，每块不到 2 天，指标算不稳")
    n_combos = pbo_combo_count(S)
    if n_combos > MAX_PBO_COMBOS:
        raise NotEnoughData(
            f"S={S} 要枚举 {n_combos:,} 种切法，超过上限 {MAX_PBO_COMBOS:,}"
            f"（上限内最大偶数是 {max_pbo_S()}）。切法再多也不增加独立信息：这些 logit 来自同一份数据的重排，"
            "PBO 在 S=16 前后就稳了。真要跑得更快应该减少切法而不是增加。"
        )
    block = T // S
    m = m[T - block * S :, :]  # 丢最早的 T mod S 行
    chunks = [m[i * block : (i + 1) * block, :] for i in range(S)]
    combos = combinations(range(S), S // 2)

    def per_column_sharpe(a: np.ndarray) -> np.ndarray:
        sd = a.std(axis=0, ddof=1)
        bad = [int(j) for j in range(a.shape[1]) if _flat(a[:, j], float(sd[j]))]
        if bad:
            raise NotEnoughData(f"第 {bad} 列在这段样本里没有波动，样本内/外夏普无法排序")
        return a.mean(axis=0) / sd

    # 默认选参规则：每期夏普 argmax
    if select is None:
        # 写成 def 而不是 `select = lambda ...`：同一个东西，但 def 有名字、
        # 出错时的 traceback 里看得懂（E731）
        def select(train):
            return int(per_column_sharpe(train).argmax())

    lam, picks, ranks, out_negative = [], [], [], 0
    for chosen in combos:
        sel = set(chosen)
        train = np.vstack([c for i, c in enumerate(chunks) if i in sel])
        test = np.vstack([c for i, c in enumerate(chunks) if i not in sel])
        best = select(train)
        picks.append(best)
        out_sr = per_column_sharpe(test)
        rank = rank_average(out_sr, best)
        ranks.append(rank)
        omega = rank / (N + 1.0)
        lam.append(math.log(omega / (1.0 - omega)))
        if out_sr[best] < 0:
            out_negative += 1
    a = np.array(lam)
    return {"PBO": float((a <= 0).mean()), "PBO_strict": float((a < 0).mean()),
            "S": S, "N": int(N), "T_used": int(block * S), "T_dropped": int(T - block * S),
            "block": int(block), "combos": n_combos, "lambda_mean": float(a.mean()),
            "logits": a, "oos_ranks": ranks,
            "best_out_sr_negative": out_negative / n_combos, "picks": picks}  # fmt: skip


# ------------------------------------------------------------------- U3 §5 平稳自助法


def b_ar1(rho: float, T: int) -> float:
    """U3 §5 的 AR(1) 最优块长 `b = (2|ρ| / (1 − ρ²))^(2/3) · T^(1/3)`（复现 PPW 2009 Table 1 的六行）。

    ρ = 0 时块长没有信息，返回 0，由调用方的下限决定。
    """
    rho = float(rho)
    if rho == 0.0 or abs(rho) >= 1.0:
        return 0.0
    return (2.0 * abs(rho) / (1.0 - rho * rho)) ** (2.0 / 3.0) * float(T) ** (1.0 / 3.0)


def block_length(r: npt.ArrayLike, floor_b: float = 5.0, cap: float = 10.0) -> dict:
    """U3 §5 的平均块长规则【自推，建立在 Politis & White 2004 与 Patton–Politis–White 2009 之上】。

    `b_AR1(ρ, T) = (2|ρ| / (1 − ρ²))^(2/3) · T^(1/3)`；
    `b = max(floor_b, min(max(b_AR1(ρ1(r), T), b_AR1(ρ1(|r|), T)), T / cap))`。
    对 `|r|` 也算一遍：日收益本身几乎不自相关，但波动有聚集，而回撤与夏普的误差对波动聚集敏感。
    下限 5 对应一个周调仓周期；上限 `T/10` 防止块太长。下限优先于上限：短样本恰恰最需要「至少一周一个块」。
    报告时另用 `b/2` 与 `2b` 各算一遍。
    """
    a = _clean(r, "收益序列（块长）")
    T = a.size
    rho_ret = float(acf(a, 1)[0])
    rho_abs = float(acf(np.abs(a), 1)[0])
    b_ret, b_abs = b_ar1(rho_ret, T), b_ar1(rho_abs, T)
    return {"b": max(floor_b, min(max(b_ret, b_abs), T / cap)), "b_from_returns": b_ret,
            "b_from_abs": b_abs, "rho_returns": rho_ret, "rho_abs": rho_abs,
            "T": int(T)}  # fmt: skip


def bootstrap_indices(T: int, p: float, rng: np.random.Generator) -> np.ndarray:
    """平稳自助法的一组下标：每步以概率 `p` 跳到新的随机起点，否则接着上一个往后走，到末尾绕回开头。

    随机数的消耗顺序是规格的一部分：先抽满 `T` 个起点，再抽满 `T` 个均匀数（用不到的也抽）。
    换了顺序结果仍然合理，但对不上算例。
    """
    if T < 1:
        raise NotEnoughData(f"样本长度至少 1，给了 {T}")
    starts = rng.integers(0, T, size=T)
    u = rng.random(T)
    idx = np.empty(T, dtype=int)
    idx[0] = int(starts[0])
    for t in range(1, T):
        idx[t] = int(starts[t]) if u[t] < p else (idx[t - 1] + 1) % T
    return idx


def max_drawdown_returns(r: npt.ArrayLike) -> float:
    """按收益序列算最大回撤（净值 / 累计最高 − 1 的最小值）。"""
    a = _clean(r, "收益序列（回撤）")
    nav = np.cumprod(1.0 + a)
    peak = np.maximum.accumulate(np.concatenate([[1.0], nav]))[1:]
    return float((nav / peak - 1.0).min())


def annual_stats(r: npt.ArrayLike, q: int = PERIODS_PER_YEAR) -> dict:
    """年化收益（复利）、年化夏普、最大回撤。自助法对这三项给区间。"""
    a = _clean(r, "收益序列（年化）")
    T = a.size
    nav = float(np.prod(1.0 + a))
    if nav <= 0:
        raise NotEnoughData("累计净值为 0 或负数，年化没有定义")
    sd = float(a.std(ddof=1))
    if _flat(a, sd):
        raise NotEnoughData(
            "这段收益没有波动，夏普没有定义（报 0 会被读成「零优势」，见 U3 §1 边界）"
        )
    return {"T": int(T), "annual_return": nav ** (q / T) - 1.0,
            "sharpe_annual": float(a.mean() / sd * math.sqrt(q)),
            "max_drawdown": max_drawdown_returns(a)}  # fmt: skip


def stationary_bootstrap(
    r: npt.ArrayLike, b: float | None = None, B: int = 1000, seed: int = 0,
    q: int = PERIODS_PER_YEAR,
) -> dict:  # fmt: skip
    """U3 §5：平稳自助法的 95% 区间（百分位法，`np.percentile` 默认的线性插值）。

    回答的是「同样的收益过程再走 T 天，指标会落在哪」。它重排的是已经实现的那条收益路径，
    不重新生成信号，所以**不反映参数选择的偏差**（那是 DSR / PBO / Reality Check 的事）。
    最大回撤的自助均值通常比实际值更深（算例：实际 −0.144，自助均值 −0.178），
    因为实际路径只是其中一条；不要拿它去「修正」实际回撤。
    """
    a = _clean(r, "收益序列（自助）")
    T = a.size
    if b is None:
        b = block_length(a)["b"]
    b = float(b)
    if not 5.0 <= b <= T:
        raise ValueError(f"平均块长 b 要在 5（一周调仓周期）与样本长度 {T} 之间，给了 {b}")
    if B < 10:
        raise ValueError(f"重复次数 B 至少 10，给了 {B}")
    p = 1.0 / b
    rng = np.random.default_rng(seed)
    keys = ("annual_return", "sharpe_annual", "max_drawdown")
    reps: dict[str, list[float]] = {k: [] for k in keys}
    first: dict | None = None
    first_idx: np.ndarray | None = None
    for i in range(int(B)):
        idx = bootstrap_indices(T, p, rng)
        s = annual_stats(a[idx], q)
        if i == 0:
            first, first_idx = s, idx
        for k in keys:
            reps[k].append(s[k])
    res = {"b": b, "B": int(B), "seed": int(seed), "T": int(T), "point": annual_stats(a, q),
           "first_indices": first_idx, "first_replicate": first}  # fmt: skip
    for k, vals in reps.items():
        v = np.array(vals)
        res[k] = {"mean": float(v.mean()), "std": float(v.std(ddof=1)),
                  "ci95": [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))]}  # fmt: skip
    return res


# ------------------------------------------------------------------- U3 §6 walk-forward


def walk_forward(
    returns: npt.ArrayLike,
    W: int,
    H: int,
    mode: str = "anchored",
    q: int = PERIODS_PER_YEAR,
    select: callable | None = None,
) -> dict:
    """U3 §6：滚动再选参。`returns` 是 (交易日 × 试验) 矩阵，每列一个配置在整整段上各回测一次。

    - 测试窗 `[W + k·H, W + (k+1)·H)`；训练窗锚定式 `[0, W + k·H)`、滚动式 `[k·H, W + k·H)`，
      **左闭右开**，训练窗止于测试窗起点之前（把测试窗第一天算进训练窗是最常见的错）。
    - 选参规则默认「每期夏普最大，`ddof=1`，并列取下标最小」。可通过 `select` 参数注入项目真实规则。
    - 不足 `H` 的尾段丢弃。
    - 各段样本外收益**按时间顺序首尾拼成一条序列**（长度 = 段数 × H），再由这条序列算年化与回撤。
      先分段算指标再平均、或拼接净值，都是错的。

    缺口要写明：切片法等于假定换配置那天组合瞬间变成新配置的持仓，没计入这次换仓的成本，
    也忽略了新配置在边界日的持仓可能要等它的下一个调仓日才形成。所以返回里带 `changes`（换参次数），
    报告按「每次换参一次全仓换手」估成本扣减。各列的收益必须来自有足够预热数据的回测，
    否则每段开头是空仓。

    锚定式与滚动式结果差别大，本身就是参数不稳定或市场状态变化的信号。两者都**不能替代封存期**。
    """
    m = _matrix(returns)
    T, N = m.shape
    W, H = int(W), int(H)
    if mode not in ("anchored", "rolling"):
        raise ValueError(f"mode 只能是 anchored 或 rolling，给了 {mode}")
    if W < 3 or H < 1 or W + H > T:
        raise NotEnoughData(f"训练窗 {W} + 测试窗 {H} 放不下，样本只有 {T} 天（{N} 个配置）")

    # 默认选参规则：每期夏普 argmax
    if select is None:

        def select(train: np.ndarray) -> int:
            sd = train.std(axis=0, ddof=1)
            bad = [int(j) for j in range(train.shape[1]) if _flat(train[:, j], float(sd[j]))]
            if bad:
                raise NotEnoughData(f"第 {bad} 列在这段样本里没有波动，夏普无法比较")
            return int((train.mean(axis=0) / sd).argmax())

    picks, oos, segments = [], [], []
    k = 0
    while W + (k + 1) * H <= T:
        t0, t1 = W + k * H, W + (k + 1) * H
        a0 = 0 if mode == "anchored" else k * H
        train, test = m[a0:t0, :], m[t0:t1, :]
        best = select(train)
        changed = bool(k > 0 and best != picks[k - 1])
        picks.append(best)
        oos.append(test[:, best])
        # 计算训练夏普用于记录
        sd = train.std(axis=0, ddof=1)
        train_sr = train.mean(axis=0) / sd
        segments.append({"segment": k, "train": (a0, t0), "test": (t0, t1), "pick": best,
                         "changed": changed, "train_sr": train_sr})  # fmt: skip
        k += 1
    joined = np.concatenate(oos)
    return {"mode": mode, "segments": segments, "picks": picks,
            "changes": sum(1 for s in segments if s["changed"]), "oos_returns": joined,
            "oos_T": int(joined.size), **annual_stats(joined, q),
            "SR": float(joined.mean() / joined.std(ddof=1))}  # fmt: skip


# ---------------------------------------------------------- U3 §7 White's Reality Check


def white_reality_check(
    returns: npt.ArrayLike,
    bench: npt.ArrayLike,
    b: float | None = None,
    B: int = 1000,
    seed: int = 0,
) -> dict:
    """U3 §7：网格里最好的那个配置相对基准的超额，在考虑「从 L 个里挑」之后是否仍然显著。

    `f = r_k − r_0`（逐日超额），`V = √n·max_k f̄_k`；
    自助统计量 `V* = √n·max_k (f̄*_k − f̄_k)`——**减 `f̄_k` 是关键**，不减的话 `V*` 以 `V` 为中心，
    p 值永远在 0.5 附近。**同一组下标用于所有列**：各列各抽会破坏配置之间的相关，而 RC 的全部意义
    就在于利用这个相关。`p = #{V* ≥ V}/B`，另给常见的加一修正。

    统计量比的是平均超额收益而不是夏普，天然偏向高波动配置；各配置波动差别大时，先把每列缩放到
    与基准同波动再做【自推】。选 RC 而不是 Hansen SPA：它只要均值和一次自助，出错的地方少，代价是偏保守。
    """
    m = _matrix(returns)
    base = _clean(bench, "基准收益")
    n, L = m.shape
    if base.size != n:
        raise NotEnoughData(f"基准 {base.size} 行与策略矩阵 {n} 行不一致")
    f = m - base.reshape(-1, 1)
    fbar = f.mean(axis=0)
    V = math.sqrt(n) * float(fbar.max())
    if b is None:
        b = max(block_length(f[:, j])["b"] for j in range(L))
    rng = np.random.default_rng(seed)
    p0 = 1.0 / float(b)
    star = np.empty(int(B))
    for i in range(int(B)):
        idx = bootstrap_indices(n, p0, rng)
        star[i] = math.sqrt(n) * float((f[idx, :].mean(axis=0) - fbar).max())
    return {"V": V, "best": int(fbar.argmax()), "b": float(b), "B": int(B), "seed": int(seed),
            "n": int(n), "L": int(L), "mean_excess": fbar, "V_star": star,
            "V_star_p90": float(np.percentile(star, 90)),
            "V_star_p95": float(np.percentile(star, 95)),
            "p_value": float((star >= V).mean()),
            "p_value_plus_one": float(((star >= V).sum() + 1) / (B + 1))}  # fmt: skip


def naive_t_test(excess: npt.ArrayLike) -> dict:
    """对照用：只对最优那一列做单侧检验（普通的 t 统计量，不做任何多重比较修正）。

    与 RC 的 p 值并列放在一起，才看得出「从 N 个里挑 1 个」的代价。
    """
    a = _clean(excess, "超额收益")
    T = a.size
    sd = float(a.std(ddof=1))
    if _flat(a, sd):
        raise NotEnoughData("超额收益没有波动，算不出 t 统计量")
    t = float(a.mean() / (sd / math.sqrt(T)))
    return {"t": t, "p": float(1.0 - _NORMAL.cdf(t)), "mean": float(a.mean()), "T": int(T),
            "sr": float(a.mean() / sd)}  # fmt: skip


# ---------------------------------------------------------------- U3 §8 前向跟踪


def log_returns(returns: npt.ArrayLike) -> np.ndarray:
    """简单收益 → 对数收益。≤ −100% 的日收益是数据错误，直接报错（否则会算出 NaN 或 −inf）。"""
    a = _clean(returns, "收益序列（对数）")
    if (a <= -1.0).any():
        raise NotEnoughData("有 ≤ −100% 的日收益，先查数据")
    return np.log1p(a)


def forward_tracking(
    log_returns_: npt.ArrayLike, mu: float, sigma: float, z: float = 2.32635, k: int = 5,
    n_min: int = 20, t_mu: float | None = None,
) -> dict:  # fmt: skip
    """U3 §8：事前登记的那条规则，之后只执行、不解释。

    `C_n = Σ_{t=1..n} x_t`（对数收益之和）；下界 `μn − zσ√n`；从第 `n_min` 天起，
    **连续 k 个**交易日 `C_n < 下界` 才告警，中途回到区间内计数清零。

    量纲：`mu`、`sigma` 都是**每个交易日**的量（`n` 数的是交易日）。年化收益 R 与年化波动 V 要先换成
    `mu = ln(1+R)/244`、`sigma = V/√244` 再登记；把年化值直接填进来，下界会随 `n` 长得太快，告警永远不会响。
    `t_mu` 那条写法（`mu` 年化 + `√(n(1+n/T))`）不要用：这里 `scale` 与 `mu·n` 是同一个 `n`，
    传年化 `mu` 会算出 `mu·n·√n` 那种随 n^1.5 发散的区间。

    四条实现红线（U3 §8 的「常见实现错误」）：
    1. 比的是对数收益之和，不是简单收益的复利值；
    2. 登记之后不许用模拟盘数据重估 `mu`/`sigma`，也不许告警后改 `z`、`k`；
    3. `n` 是交易日，不是日历日；停牌或无成交的交易日也计入（收益记 0）；
    4. 「连续 k 天」的计数在回到区间内时必须清零。

    `t_mu` 是估计 `mu` 用的样本长度 `T_bt`：给了就把 `√n` 换成 `√(n·(1 + n/T_bt))`，把 `mu` 的估计误差算进去。
    """
    x = _clean(log_returns_, "对数收益序列")
    if sigma <= 0:
        raise ValueError(f"登记的 sigma 要大于 0，给了 {sigma}")
    if k < 1 or n_min < 1:
        raise ValueError(f"k 与 n_min 至少是 1，给了 k={k}, n_min={n_min}")
    # 量纲哨兵：这里的 mu、sigma 必须是「每天」的量。填成年化值不会报错，只会让告警永远不响——
    # 下界随 n 长得比实际累计收益快得多，任何策略跑满十年都越不了界。宁可拒绝，不要静默。
    if abs(mu) >= 0.01:
        raise ValueError(
            f"mu={mu} 不可能是日均对数收益（0.01 已是每天 10%）。给的是年化收益 R 的话，"
            "先换算：mu = ln(1+R)/244"
        )
    if sigma >= 0.1:
        raise ValueError(
            f"sigma={sigma} 不可能是日波动（0.1 已是日波动 10%）。给的是年化波动 V 的话，"
            "先换算：sigma = V/sqrt(244)"
        )
    n_all = x.size
    c = np.cumsum(x)
    n = np.arange(1, n_all + 1, dtype=float)
    scale = np.sqrt(n * (1.0 + n / t_mu)) if t_mu else np.sqrt(n)
    lower, upper = mu * n - z * sigma * scale, mu * n + z * sigma * scale
    breach = c < lower
    streak = np.zeros(n_all, dtype=int)
    run = 0
    for i in range(n_all):
        run = run + 1 if breach[i] else 0
        streak[i] = run
    armed = n >= n_min
    alert_days = np.nonzero((streak >= k) & armed)[0]
    first_breach = np.nonzero(breach & armed)[0]
    return {"cum": c, "lower": lower, "upper": upper, "breach": breach, "streak": streak,
            "n": int(n_all), "mu": float(mu), "sigma": float(sigma), "z": float(z),
            "k": int(k), "n_min": int(n_min), "t_mu": t_mu,
            "breach_days": int((breach & armed).sum()),
            "first_breach_day": int(first_breach[0] + 1) if first_breach.size else None,
            "first_alert_day": int(alert_days[0] + 1) if alert_days.size else None,
            "alert_days": [int(i + 1) for i in alert_days]}  # fmt: skip
