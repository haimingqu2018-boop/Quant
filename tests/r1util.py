"""R1 复现用例共用的合成行情与账户（与 tests/test_control.py 里的同一套）。"""

from __future__ import annotations

import numpy as np
import pandas as pd
from conftest import make_costs, make_market, make_universe
from typer.testing import CliRunner

from quant.ops.cli import app
from quant.paper import ledger

PARAMS = {"lookback": 20, "top_k": 1, "frequency": "weekly"}
SYMBOLS = ("510300.SH", "159915.SZ", "518880.SH")
runner = CliRunner()


def market(n=120, seed=11):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2026-01-05", periods=n)
    bars = {}
    for symbol in SYMBOLS:
        close = np.round(2.0 * np.exp(np.cumsum(rng.normal(0.0006, 0.012, n))), 3)
        open_ = np.round(np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.003, n)), 3)
        bars[symbol] = pd.DataFrame(
            {"open": open_, "high": np.maximum(open_, close), "low": np.minimum(open_, close),
             "close": close, "volume": 1e9}, index=days,
        )  # fmt: skip
    return make_market(bars, {}, days), days


def account(name="acct", mode=ledger.PAPER, start=30, params=PARAMS):
    built, days = market()
    ledger.create_account(
        ledger.AccountConfig(name, mode, 20000.0, f"{days[start]:%Y-%m-%d}", dict(params)),
        make_universe(*SYMBOLS, t0=("518880.SH",)),
        make_costs(slippage_rate=0.0005),
    )
    return built, days


def write_symbol(symbol, frame):
    from quant.data import store
    from quant.data.schema import finalize_daily

    table = frame.reset_index().rename(columns={"index": "date"})
    for source in ("tdx", "baostock", "sina"):
        store.write_daily(finalize_daily(table, symbol, source), source, symbol)


def write_raw(built):
    """把合成行情写进原始层，并顺跑一遍 curate——R5 数据层把 raw→curated 拆开后，
    `MarketData.load` 只读 curated/，光有 raw/ 会读到空表。"""
    from quant.config import load_universe
    from quant.data import calendar, curate

    for symbol, frame in built.bars.items():
        write_symbol(symbol, frame)
    try:
        universe = load_universe()
        kinds = {s: universe.kind_of(s) for s in universe.symbols}
    except Exception:  # noqa: BLE001 - 有些测试没配 universe，退化成 fund
        kinds = {}
    days = calendar.load()
    for symbol in built.bars:
        curate.curate_symbol(symbol, days, kinds.get(symbol, "fund"))


def run(day, extra=()):
    # 终端宽度设宽一些：默认 80 列时长句子会被折行，断言里的整句就对不上了
    return runner.invoke(
        app,
        ["run-daily", "--no-fetch", "--date", f"{day:%Y-%m-%d}", *extra],
        env={"COLUMNS": "400"},
    )


def key(day) -> str:
    return f"{day:%Y-%m-%d}"


def where(exc) -> str:
    """异常是从 quant 的哪一行抛出来的（取调用栈里最靠里的一层 src/quant 代码）。"""
    import traceback

    if exc is None or isinstance(exc, SystemExit):
        return "（没有未捕获的异常）"
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if "quant" in f.filename]
    inner = [f for f in frames if "site-packages" not in f.filename] or frames
    chain = " → ".join(f"{f.name}:{f.lineno}" for f in inner[-4:])
    return f"{type(exc).__name__}: {exc}（{chain}）"
