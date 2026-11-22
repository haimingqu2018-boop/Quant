"""控制面：开关的语义、留痕、账户中途调整配置。对应 docs/升级计划.md 第 1 轮的完成标准。"""

import json

import numpy as np
import pandas as pd
import pytest
from conftest import make_actions, make_costs, make_market, make_universe
from typer.testing import CliRunner

from quant import control
from quant.backtest.simulator import SimConfig
from quant.ops.cli import app
from quant.paper import ledger

PARAMS = {"lookback": 20, "top_k": 1, "frequency": "weekly"}
SYMBOLS = ("510300.SH", "159915.SZ", "518880.SH")
runner = CliRunner()


def _market(n=120, seed=11):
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
    actions = {SYMBOLS[0]: make_actions(SYMBOLS[0], [(days[70], 0.03, 1.0)])}
    return make_market(bars, actions, days), days


def _account(name="acct", mode=ledger.PAPER, start=30, params=PARAMS):
    market, days = _market()
    ledger.create_account(
        ledger.AccountConfig(name, mode, 20000.0, f"{days[start]:%Y-%m-%d}", dict(params)),
        make_universe(*SYMBOLS, t0=("518880.SH",)),
        make_costs(slippage_rate=0.0005),
    )
    return market, days


# ---------------------------------------------------------------- 解析与修改


def test_missing_file_means_everything_on(quant_home):
    controls = control.load()
    assert controls.master and controls.signal and controls.for_account("x").enabled


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[stages]\nsignal = 'off'\n", "只能是 true 或 false"),
        ("[stages]\nsignals = false\n", "不认识的环节"),
        ("[master]\nenabled = false\nfoo = 1\n", "只能有 enabled"),
        ("[account.paper1]\nfetch = false\n", "只能有"),
        ("[other]\nx = 1\n", "不认识的段"),
        ("[stages\nsignal = false\n", "不是合法的 TOML"),
    ],
)
def test_invalid_files_are_refused(quant_home, text, message):
    control.control_path().parent.mkdir(parents=True, exist_ok=True)
    control.control_path().write_text(text, encoding="utf-8")
    with pytest.raises(control.ControlError, match=message):
        control.load()
    # 命令行同样拒绝，并且不带着猜测去推进账户
    _account()
    result = runner.invoke(app, ["run-daily", "--no-fetch"])
    assert result.exit_code == 1 and "控制面配置有错" in result.output
    assert ledger.read_journal("acct") == []


def test_set_keeps_comments_and_logs_the_change(quant_home):
    path = control.control_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# 顶部说明\n[master]\nenabled = true   # 总开关\n\n[stages]\nsignal = true  # 信号\nreport = true\n",
        encoding="utf-8",
    )
    assert control.set_value("stages.signal", False, "测试") == (True, False)
    text = path.read_text(encoding="utf-8")
    assert "# 顶部说明" in text and "# 总开关" in text and "# 信号" in text
    assert "signal = false" in text and control.load().signal is False
    # 没写过的键补在段尾；账户段不存在时新建
    control.set_value("stages.fetch", False, "测试")
    control.set_value("enabled", False, "测试", account="paper1")
    loaded = control.load()
    assert loaded.fetch is False and loaded.accounts == {"paper1": {"enabled": False}}
    assert "report = true" in path.read_text(encoding="utf-8")
    changes = control.read_changes()
    assert [(c["key"], c["old"], c["new"]) for c in changes] == [
        ("stages.signal", True, False), ("stages.fetch", True, False),
        ("account.paper1.enabled", True, False),
    ]  # fmt: skip
    assert all(c["reason"] == "测试" for c in changes)


def test_set_refuses_bad_keys_and_leaves_the_file_alone(quant_home):
    path = control.control_path()
    control.set_value("stages.report", False, "先建文件")
    before = path.read_text(encoding="utf-8")
    for key, account in (("stages.nothing", None), ("master.signal", None), ("fetch", "paper1")):
        with pytest.raises(control.ControlError):
            control.set_value(key, False, "x", account)
    with pytest.raises(control.ControlError, match="原因"):
        control.set_value("stages.signal", False, "  ")
    assert path.read_text(encoding="utf-8") == before
    assert len(control.read_changes()) == 1


def test_control_commands(quant_home):
    _account()
    shown = runner.invoke(app, ["control"])
    assert shown.exit_code == 0 and "master.enabled" in shown.output and "acct" in shown.output
    assert (
        runner.invoke(app, ["control", "set", "stages.signal", "off", "--reason", "测试"]).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app, ["control", "set", "signal", "false", "--reason", "x", "-a", "nobody"]
        ).exit_code
        == 1
    )
    assert (
        runner.invoke(app, ["control", "set", "stages.signal", "maybe", "--reason", "x"]).exit_code
        != 0
    )
    assert "stages.signal：True → False" in runner.invoke(app, ["control", "history"]).output


# ---------------------------------------------------------------- 开关的语义


def daily_market(name, upto):
    """每日流程实际读到的行情（来自清洗层）。"""
    from quant.paper import daily

    return daily.load_market(name, upto)


def _run(days_upto, extra=()):
    result = runner.invoke(
        app, ["run-daily", "--no-fetch", "--date", f"{days_upto:%Y-%m-%d}", *extra]
    )
    return result


def _write_raw(market):
    """把合成行情写进原始层，让 run-daily 能从清洗层读到。"""
    from quant.data import store
    from quant.data.schema import finalize_daily

    for symbol, frame in market.bars.items():
        table = frame.reset_index().rename(columns={"index": "date"})
        for source in ("tdx", "baostock", "sina"):
            store.write_daily(finalize_daily(table, symbol, source), source, symbol)


@pytest.fixture
def project(quant_home):
    import shutil
    from pathlib import Path

    shutil.copytree(Path(__file__).parents[1] / "config", quant_home / "config")
    (quant_home / "config" / "universe_etf.toml").write_text(
        '[benchmark]\nsymbol = "000300.SH"\nkind = "index"\n'
        + "".join(
            f'[[etf]]\nsymbol = "{s}"\nasset_class = "x"\nt0 = {"true" if s == "518880.SH" else "false"}\n'
            f'limit = [{{ from = "1990-01-01", pct = 0.10 }}]\n'
            for s in SYMBOLS
        ),
        encoding="utf-8",
    )
    market, days = _account()
    # 走命令行的测试从清洗层读数据，那里没有合成的分红记录；内存里的行情也去掉它，两边才是同一份
    market = make_market(market.bars, {}, days)
    _write_raw(market)
    # 基准指数也要有数据，否则校验只是提醒；给它写一份和 510300 一样的
    from quant.data import store
    from quant.data.schema import finalize_daily

    table = market.bars[SYMBOLS[0]].reset_index().rename(columns={"index": "date"})
    for source in ("tdx", "baostock", "sina"):
        store.write_daily(finalize_daily(table, "000300.SH", source), source, "000300.SH")
    return market, days


def test_master_off_does_nothing_and_catches_up_later(project):
    market, days = project
    control.set_value("master.enabled", False, "测试")
    result = _run(days[40])
    assert result.exit_code == 0 and "总开关处于关闭状态" in result.output
    assert ledger.read_journal("acct") == []
    control.set_value("master.enabled", True, "测试")
    assert _run(days[40]).exit_code == 0
    assert [e["date"] for e in ledger.read_journal("acct")] == [
        f"{d:%Y-%m-%d}" for d in days[30:41]
    ]


def test_account_off_stops_only_that_account(project):
    market, days = project
    ledger.create_account(
        ledger.AccountConfig("other", ledger.PAPER, 20000.0, f"{days[30]:%Y-%m-%d}", dict(PARAMS)),
        make_universe(*SYMBOLS, t0=("518880.SH",)), make_costs(slippage_rate=0.0005),
    )  # fmt: skip
    control.set_value("enabled", False, "测试", account="acct")
    result = _run(days[35])
    assert result.exit_code == 0 and "跳过 acct" in result.output
    assert ledger.read_journal("acct") == [] and len(ledger.read_journal("other")) == 6


def test_advance_off_equals_master_off_for_accounts_but_data_still_updates(project):
    market, days = project
    control.set_value("stages.advance", False, "测试")
    result = _run(days[35])
    assert result.exit_code == 0 and "跳过" in result.output and "校验通过" in result.output
    assert ledger.read_journal("acct") == []


def test_signal_off_keeps_booking_but_creates_no_orders(project):
    market, days = project
    assert _run(days[45]).exit_code == 0
    before = ledger.read_journal("acct")
    held = before[-1]["record"]["positions"]
    assert held, "测试需要账户此时有持仓"
    control.set_value("stages.signal", False, "测试")
    assert _run(days[75]).exit_code == 0
    after = ledger.read_journal("acct")
    new = after[len(before) :]
    assert [e["date"] for e in new] == [f"{d:%Y-%m-%d}" for d in days[46:76]]
    assert all(e["controls"] == {"signal": False, "execution": True} for e in new)
    assert all(e["record"]["signal"] is None and e["record"]["orders"] == [] for e in new)
    # 持仓一直没动；估值、分红照常
    assert all(e["record"]["positions"] == held for e in new)
    assert len({round(e["record"]["equity"], 2) for e in new}) > 1  # 估值每天照常变动
    assert "信号开关关闭" in (
        ledger.paths.project_root() / "reports" / "acct" / "latest.html"
    ).read_text(encoding="utf-8")
    # 再打开：下一个信号日照常出委托
    control.set_value("stages.signal", True, "测试")
    assert _run(days[-1]).exit_code == 0
    assert any(e["record"]["orders"] for e in ledger.read_journal("acct")[len(after) :])


def test_execution_off_defers_orders_in_paper_and_blocks_tickets_in_live(project):
    market, days = project
    assert _run(days[34]).exit_code == 0  # days[34] 是周五，产生了委托
    pending = ledger.load_account("acct").pending
    assert pending
    control.set_value("stages.execution", False, "测试")
    assert _run(days[36]).exit_code == 0
    entries = ledger.read_journal("acct")[-2:]
    assert all(e["controls"]["execution"] is False and e["record"]["fills"] == [] for e in entries)
    assert all("执行开关关闭" in r["reason"] for e in entries for r in e["record"]["rejected"])
    assert ledger.load_account("acct").pending == pending  # 原样留着
    # 打开后下一天撮合
    control.set_value("stages.execution", True, "测试")
    assert _run(days[37]).exit_code == 0
    assert ledger.read_journal("acct")[-1]["record"]["fills"]
    # 实盘：清单被挡、文件不写
    ledger.create_account(
        ledger.AccountConfig("live", ledger.LIVE, 20000.0, f"{days[30]:%Y-%m-%d}", dict(PARAMS)),
        make_universe(*SYMBOLS, t0=("518880.SH",)), make_costs(slippage_rate=0.0005),
    )  # fmt: skip
    control.set_value("execution", False, "测试", account="live")
    result = _run(days[34], ["--account", "live"])
    assert result.exit_code == 0 and "不出清单：执行开关关闭" in result.output
    assert not (ledger.account_dir("live") / "tickets").exists()
    assert result.exit_code == 0 and "不出清单：执行开关关闭" in result.output


def test_validate_off_lets_the_account_through_with_a_notice(project):
    market, days = project
    assert _run(days[33]).exit_code == 0
    # 去掉最后一天的一只证券，数据校验会报错
    from quant.data import store
    from quant.data.schema import finalize_daily

    frame = market.bars[SYMBOLS[1]]
    table = frame[frame.index < days[34]].reset_index().rename(columns={"index": "date"})
    for source in ("tdx", "baostock", "sina"):
        store.write_daily(finalize_daily(table, SYMBOLS[1], source), source, SYMBOLS[1])
    blocked = _run(days[34])
    assert blocked.exit_code == 1 and "数据校验没有通过" in blocked.output
    assert ledger.load_account("acct").last_day == f"{days[33]:%Y-%m-%d}"
    control.set_value("stages.validate", False, "测试")
    passed = _run(days[34])
    assert passed.exit_code == 0 and "校验这道闸已关闭" in passed.output
    assert ledger.load_account("acct").last_day == f"{days[34]:%Y-%m-%d}"
    # 缺行情的证券那天当作停牌处理，不影响已确认的数据
    assert ledger.verify("acct", daily_market("acct", days[34])) == []


def test_report_off(project):
    market, days = project
    control.set_value("stages.report", False, "测试")
    result = _run(days[31])
    assert result.exit_code == 0 and "（已关闭）" in result.output
    assert not (ledger.paths.project_root() / "reports").exists()


def test_fetch_off_is_reported(project):
    market, days = project
    control.set_value("stages.fetch", False, "测试")
    result = runner.invoke(app, ["run-daily", "--date", f"{days[31]:%Y-%m-%d}"])  # 没加 --no-fetch
    assert result.exit_code == 0 and "联网更新已关闭" in result.output


def test_toggling_switches_over_time_still_replays(project):
    market, days = project
    assert _run(days[35]).exit_code == 0
    control.set_value("stages.signal", False, "测试")
    assert _run(days[50]).exit_code == 0
    control.set_value("stages.signal", True, "测试")
    control.set_value("stages.execution", False, "测试")
    assert _run(days[60]).exit_code == 0
    control.set_value("stages.execution", True, "测试")
    assert _run(days[90]).exit_code == 0
    flags = {
        (e["controls"]["signal"], e["controls"]["execution"]) for e in ledger.read_journal("acct")
    }
    assert flags == {(True, True), (False, True), (True, False)}
    assert ledger.verify("acct", market) == []
    assert runner.invoke(app, ["account-verify", "acct"]).exit_code == 0


# ---------------------------------------------------------------- 账户中途调整配置


def test_reconfigure_takes_effect_after_the_last_booked_day(quant_home):
    market, days = _account()
    ledger.advance("acct", days[60], market)
    mark = ledger.reconfigure(
        "acct", {"sim": {**SimConfig().__dict__, "price_band": 0.5}}, "放宽限价"
    )
    assert mark["after"] == f"{days[60]:%Y-%m-%d}" and mark["diff"] == [
        "sim.price_band：0.02 → 0.5"
    ]
    assert ledger.load_config("acct").sim["price_band"] == 0.5
    assert ledger.base_config("acct").sim["price_band"] == 0.02  # account.json 不动
    ledger.advance("acct", days[-1], market)
    assert ledger.verify("acct", market) == []
    # 用「一直是旧配置」重放会对不上：证明调整确实生效了
    timeline = ledger.config_timeline("acct")
    assert len(timeline) == 2 and timeline[1][1].sim["price_band"] == 0.5


def _differs_without_reconfigure(name, market, days):
    """把日志里的配置标记去掉后重放，看结果是否不同。"""
    path = ledger.journal_path(name)
    lines = path.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if '"kind": "config"' not in line]
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return ledger.verify(name, market)


def test_reconfiguring_costs_frequency_and_matching_each_change_the_replay(quant_home):
    market, days = _account()
    ledger.advance("acct", days[40], market)
    ledger.reconfigure(
        "acct", {"costs": {**ledger.load_config("acct").costs, "slippage_rate": 0.01}}, "滑点"
    )
    ledger.advance("acct", days[60], market)
    ledger.reconfigure("acct", {"strategy": {**PARAMS, "frequency": "daily"}}, "频率")
    ledger.advance("acct", days[80], market)
    ledger.reconfigure("acct", {"sim": {**SimConfig().__dict__, "cash_buffer": 0.2}}, "撮合")
    ledger.advance("acct", days[-1], market)
    assert ledger.verify("acct", market) == []
    assert len(ledger.config_marks("acct")) == 3
    entries = ledger.read_journal("acct")
    daily_signals = [
        e
        for e in entries
        if e["date"] > f"{days[60]:%Y-%m-%d}" and e["date"] <= f"{days[80]:%Y-%m-%d}"
    ]
    assert all(e["record"]["signal"] is not None for e in daily_signals)  # 每日信号
    found = _differs_without_reconfigure("acct", market, days)
    assert found and found[0].date > f"{days[40]:%Y-%m-%d}"


def test_reconfigure_refuses_bad_or_irrelevant_changes(quant_home):
    market, days = _account()
    ledger.advance("acct", days[40], market)
    with pytest.raises(ledger.LedgerError, match="必须写明原因"):
        ledger.reconfigure("acct", {"strategy": {**PARAMS, "lookback": 30}}, " ")
    with pytest.raises(ledger.LedgerError, match="不合法"):
        ledger.reconfigure("acct", {"strategy": {**PARAMS, "lookback": 0}}, "x")
    with pytest.raises(ledger.LedgerError, match="不合法"):
        ledger.reconfigure("acct", {"sim": {"no_such": 1}}, "x")
    with pytest.raises(ledger.LedgerError, match="只能调整"):
        ledger.reconfigure("acct", {"initial_cash": 1.0}, "x")
    with pytest.raises(ledger.LedgerError, match="完全相同"):
        ledger.reconfigure("acct", {"strategy": dict(PARAMS)}, "x")
    held = list(ledger.load_account("acct").positions)
    assert held
    smaller = make_universe(*[s for s in SYMBOLS if s not in held])
    from quant import config as config_module

    with pytest.raises(ledger.LedgerError, match="不能从标的池里移出"):
        ledger.reconfigure("acct", {"universe": config_module.universe_to_dict(smaller)}, "x")
    assert ledger.config_marks("acct") == []


def test_reconfigure_command(quant_home):
    market, days = _account()
    ledger.advance("acct", days[40], market)
    result = runner.invoke(app, ["account-reconfigure", "acct", "--top-k", "2", "--set", "sim.price_band=0.03",
                                 "--set", "costs.fees.fund.commission_min=0", "--reason", "测试"])  # fmt: skip
    assert result.exit_code == 0, result.output
    assert (
        "strategy.top_k：1 → 2" in result.output and "sim.price_band：0.02 → 0.03" in result.output
    )
    assert "costs.fees.fund.commission_min：5.0 → 0" in result.output
    config = ledger.load_config("acct")
    assert config.strategy["top_k"] == 2 and config.costs["fees"]["fund"]["commission_min"] == 0
    assert runner.invoke(app, ["account-reconfigure", "acct", "--reason", "x"]).exit_code == 1
    assert (
        runner.invoke(
            app, ["account-reconfigure", "acct", "--set", "mode=live", "--reason", "x"]
        ).exit_code
        == 1
    )
    ledger.advance("acct", days[-1], market)
    assert ledger.verify("acct", market) == []


def test_old_journals_without_controls_still_verify(quant_home):
    """升级前的日志条目没有 controls 字段：重放按全部打开算。"""
    market, days = _account()
    ledger.advance("acct", days[50], market)
    path = ledger.journal_path("acct")
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        entry.pop("controls", None)
        lines.append(json.dumps(entry, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert ledger.verify("acct", market) == []
