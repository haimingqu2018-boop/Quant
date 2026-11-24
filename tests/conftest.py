"""测试用的小型行情与标的池。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from quant.config import CostModel, FeeSchedule, Instrument, Universe
from quant.data import actions as actions_module
from quant.market import MarketData

DAYS = pd.bdate_range("2026-01-05", periods=10)  # 两个完整的周一到周五


def make_universe(*symbols: str, t0: tuple[str, ...] = (), pct: float = 0.10) -> Universe:
    instruments = {
        s: Instrument(s, "fund", "测试", s in t0, ((date(1990, 1, 1), pct),)) for s in symbols
    }
    return Universe(instruments, "BENCH", "index")


def make_costs(**changes) -> CostModel:
    base = CostModel(
        fees={
            "fund": FeeSchedule(0.00025, 5.0, 0.0, 0.0),
            "stock": FeeSchedule(0.00025, 5.0, 0.0005, 0.00001),
            "cbond": FeeSchedule(0.00005, 1.0, 0.0, 0.0),
        },
        slippage_rate=0.0,
        max_participation=1.0,
    )
    return base.with_changes(**changes) if changes else base


def make_bars(rows: dict[pd.Timestamp, tuple], volume: float = 1e9) -> pd.DataFrame:
    """rows：日期 → (开, 收) 或 (开, 高, 低, 收) 或 (开, 高, 低, 收, 量)。"""
    out = {}
    for day, values in rows.items():
        if len(values) == 2:
            o, c = values
            values = (o, max(o, c), min(o, c), c, volume)
        elif len(values) == 4:
            values = (*values, volume)
        out[pd.Timestamp(day)] = values
    return pd.DataFrame.from_dict(
        out, orient="index", columns=["open", "high", "low", "close", "volume"]
    )


def flat_bars(price: float, days=DAYS, volume: float = 1e9) -> pd.DataFrame:
    return make_bars({d: (price, price) for d in days}, volume)


def make_actions(symbol: str, rows: list[tuple]) -> pd.DataFrame:
    """rows: [(除权日, 每份现金, 拆分比例)]"""
    return pd.DataFrame(
        [
            {"symbol": symbol, "ex_date": pd.Timestamp(d), "cash_per_share": c, "split_ratio": r,
             "sources": "test", "status": "ok", "note": ""}
            for d, c, r in rows
        ],
        columns=actions_module.COLUMNS,
    )  # fmt: skip


def make_market(bars: dict[str, pd.DataFrame], actions: dict[str, pd.DataFrame] | None = None,
                days=DAYS) -> MarketData:  # fmt: skip
    return MarketData(bars, actions or {}, pd.DatetimeIndex(days))


class Scripted:
    """按日期给出事先写好的目标权重。"""

    name = "scripted"

    def __init__(self, plan: dict) -> None:
        self.plan = {pd.Timestamp(k): v for k, v in plan.items()}
        self.seen: list[tuple[pd.Timestamp, list[str]]] = []

    def is_signal_day(self, day: pd.Timestamp) -> bool:
        return day in self.plan

    def target_weights(self, view, held):
        self.seen.append((view.asof, list(held)))
        return dict(self.plan[view.asof])


_REAL_HOME = Path(__file__).resolve().parents[1]  # 仓库根：不读 QUANT_HOME，哨兵要看的正是"真家"


def _真家里的痕迹() -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    """真实目录里最容易被测试写坏的三处，只取"名字集合"，不比字节。

    - `data\\accounts\\` 顶层的账户名：这里是手册点名的"唯一不能重建、备份优先级最高"的记录；
    - `runs\\live\\` 的子目录：假柜台的推送留痕，测试忘了注入临时目录就会落在这儿；
    - `alerts\\alerts.jsonl` 是否存在：告警库。
    """

    def names(rel: str) -> tuple[str, ...]:
        target = _REAL_HOME / rel
        return () if not target.is_dir() else tuple(sorted(p.name for p in target.iterdir()))

    return (
        names("data/accounts"),
        names("runs/live"),
        (_REAL_HOME / "alerts" / "alerts.jsonl").exists(),
    )


@pytest.fixture(autouse=True)
def _不许碰真家目录():
    """每条用例前后各看一眼真实目录：跑完多了东西就当场失败并点名这条用例。

    这一条是 8 轮 T3（假 QMT 账号把 `runs\\live\\1000000365` 写进仓库）和第 9 轮清点发现的
    `data\\accounts\\rr`（一次不带 `QUANT_HOME` 的手工复现，把测试账户写进了不可重建的账面目录）
    换来的：只要有一条用例忘了 `quant_home`，光靠人记得设环境变量迟早会漏。
    哨兵只看**新增的名字**，不看内容变化，所以读真实 `config\\` 的用例、以及计划任务自己在
    `data\\accounts\\paper1` 里改文件都不会误报。
    """
    before = _真家里的痕迹()
    yield
    after = _真家里的痕迹()
    新账户 = sorted(set(after[0]) - set(before[0]))
    新留痕 = sorted(set(after[1]) - set(before[1]))
    新建告警库 = after[2] and not before[2]
    if 新账户 or 新留痕 or 新建告警库:
        pytest.fail(
            f"这条用例往真实项目目录 {_REAL_HOME} 写了东西："
            f"新账户 {新账户}、runs\\live 新目录 {新留痕}、"
            f"新建的告警库 {新建告警库}。"
            "请带上 quant_home（或 write_calendar）夹具把 QUANT_HOME 指到临时目录再跑；"
            "data\\accounts 是不可重建的账面，测试一律不许碰。",
            pytrace=False,
        )


@pytest.fixture
def quant_home(tmp_path, monkeypatch):
    """把项目目录指到临时目录，并写入一份覆盖 2025 至 2027 年工作日的交易日历。"""
    from quant.data import calendar

    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    days = pd.bdate_range("2025-01-01", "2027-12-31")
    target = calendar.calendar_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": days}).to_parquet(target, index=False)
    calendar._load.cache_clear()
    yield tmp_path
    calendar._load.cache_clear()


@pytest.fixture
def write_calendar(tmp_path, monkeypatch):
    """返回一个函数：把给定的交易日写成交易日历（可以反复调用，模拟日历被更新）。"""
    from quant.data import calendar

    monkeypatch.setenv("QUANT_HOME", str(tmp_path))

    def write(days) -> pd.DatetimeIndex:
        days = pd.DatetimeIndex(days).sort_values()
        target = calendar.calendar_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"date": days}).to_parquet(target, index=False)
        calendar._load.cache_clear()
        return days

    yield write
    calendar._load.cache_clear()


@pytest.fixture
def project(quant_home):
    """走命令行的测试用的小工程：项目的正式配置（标的池换成 3 只）、一个模拟盘账户 acct、写进原始层的合成行情。

    返回（行情，交易日）。行情与每日流程从清洗层读到的是同一份。
    """
    import shutil
    from pathlib import Path

    import r1util

    shutil.copytree(Path(__file__).parents[1] / "config", quant_home / "config")
    (quant_home / "config" / "universe_etf.toml").write_text(
        '[benchmark]\nsymbol = "000300.SH"\nkind = "index"\n'
        + "".join(
            f'[[etf]]\nsymbol = "{s}"\nasset_class = "x"\n'
            f"t0 = {'true' if s == '518880.SH' else 'false'}\n"
            f'limit = [{{ from = "1990-01-01", pct = 0.10 }}]\n'
            for s in r1util.SYMBOLS
        ),
        encoding="utf-8",
    )
    market, days = r1util.account()
    r1util.write_raw(market)
    r1util.write_symbol("000300.SH", market.bars[r1util.SYMBOLS[0]])
    return market, days
