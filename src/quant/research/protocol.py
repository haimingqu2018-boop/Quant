"""研究规程的执行：样本划分、封存期保护、试验日志、参数网格、基准。

防过拟合靠的是流程而不是自觉：
- 每一次回测都记入试验日志（research/trials.jsonl，随代码一起入库），包括结果不好的。
- 结束日期落在封存期内的回测默认被拒绝；解除封存要显式声明，日志里会留下记录。
"""

from __future__ import annotations

import json
import subprocess
import tomllib
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import pandas as pd

from quant import paths
from quant.backtest import metrics
from quant.backtest.runner import BacktestResult, run_backtest, total_return_index
from quant.backtest.simulator import SimConfig
from quant.config import CostModel, Universe
from quant.market import MarketData
from quant.research import inference as inf
from quant.risk.overlay import Overlay
from quant.strategy import etf_rotation as strategies


class HoldoutSealed(PermissionError):
    pass


@dataclass(frozen=True)
class InferenceSettings:
    """统计推断的事前设定。改任何一项，两次报告的数字就不可比，所以只从配置文件读，不给默认值兜底。"""

    benchmark: str
    pbo_S: tuple[int, ...]
    walk_W: int
    walk_H: int
    bootstrap_B: int
    seed: int

    BENCHMARKS = ("equal_weight_frictionless",)

    def benchmark_returns(self, market, universe, start, end) -> pd.Series:
        """按写定的名字算基准的逐日收益。名字不认识时报错，不退回默认基准。"""
        if self.benchmark not in self.BENCHMARKS:
            raise ValueError(
                f"[inference] benchmark 写的是 {self.benchmark!r}，程序只实现了 {list(self.BENCHMARKS)}"
            )
        nav = equal_weight_index(market, universe.symbols, start, end)
        returns = nav.pct_change(fill_method=None).iloc[1:]
        return returns


@dataclass(frozen=True)
class ForwardTracking:
    """前向跟踪的事前登记。`None`（配置里没有这一段）是合法状态：日报会写「未登记，不做跟踪」。"""

    registered_at: str
    account: str
    mu: float
    sigma: float
    z: float
    k: int
    n_min: int
    H: int
    replay_divergence_log: float
    action: str
    revisions: tuple = ()

    def check(self) -> None:
        if not (self.sigma > 0 and self.z > 0):
            raise ValueError("前向跟踪登记里的 sigma、z 必须是正数")
        if self.k < 1 or self.n_min < 1:
            raise ValueError("前向跟踪登记里的 k、n_min 至少是 1")
        if self.H != metrics.TRADING_DAYS_PER_YEAR:
            raise ValueError(
                f"前向跟踪登记里的 H={self.H}，与回测的每年交易日数 "
                f"{metrics.TRADING_DAYS_PER_YEAR} 不一致；两者必须同口径，否则年化就是错的"
            )
        if self.replay_divergence_log <= 0:
            raise ValueError("replay_divergence_log 必须是正数（累计对数收益的容差）")
        # 量纲哨兵：判据按「每天」写（C_n = μn ± σ√n，n 是交易日数）。
        # 日均对数收益到 0.01 已经是每天 +10%（年化 e^2.44−1 ≈ 1000%），只可能是把年化值填了进来；
        # 反过来填了年化值也不会报错——它会一路「正常」直到告警永远不响。
        if abs(self.mu) >= 0.01:
            raise ValueError(
                f"[forward_tracking] mu={self.mu} 不可能是「日均」对数收益（0.01 已是每天 10%）。"
                "这里要写日均值：年化收益 R 对应 ln(1+R)/244"
            )
        if self.sigma >= 0.1:
            raise ValueError(
                f"[forward_tracking] sigma={self.sigma} 不可能是「日」波动（0.1 已是日波动 10%，"
                "年化约 156%）。这里要写日均值：年化波动 V 对应 V/sqrt(244)"
            )

    def signature(self) -> dict:
        """判据本身的指纹。变了就意味着起算日要作废重来。"""
        return {"mu": self.mu, "sigma": self.sigma, "z": self.z, "k": self.k,
                "n_min": self.n_min, "H": self.H,
                "replay_divergence_log": self.replay_divergence_log}  # fmt: skip


@dataclass(frozen=True)
class Protocol:
    periods: dict[str, tuple[pd.Timestamp, pd.Timestamp]]
    grid: dict[str, list]
    min_sharpe_ratio_vs_design: float
    initial_cash: float
    revisions: tuple = ()
    inference: InferenceSettings | None = None
    forward: ForwardTracking | None = None
    frequency: str = "weekly"

    @property
    def holdout_start(self) -> pd.Timestamp:
        return self.periods["holdout"][0]

    def period(self, name: str) -> tuple[pd.Timestamp, pd.Timestamp]:
        if name not in self.periods:
            raise KeyError(f"没有名为 {name} 的时段，可选：{list(self.periods)}")
        return self.periods[name]

    def check_sealed(self, end: pd.Timestamp, unseal: bool, note: str = "") -> None:
        """封存期的门：不看要拦住，看了要留原因，配置被篡改时要检测。

        理由必填这件事放在这里而不是各条命令里各写一遍，是因为 `--unseal` 的含义只有一句：
        「我要读封存期里的数据」。只有结束日期真落进封存期时才算数——设计期、验证期的回测
        带着 `--unseal` 但没碰到封存数据，不该被这条规则拦住。

        防篡改：封存期起点被记录在状态文件里，配置被修改时会检测到。
        """
        # 防篡改校验：比对配置里的 holdout_start 与状态文件里记录的
        from quant.research import forward

        state = forward.read_state()
        if state and "holdout_start" in state:
            registered_holdout = state["holdout_start"]
            current_holdout = f"{self.holdout_start:%Y-%m-%d}"
            if registered_holdout != current_holdout:
                raise HoldoutSealed(
                    f"封存期起点被改动：配置里是 {current_holdout}，"
                    f"但状态文件记录的是 {registered_holdout}。"
                    "封存期起点不能中途修改，这会破坏研究的可重复性。"
                    "如需调整，请删除 research/forward_tracking.json 后重新初始化。"
                )

        if end < self.holdout_start:
            return
        if not unseal:
            raise HoldoutSealed(
                f"结束日期 {end:%Y-%m-%d} 落在封存期（{self.holdout_start:%Y-%m-%d} 起）。"
                "封存期只在策略定稿后看一次；确实要看，请显式解除封存。"
            )
        if not (note or "").strip():
            raise ValueError(
                f"结束日期 {end:%Y-%m-%d} 落在封存期（{self.holdout_start:%Y-%m-%d} 起）："
                "用了 --unseal 就要用 --note 写明为什么解除封存，理由和结果一起进试验日志，"
                "不然事后分不清这一眼是为什么看的"
            )


def load_protocol(path: Path | None = None) -> Protocol:
    with open(path or paths.config_dir() / "research.toml", "rb") as handle:
        raw = tomllib.load(handle)
    periods = {
        name: (pd.Timestamp(span[0]), pd.Timestamp(span[1]))
        for name, span in raw["periods"].items()
    }
    ordered = sorted(periods.values())
    for (_, earlier_end), (later_start, _) in zip(ordered, ordered[1:], strict=False):
        if later_start <= earlier_end:
            raise ValueError("研究规程里的时段互相重叠")
    # 解析 [strategy] 段的 frequency，默认 "weekly" 保持向后兼容
    strategy_section = raw.get("strategy", {})
    frequency = str(strategy_section.get("frequency", "weekly"))
    return Protocol(
        periods=periods,
        grid=raw["grid"],
        min_sharpe_ratio_vs_design=float(raw["acceptance"]["min_sharpe_ratio_vs_design"]),
        initial_cash=float(raw["defaults"]["initial_cash"]),
        revisions=tuple(raw.get("revision", [])),
        inference=_load_inference(raw),
        forward=_load_forward(raw),
        frequency=frequency,
    )


INFERENCE_FIELDS = ("benchmark", "pbo_S", "walk_W", "walk_H", "bootstrap_B", "seed")
FORWARD_FIELDS = ("registered_at", "account", "mu", "sigma", "z", "k", "n_min", "H",
                  "replay_divergence_log", "action")  # fmt: skip


def _load_inference(raw: dict) -> InferenceSettings | None:
    section = raw.get("inference")
    if section is None:
        return None
    missing = [name for name in INFERENCE_FIELDS if name not in section]
    if missing:
        raise ValueError(f"config/research.toml 的 [inference] 缺字段：{'、'.join(missing)}")
    settings = InferenceSettings(
        benchmark=str(section["benchmark"]),
        pbo_S=tuple(int(s) for s in section["pbo_S"]),
        walk_W=int(section["walk_W"]),
        walk_H=int(section["walk_H"]),
        bootstrap_B=int(section["bootstrap_B"]),
        seed=int(section["seed"]),
    )
    if not settings.pbo_S or any(s % 2 or s < 4 for s in settings.pbo_S):
        raise ValueError("[inference] pbo_S 只能是不少于 4 的偶数（CSCV 要对半切）")
    too_big = [s for s in settings.pbo_S if inf.pbo_combo_count(s) > inf.MAX_PBO_COMBOS]
    if too_big:
        raise ValueError(
            f"[inference] pbo_S 里的 {too_big} 太贵：C(S, S/2) 种切法超过上限 "
            f"{inf.MAX_PBO_COMBOS:,}，上限内最大偶数是 {inf.max_pbo_S()}。"
            "切法数量按 2^S 涨，配错一个数字能把机器内存吃光，这里不等跑起来才发现"
        )
    if settings.walk_W < 1 or settings.walk_H < 1:
        raise ValueError("[inference] walk_W、walk_H 至少是 1 个交易日")
    if settings.bootstrap_B < 200:
        raise ValueError(f"[inference] bootstrap_B={settings.bootstrap_B} 太小，分位数本身全是噪声")
    return settings


def _load_forward(raw: dict) -> ForwardTracking | None:
    section = raw.get("forward_tracking")
    if section is None:
        return None
    missing = [name for name in FORWARD_FIELDS if name not in section]
    if missing:
        raise ValueError(
            f"config/research.toml 的 [forward_tracking] 缺字段：{'、'.join(missing)}。"
            "登记写了一半比没写更危险：日报会给出看起来像结论的数字，判据却是不完整的"
        )
    forward = ForwardTracking(
        registered_at=str(section["registered_at"]),
        account=str(section["account"]),
        mu=float(section["mu"]),
        sigma=float(section["sigma"]),
        z=float(section["z"]),
        k=int(section["k"]),
        n_min=int(section["n_min"]),
        H=int(section["H"]),
        replay_divergence_log=float(section["replay_divergence_log"]),
        action=str(section["action"]),
        revisions=tuple(raw.get("forward_tracking", {}).get("revision", ())),
    )
    forward.check()
    return forward


# ---------------------------------------------------------------- 试验日志


def trials_path() -> Path:
    return paths.project_root() / "research" / "trials.jsonl"


@lru_cache(maxsize=1)
def code_version() -> str:
    """当前代码的版本号（Git 提交）。一次运行里只查一次：每次都要启动两个 git 进程。"""
    try:
        # 代码所在的目录，不随 QUANT_HOME 变（那只是数据和配置的位置）
        root = Path(__file__).resolve().parents[3]
        rev = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "src", "config"],
            cwd=root, capture_output=True, text=True,
        ).stdout.strip()  # fmt: skip
        return f"{rev}{'+改动未提交' if dirty else ''}" if rev else "未知"
    except OSError:
        return "未知"


def log_trial(entry: dict) -> None:
    target = trials_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "code": code_version(), **entry}
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_trials() -> list[dict]:
    target = trials_path()
    if not target.exists():
        return []
    return [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines() if line]


KEY_METRICS = ("annual_return", "annual_volatility", "sharpe", "max_drawdown", "calmar",
               "annual_turnover", "fees_per_year_pct", "trades")  # fmt: skip


# ---------------------------------------------------------------- 回测与基准


def run_trial(
    market: MarketData,
    universe: Universe,
    costs: CostModel,
    protocol: Protocol,
    params: dict,
    start: pd.Timestamp,
    end: pd.Timestamp,
    *,
    label: str,
    cash: float | None = None,
    unseal: bool = False,
    config: SimConfig | None = None,
    overlay: Overlay | None = None,
    note: str = "",
) -> tuple[BacktestResult, dict]:
    protocol.check_sealed(end, unseal, note)
    strategy = strategies.build(universe.symbols, params)
    cash = protocol.initial_cash if cash is None else cash
    result = run_backtest(market, universe, costs, strategy, start, end, cash, config, overlay)
    summary = result.summary()
    log_trial(
        {
            "label": label,
            "start": f"{start:%Y-%m-%d}",
            "end": f"{end:%Y-%m-%d}",
            "holdout": bool(end >= protocol.holdout_start),
            "params": params,
            "cash": cash,
            "costs": {
                "fund_commission_rate": costs.fees["fund"].commission_rate,
                "fund_commission_min": costs.fees["fund"].commission_min,
                "slippage_rate": costs.slippage_rate,
            },
            "note": note,
            "risk": overlay.to_dict() if overlay is not None and overlay.active else None,
            "metrics": {k: summary.get(k) for k in KEY_METRICS},
        }
    )
    return result, summary


def equal_weight_index(
    market: MarketData, symbols: list[str], start: pd.Timestamp, end: pd.Timestamp
) -> pd.Series:
    """等权持有全部已上市标的、每日再平衡、没有任何费用的净值。

    这是「不做任何选择」的参照：轮动策略如果连它都跑不赢，选择就没有带来价值。
    它不可实际复制（每日再平衡且无费用），只作比较。
    """
    prices = market.view(end).adjusted_close(symbols)
    returns = prices.pct_change(fill_method=None)
    window = returns[(returns.index >= start) & (returns.index <= end)]
    # 检查是否有全天所有标的都没数据的日子
    all_missing = window.isna().all(axis=1)
    if all_missing.any():
        missing_days = all_missing[all_missing].index
        raise ValueError(
            f"有 {len(missing_days)} 天没有任何标的的行情，基准算不了："
            f"{missing_days[:5].strftime('%Y-%m-%d').tolist()}"
            f"{'...' if len(missing_days) > 5 else ''}。"
            "缺数据不能粉饰成 0% 收益，请检查数据源或调整时段。"
        )
    daily = window.mean(axis=1, skipna=True)
    nav = (1 + daily).cumprod()
    return pd.concat([pd.Series([1.0], index=[start - pd.Timedelta(days=1)]), nav])


def benchmarks(
    market: MarketData, universe: Universe, start: pd.Timestamp, end: pd.Timestamp
) -> dict[str, pd.Series]:
    return {
        "等权持有全部标的（无摩擦）": equal_weight_index(market, universe.symbols, start, end),
        "买入并持有沪深300ETF（含分红）": total_return_index(market, "510300.SH", start, end),
    }


def grid(protocol: Protocol) -> list[dict]:
    """生成参数网格，注入协议配置的调仓频率。"""
    return [
        {"lookback": lookback, "top_k": top_k, "frequency": protocol.frequency}
        for top_k in protocol.grid["top_k"]
        for lookback in protocol.grid["lookback"]
    ]


def smoothed_choice(table: pd.DataFrame, metric: str = "sharpe") -> dict:
    """按事先写定的规则选参：每个 top_k 内，把每个 lookback 与左右相邻两个的指标取平均，取平均值最高的。

    网格两端的 lookback 只有一侧有相邻值，不参与选择，只用来给相邻的参数做参照。
    （最初的写法允许两端用两个值取平均，结果紧挨着孤峰的端点反而占便宜，见 research.toml 的修订记录。）
    """
    best, best_score = None, -float("inf")
    for top_k, group in table.groupby("top_k"):
        group = group.sort_values("lookback").reset_index(drop=True)
        smooth = group[metric].rolling(3, center=True, min_periods=3).mean()
        for i, score in enumerate(smooth):
            if score == score and score > best_score:
                best_score = float(score)
                best = {"lookback": int(group.loc[i, "lookback"]), "top_k": int(top_k)}
    return {"params": best, "smoothed": best_score}


def acceptance(
    protocol: Protocol,
    design: dict,
    validation: dict,
    refs: dict[str, pd.Series],
    label: str = "验证期",
) -> list[dict]:
    """逐条检查通过标准，返回每条的结论和用到的数字。validation 是被检验的那一段（验证期或封存期）的指标。"""
    names = list(refs)
    equal, hold = metrics.summarize(refs[names[0]]), metrics.summarize(refs[names[1]])
    floor = protocol.min_sharpe_ratio_vs_design * design["sharpe"]
    return [
        {
            "rule": "年化收益高于等权持有全部标的",
            "passed": validation["annual_return"] > equal["annual_return"],
            "detail": f"策略 {validation['annual_return']:.2%}，等权 {equal['annual_return']:.2%}",
        },
        {
            "rule": "最大回撤小于买入并持有沪深300ETF",
            "passed": validation["max_drawdown"] > hold["max_drawdown"],
            "detail": f"策略 {validation['max_drawdown']:.2%}，沪深300ETF {hold['max_drawdown']:.2%}",
        },
        {
            "rule": f"{label}夏普不低于设计期的 {protocol.min_sharpe_ratio_vs_design:.0%}",
            "passed": validation["sharpe"] >= floor,
            "detail": f"{label} {validation['sharpe']:.2f}，设计期 {design['sharpe']:.2f}，门槛 {floor:.2f}",
        },
    ]


def fragility(table: pd.DataFrame, chosen: dict, metric: str = "sharpe") -> list[str]:
    """选定的参数是否可疑：落在网格边缘，或者比相邻参数好得太多。返回提醒，没有问题时为空。"""
    group = table[table["top_k"] == chosen["top_k"]].sort_values("lookback").reset_index(drop=True)
    position = int(group.index[group["lookback"] == chosen["lookback"]][0])
    own = float(group.loc[position, metric])
    warnings = []
    if position in (0, len(group) - 1):
        side = "最小" if position == 0 else "最大"
        warnings.append(
            f"选定的回看天数 {chosen['lookback']} 是网格里{side}的一个，只有一侧有相邻参数可比，"
            "无法判断它是不是处在一片稳定的区域里。"
        )
    neighbours = [
        float(group.loc[i, metric]) for i in (position - 1, position + 1) if 0 <= i < len(group)
    ]
    worst = min(neighbours)
    if own > 0 and worst < 0.6 * own:
        warnings.append(
            f"选定参数的夏普比率是 {own:.2f}，相邻参数最低只有 {worst:.2f}，不到它的六成。"
            "结果对这个参数很敏感，设计期的数字很可能含有运气成分。"
        )
    return warnings
