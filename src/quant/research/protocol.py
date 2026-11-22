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
from quant.risk.overlay import Overlay
from quant.strategy import etf_rotation as strategies


class HoldoutSealed(PermissionError):
    pass


@dataclass(frozen=True)
class Protocol:
    periods: dict[str, tuple[pd.Timestamp, pd.Timestamp]]
    grid: dict[str, list]
    min_sharpe_ratio_vs_design: float
    initial_cash: float
    revisions: tuple = ()

    @property
    def holdout_start(self) -> pd.Timestamp:
        return self.periods["holdout"][0]

    def period(self, name: str) -> tuple[pd.Timestamp, pd.Timestamp]:
        if name not in self.periods:
            raise KeyError(f"没有名为 {name} 的时段，可选：{list(self.periods)}")
        return self.periods[name]

    def check_sealed(self, end: pd.Timestamp, unseal: bool) -> None:
        if end >= self.holdout_start and not unseal:
            raise HoldoutSealed(
                f"结束日期 {end:%Y-%m-%d} 落在封存期（{self.holdout_start:%Y-%m-%d} 起）。"
                "封存期只在策略定稿后看一次；确实要看，请显式解除封存。"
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
    return Protocol(
        periods=periods,
        grid=raw["grid"],
        min_sharpe_ratio_vs_design=float(raw["acceptance"]["min_sharpe_ratio_vs_design"]),
        initial_cash=float(raw["defaults"]["initial_cash"]),
        revisions=tuple(raw.get("revision", [])),
    )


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
    protocol.check_sealed(end, unseal)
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
    daily = window.mean(axis=1, skipna=True).fillna(0.0)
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
    return [
        {"lookback": lookback, "top_k": top_k}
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
