"""整条流程离线走一遍，调用的是真实的命令行命令。

原始层（三个来源的合成行情和配套数据）→ 清洗 → 除权除息 → 校验 → 模拟盘、实盘账户逐日推进
→ 调仓清单 → 导入成交 → 对账 → 资金进出 → 日报 → 来源改写历史后的停机与重新定基。

费率和风控用的是项目里正式的配置，标的池是 4 只 ETF，行情是合成的。
"""

import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from typer.testing import CliRunner

from quant.backtest.runner import run_backtest
from quant.backtest.simulator import SimConfig
from quant.config import load_universe
from quant.data import store
from quant.data.schema import finalize_daily
from quant.data.sources import tdx_xdxr
from quant.market import MarketData
from quant.ops.cli import app
from quant.paper import ledger

SOURCES = ("tdx", "baostock", "sina")
DAYS = pd.bdate_range("2026-01-05", periods=90)
DIVIDEND = ("510300.SH", DAYS[52], 0.05)
runner = CliRunner()


def _bars(symbol: str, seed: int, index: bool) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    n = len(DAYS)
    base, digits = (4000.0, 2) if index else (1.5 + seed % 4, 3)
    drift = 0.0002 + 0.0004 * (seed % 5)
    close = np.round(base * np.exp(np.cumsum(rng.normal(drift, 0.011, n))), digits)
    open_ = np.round(np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.003, n)), digits)
    return pd.DataFrame(
        {"date": DAYS, "open": open_, "high": np.maximum(open_, close),
         "low": np.minimum(open_, close), "close": close, "volume": 1e8}
    )  # fmt: skip


def _write_raw(symbol: str, frame: pd.DataFrame, sources=SOURCES) -> None:
    for source in sources:
        store.write_daily(finalize_daily(frame, symbol, source), source, symbol)


def _write_references(symbol: str, frame: pd.DataFrame) -> None:
    preclose = frame[["date", "close"]].copy()
    preclose["preclose"] = preclose["close"].shift(1).fillna(preclose["close"])
    events, dividends = [], []
    if symbol == DIVIDEND[0]:
        _, day, cash = DIVIDEND
        preclose.loc[preclose["date"] == day, "preclose"] -= cash
        events.append({"ex_date": day, "category": "dividend", "cash_per_share": cash,
                       "bonus_ratio": 0.0, "rights_ratio": 0.0, "split_ratio": 1.0})  # fmt: skip
        dividends.append({"ex_date": day, "cash_per_share": cash})
    store.write_reference("preclose", symbol, preclose)
    store.write_reference("xdxr", symbol, pd.DataFrame(events, columns=tdx_xdxr.COLUMNS))
    store.write_reference(
        "dividend_sina", symbol, pd.DataFrame(dividends, columns=["ex_date", "cash_per_share"])
    )


UNIVERSE = """
[benchmark]
symbol = "000300.SH"
kind = "index"

[[etf]]
symbol = "510300.SH"
asset_class = "A股大盘"
t0 = false
limit = [{ from = "1990-01-01", pct = 0.10 }]

[[etf]]
symbol = "159915.SZ"
asset_class = "创业板"
t0 = false
limit = [{ from = "1990-01-01", pct = 0.10 }, { from = "2020-08-24", pct = 0.20 }]

[[etf]]
symbol = "513100.SH"
asset_class = "美股"
t0 = true
t0_from = "2015-01-19"
limit = [{ from = "1990-01-01", pct = 0.10 }]

[[etf]]
symbol = "518880.SH"
asset_class = "黄金"
t0 = true
limit = [{ from = "1990-01-01", pct = 0.10 }]
"""


@pytest.fixture
def project(quant_home):
    # 费率、风控用项目里正式的配置；标的池换成 4 只，只是为了让测试跑得快一些
    shutil.copytree(Path(__file__).parents[1] / "config", quant_home / "config")
    (quant_home / "config" / "universe_etf.toml").write_text(UNIVERSE, encoding="utf-8")
    universe = load_universe()
    bars = {}
    for seed, symbol in enumerate([*universe.symbols, universe.benchmark]):
        index = symbol == universe.benchmark
        bars[symbol] = _bars(symbol, seed, index)
        _write_raw(symbol, bars[symbol])
        if not index:
            _write_references(symbol, bars[symbol])
    return universe, bars


def _cli(*args: str, ok: bool | None = True) -> str:
    result = runner.invoke(app, list(args))
    if result.exception is not None and not isinstance(result.exception, SystemExit):
        raise result.exception
    if ok is not None:
        assert (result.exit_code == 0) == ok, result.output
    return result.output


def _day(day: pd.Timestamp) -> str:
    return f"{day:%Y-%m-%d}"


def _broker_export(folder: Path, day: pd.Timestamp, universe, bars, cash: float) -> Path | None:
    """照着调仓清单「下单」：开盘价在限价以内的按开盘价成交，写成券商客户端导出的样子。"""
    plan = pd.read_csv(
        ledger.account_dir("live1") / "tickets" / f"{_day(day)}.csv", dtype=str,
        encoding="utf-8-sig",
    )  # fmt: skip
    lines = ["成交日期,证券代码,操作,成交数量,成交均价,成交金额,手续费"]
    for row in sorted(plan.to_dict("records"), key=lambda r: r["方向"] != "卖出"):
        symbol = next(s for s in universe.symbols if s.startswith(row["证券代码"]))
        frame = bars[symbol]
        price = float(frame.loc[frame["date"] == day, "open"].iloc[0])
        quantity, limit = int(row["数量"]), float(row["建议限价"])
        if row["方向"] == "卖出":
            if price < limit:
                continue
            cash += quantity * price - 5
        else:
            quantity = min(quantity, int((cash - 5) / price // 100) * 100)
            if price > limit or quantity <= 0:
                continue
            cash -= quantity * price + 5
        lines.append(
            f"{day:%Y%m%d},{row['证券代码']},证券{row['方向']},{quantity},{price:.3f},"
            f"{quantity * price:.2f},5.00"
        )
    if len(lines) == 1:
        return None
    target = folder / f"成交_{day:%Y%m%d}.csv"
    target.write_text("\n".join(lines) + "\n", encoding="gbk")
    return target


def _run_days(days, universe, bars, tmp_path) -> dict:
    """逐日执行 run-daily。实盘账户等成交时，照清单导入成交（或确认没有成交）后再执行一次。"""
    seen = {"imports": 0, "none": 0}
    for day in days:
        _cli("run-daily", "--no-fetch", "--date", _day(day), ok=None)
        live = ledger.load_account("live1")
        if live.last_day != _day(day):
            assert live.pending, "实盘账户停住只应该是因为在等成交"
            export = _broker_export(tmp_path, day, universe, bars, live.cash)
            if export is None:
                _cli("fills-none", "live1", "--date", _day(day))
                seen["none"] += 1
            else:
                out = _cli("fills-import", "live1", "--file", str(export), "--date", _day(day))
                assert "已保存" in out
                seen["imports"] += 1
            _cli("run-daily", "--no-fetch", "--date", _day(day))
        assert ledger.load_account("live1").last_day == _day(day)
        assert ledger.load_account("paper1").last_day == _day(day)
    return seen


def _create_accounts() -> None:
    start = _day(DAYS[30])
    _cli("account-create", "paper1", "--start", start, "--lookback", "20", "--top-k", "2")
    _cli("account-create", "live1", "--mode", "live", "--start", start, "--lookback", "20",
         "--top-k", "1")  # fmt: skip


def test_whole_flow_offline(project, tmp_path):
    universe, bars = project
    out = _cli("update-data", "--no-fetch", "--date", _day(DAYS[75]))
    assert "数据校验通过" in out
    # 清洗层：每只证券 90 行全部由 3 个来源确认；分红由三个来源互相确认
    curated = pd.read_parquet(ledger.paths.curated_dir() / "daily" / "510300.SH.parquet")
    assert len(curated) == 90 and (curated["status"] == "ok").all()
    assert (curated["n_agree"] == 3).all()
    events = pd.read_parquet(ledger.paths.curated_dir() / "actions" / "510300.SH.parquet")
    assert events[["status", "sources"]].to_dict("records") == [
        {"status": "ok", "sources": "tdx_xdxr,baostock_preclose,sina_dividend"}
    ]

    _create_accounts()
    seen = _run_days(DAYS[30:62], universe, bars, tmp_path)
    assert seen["imports"] >= 2, seen  # 确实走过了「清单 → 导入成交 → 记账」

    # 模拟盘逐日推进的结果与一次性回测完全相同
    config = ledger.load_config("paper1")
    market = MarketData.load(config.build_universe(), until=DAYS[61])
    backtest = run_backtest(
        market, config.build_universe(), config.build_costs(), config.build_strategy(),
        DAYS[30], DAYS[61], 20000.0, SimConfig(**config.sim),
    )  # fmt: skip
    journal = ledger.read_journal("paper1")
    assert [e["record"] for e in journal] == [r.to_dict() for r in backtest.records]
    assert sum(len(e["record"]["fills"]) for e in journal) >= 4

    # 实盘：记进账的都是导入的成交；核对、对账、统计
    live_journal = ledger.read_journal("live1")
    sources = {f["source"] for e in live_journal for f in e["record"]["fills"]}
    assert sources == {"broker"}
    _cli("account-verify", "paper1")
    _cli("account-verify", "live1")
    book = ledger.load_account("live1")
    held = [f"{s[:6]}={p.shares}" for s, p in book.positions.items()]
    positions = [x for item in held for x in ("-p", item)]
    assert "一致" in _cli("reconcile", "live1", "--cash", f"{book.cash}", *positions)
    _cli("reconcile", "live1", "--cash", f"{book.cash + 50}", *positions, ok=False)
    assert "成交率" in _cli("execution-stats", "live1")
    assert "paper1" in _cli("account-status")

    # 资金转入：登记在下一个交易日，当天开盘前生效，按前一日净值折成份额
    before = live_journal[-1]["record"]
    _cli("cash-flow", "live1", "--deposit", "5000", "--note", "追加", "--date", _day(DAYS[62]))
    _run_days(DAYS[62:64], universe, bars, tmp_path)
    after = ledger.read_journal("live1")[-2]
    assert after["state"]["contributed"] == 25000.0
    assert after["record"]["units"] == pytest.approx(before["units"] + 5000 / before["nav"])
    _cli("account-verify", "live1")

    # 日报
    report = (ledger.paths.project_root() / "reports" / "live1" / "latest.html").read_text(
        encoding="utf-8"
    )
    assert "实盘" in report and "回放核对" in report and "与日志完全一致" in report


def test_revised_history_stops_the_account_until_rebased(project, tmp_path):
    universe, bars = project
    _create_accounts()
    _run_days(DAYS[30:44], universe, bars, tmp_path)
    journal = ledger.read_journal("paper1")
    held_day = next(e for e in journal if e["record"]["positions"])
    symbol = next(iter(held_day["record"]["positions"]))

    # 只有一个来源改了数：另外两个仍然一致，清洗结果不变，账户照常推进
    one = bars[symbol].copy()
    row = one["date"] == pd.Timestamp(held_day["date"])
    one.loc[row, ["high", "close"]] = (one.loc[row, "close"] * 1.01).round(3).iloc[0]
    _write_raw(symbol, one, sources=("sina",))
    _run_days(DAYS[44:45], universe, bars, tmp_path)

    # 三个来源都改成了新的数：历史对不上，账户停下，不再推进
    _write_raw(symbol, one)
    out = _cli("run-daily", "--no-fetch", "--date", _day(DAYS[45]), ok=False)
    assert "回放核对不一致" in out
    assert ledger.load_account("paper1").last_day == _day(DAYS[44])
    _cli("account-verify", "paper1", ok=False)

    # 查明原因后重新定基：之前的记录原样保留，之后照常推进、照常核对
    lines_before = ledger.journal_path("paper1").read_text(encoding="utf-8").splitlines()
    _cli("account-rebase", "paper1", "--reason", "三个来源同时修订了一天的收盘价")
    lines_after = ledger.journal_path("paper1").read_text(encoding="utf-8").splitlines()
    assert lines_after[:-1] == lines_before and '"rebase"' in lines_after[-1]
    _cli("run-daily", "--no-fetch", "--date", _day(DAYS[45]), "--account", "paper1")
    assert ledger.load_account("paper1").last_day == _day(DAYS[45])
    _cli("account-verify", "paper1")


def test_data_problem_stops_only_the_accounts_that_use_that_data(project, tmp_path):
    universe, bars = project
    _create_accounts()
    _run_days(DAYS[30:34], universe, bars, tmp_path)
    # 一只证券的数据少了最后一天：标的池里有它的账户当天都不推进、不出信号
    symbol = universe.symbols[0]
    _write_raw(symbol, bars[symbol][bars[symbol]["date"] < DAYS[34]])
    out = _cli("run-daily", "--no-fetch", "--date", _day(DAYS[34]), ok=False)
    assert "数据校验未通过" in out
    assert ledger.load_account("paper1").last_day == _day(DAYS[33])
    # 数据补齐后重新执行即可
    _write_raw(symbol, bars[symbol])
    _run_days(DAYS[34:35], universe, bars, tmp_path)


def test_fills_can_be_imported_before_the_days_data_has_been_fetched(project, tmp_path):
    """手册的顺序是收盘后先导入成交、再跑每日流程，而当天的行情是每日流程才取的。"""
    universe, bars = project
    _create_accounts()
    # 一直走到实盘账户有委托在等的那一天
    day = None
    for candidate in DAYS[30:50]:
        _cli("run-daily", "--no-fetch", "--date", _day(candidate), "--account", "live1", ok=None)
        if ledger.load_account("live1").last_day != _day(candidate):
            day = candidate
            break
    assert day is not None
    export = _broker_export(tmp_path, day, universe, bars, ledger.load_account("live1").cash)
    assert export is not None
    # 把本地数据退回到前一天：这就是收盘后、还没跑每日流程时的样子
    for symbol, frame in bars.items():
        _write_raw(symbol, frame[frame["date"] < day])
    _cli("update-data", "--no-fetch", "--date", _day(day), ok=None)
    out = _cli("fills-import", "live1", "--file", str(export), "--date", _day(day))
    assert "当天的行情还没有更新" in out and "已保存" in out
    stored = ledger.read_inputs("live1", _day(day)).fills
    assert stored and all(f["open_price"] == 0.0 for f in stored)
    # 数据到了之后记账，开盘价在记账时补上
    for symbol, frame in bars.items():
        _write_raw(symbol, frame)
    _cli("run-daily", "--no-fetch", "--date", _day(day), "--account", "live1")
    entry = ledger.read_journal("live1")[-1]
    assert entry["date"] == _day(day) and entry["record"]["fills"]
    assert all(f["open_price"] > 0 for f in entry["record"]["fills"])
    assert "滑点" in _cli("execution-stats", "live1")
    # 再导入一次同一天：已经记账，拒绝
    assert "已经处理完" in _cli("fills-import", "live1", "--file", str(export), "--date",
                             _day(day), ok=False)  # fmt: skip


def test_commands_refuse_inputs_that_cannot_be_right(project, tmp_path):
    universe, bars = project
    _create_accounts()
    _run_days(DAYS[30:33], universe, bars, tmp_path)
    assert "已经存在" in _cli(
        "account-create", "paper1", "--lookback", "20", "--top-k", "1", ok=False
    )
    assert "不是交易日" in _cli("cash-flow", "live1", "--deposit", "100", "--date", "2026-02-21",
                             ok=False)  # fmt: skip
    assert "已经处理完" in _cli("cash-flow", "live1", "--deposit", "100", "--date", _day(DAYS[31]),
                             ok=False)  # fmt: skip
    assert "模拟盘" in _cli("fills-none", "paper1", "--date", _day(DAYS[33]), ok=False)
    # 日期写错等于没有登记：只接受账户下一个要处理的交易日
    assert "下一个要处理的交易日" in _cli("fills-none", "live1", "--date", _day(DAYS[35]), ok=False)
    # 转出超过账面现金：登记时就拒绝，不等到那天记不进去
    assert "不够转出" in _cli("cash-flow", "live1", "--deposit", "-30000", "--date",
                           _day(DAYS[33]), ok=False)  # fmt: skip
    _cli("cash-flow", "live1", "--deposit", "-3000", "--date", _day(DAYS[33]))
    _cli("cash-flow", "live1", "--deposit", "1000", "--adjust", "1.5", "--date", _day(DAYS[33]))
    _run_days(DAYS[33:34], universe, bars, tmp_path)
    entry = ledger.read_journal("live1")[-1]
    assert entry["inputs"]["deposit"] == -2000.0 and entry["inputs"]["adjustment"] == 1.5
    assert entry["record"]["cash"] == 18001.5 and entry["state"]["contributed"] == 18000.0
    assert entry["record"]["nav"] == pytest.approx(18001.5 / 18000.0)
    assert "没有名为" in _cli("account-status", "nobody", ok=False)
    assert "必须写明原因" in _cli("account-rebase", "paper1", "--reason", " ", ok=False)
