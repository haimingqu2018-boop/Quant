"""控制面：开关的语义、留痕、账户中途调整配置。对应 docs/升级计划.md 第 1 轮的完成标准。

实盘账户与各种开关组合的流程在 test_r1_flow.py，文件改写的各种形态在 test_r1_control_file.py。
"""

import json

import pytest
from conftest import make_costs, make_universe
from r1util import PARAMS, SYMBOLS, account, key, run, runner

from quant import control
from quant.backtest import rules
from quant.backtest.simulator import SimConfig
from quant.ops.cli import app
from quant.paper import ledger

# ---------------------------------------------------------------- 解析与修改


def test_missing_file_means_everything_on(quant_home):
    controls = control.load()
    effective = controls.for_account("x")
    assert controls.master and controls.signal and effective.normal and not effective.frozen
    assert effective.step_flags() == {"signal": True, "execution": True, "frozen": False}


def test_effective_switches_combine_master_stage_and_account():
    controls = control.Controls(
        master=True, signal=False, accounts={"a": {"enabled": False}, "b": {"execution": False}}
    )
    assert controls.for_account("a").step_flags() == {
        "signal": False,
        "execution": True,
        "frozen": True,
    }
    assert controls.for_account("b").step_flags() == {
        "signal": False,
        "execution": False,
        "frozen": False,
    }
    assert control.Controls(master=False).for_account("c").frozen
    assert not control.Controls(advance=False).for_account("c").advance
    assert controls.unknown_accounts(["a"]) == ["b"]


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
    # 每日流程同样拒绝，并且不带着猜测去推进账户
    account()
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
    # 没写过的键补在这一段已有的键后面；账户段不存在时新建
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
    # 设成它已经是的值：不动文件，也不多留一条记录
    before = path.read_text(encoding="utf-8")
    assert control.set_value("stages.fetch", False, "重复") == (False, False)
    assert path.read_text(encoding="utf-8") == before and len(control.read_changes()) == 3


def test_set_refuses_bad_keys_and_leaves_the_file_alone(quant_home):
    path = control.control_path()
    control.set_value("stages.report", False, "先建文件")
    before = path.read_text(encoding="utf-8")
    for name, owner in (("stages.nothing", None), ("master.signal", None), ("fetch", "paper1")):
        with pytest.raises(control.ControlError):
            control.set_value(name, False, "x", owner)
    with pytest.raises(control.ControlError, match="原因"):
        control.set_value("stages.signal", False, "  ")
    assert path.read_text(encoding="utf-8") == before
    assert len(control.read_changes()) == 1


def test_a_file_set_cannot_edit_in_place_is_rewritten_with_the_same_values(quant_home):
    path = control.control_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        'stages = { signal = true, report = false }\n[account."我的账户"]\nsignal = false\n',
        encoding="utf-8",
    )
    control.set_value("stages.signal", False, "测试")
    loaded = control.load()
    assert (loaded.signal, loaded.report, loaded.fetch) == (False, False, True)
    assert loaded.accounts == {"我的账户": {"signal": False}}
    assert path.read_text(encoding="utf-8").startswith("# 控制面")  # 整份重写成了标准格式


def test_control_commands(quant_home):
    account()
    shown = runner.invoke(app, ["control"], env={"COLUMNS": "300"})
    assert shown.exit_code == 0 and "master.enabled" in shown.output and "acct" in shown.output
    assert "数据校验不能关闭" in shown.output
    done = runner.invoke(
        app, ["control", "set", "stages.signal", "off", "--reason", "测试"], env={"COLUMNS": "300"}
    )
    assert (
        done.exit_code == 0
        and "stages.signal：True → False" in done.output
        and "不再调仓" in done.output
    )
    again = runner.invoke(app, ["control", "set", "stages.signal", "off", "--reason", "测试"])
    assert again.exit_code == 0 and "没有改动" in again.output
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
    refused = runner.invoke(app, ["control", "set", "stages.validate", "false", "--reason", "x"])
    assert refused.exit_code == 1 and "数据校验不能关闭" in refused.output
    assert "stages.signal：True → False" in runner.invoke(app, ["control", "history"]).output
    control.set_value("enabled", False, "测试", account="acct")
    frozen = runner.invoke(app, ["control"], env={"COLUMNS": "300"})
    assert "冻结" in frozen.output


# ---------------------------------------------------------------- 模拟盘上各个开关的语义


def test_quant_switch_off_freezes_and_books_valuation_only(project):
    market, days = project
    assert run(days[34]).exit_code == 0  # 周五，产生了委托
    pending = ledger.load_account("acct").pending
    assert pending
    control.set_value("master.enabled", False, "测试")
    result = run(days[40])
    assert result.exit_code == 3 and "量化总开关处于关闭状态" in result.output
    entries = ledger.read_journal("acct")[-6:]
    assert [e["date"] for e in entries] == [key(d) for d in days[35:41]]
    assert all(
        e["controls"] == {"signal": True, "execution": True, "frozen": True, "no_ticket": False}
        for e in entries
    )
    # 第一天撤掉挂单并写明；之后没有委托、没有成交、没有信号
    assert [r["reason"] for r in entries[0]["record"]["rejected"]] == ["量化已关闭，撤销挂着的委托"]
    assert all(
        e["record"]["fills"] == [] and e["record"]["signal"] is None and e["state"]["pending"] == []
        for e in entries
    )
    assert all(e["record"]["equity"] == 20000.0 for e in entries)  # 空仓：净值不动
    # 账户自己的量化开关同理，只影响它自己
    control.set_value("master.enabled", True, "测试")
    ledger.create_account(
        ledger.AccountConfig("other", ledger.PAPER, 20000.0, key(days[30]), dict(PARAMS)),
        make_universe(*SYMBOLS, t0=("518880.SH",)), make_costs(slippage_rate=0.0005),
    )  # fmt: skip
    control.set_value("enabled", False, "测试", account="acct")
    assert run(days[45]).exit_code == 3
    assert ledger.read_journal("acct")[-1]["controls"]["frozen"] is True
    assert ledger.read_journal("other")[-1]["controls"]["frozen"] is False
    assert any(e["record"]["fills"] for e in ledger.read_journal("other"))


def test_advance_off_pauses_processing_and_catches_up_with_the_switches_of_that_moment(project):
    market, days = project
    control.set_value("stages.advance", False, "测试")
    result = run(days[35])
    assert result.exit_code == 3 and "跳过 acct" in result.output and "校验通过" in result.output
    assert ledger.read_journal("acct") == []
    control.set_value("stages.advance", True, "测试")
    done = run(days[40])
    assert done.exit_code == 0 and "这次补记了 11 个交易日" in done.output
    entries = ledger.read_journal("acct")
    assert [e["date"] for e in entries] == [key(d) for d in days[30:41]]
    # 「暂停处理」不是「暂停交易」：补的那几天照常出信号、照常成交
    assert any(e["record"]["fills"] for e in entries) and all(
        not e["controls"]["frozen"] for e in entries
    )


def test_signal_off_lets_pending_orders_run_once_and_then_holds(project):
    market, days = project
    assert run(days[45]).exit_code == 0
    before = ledger.read_journal("acct")
    held = before[-1]["record"]["positions"]
    assert held, "测试需要账户此时有持仓"
    control.set_value("stages.signal", False, "测试")
    assert run(days[75]).exit_code == 3
    after = ledger.read_journal("acct")
    new = after[len(before) :]
    assert [e["date"] for e in new] == [key(d) for d in days[46:76]]
    assert all(e["controls"]["signal"] is False and not e["controls"]["frozen"] for e in new)
    assert all(e["record"]["signal"] is None and e["record"]["orders"] == [] for e in new)
    assert all(e["record"]["positions"] == held for e in new)  # 关的时候没有挂单：持仓一直不动
    assert len({round(e["record"]["equity"], 2) for e in new}) > 1  # 估值每天照常变动
    html = (ledger.paths.project_root() / "reports" / "acct" / "latest.html").read_text(
        encoding="utf-8"
    )
    assert "信号开关关闭" in html
    control.set_value("stages.signal", True, "测试")
    assert run(days[-1]).exit_code == 0
    assert any(e["record"]["orders"] for e in ledger.read_journal("acct")[len(after) :])


def test_execution_off_keeps_orders_in_paper_until_a_new_signal_replaces_them(project):
    market, days = project
    assert run(days[34]).exit_code == 0  # 周五
    pending = ledger.load_account("acct").pending
    assert pending
    control.set_value("stages.execution", False, "测试")
    assert run(days[36]).exit_code == 3
    entries = ledger.read_journal("acct")[-2:]
    assert all(e["controls"]["execution"] is False and e["record"]["fills"] == [] for e in entries)
    assert all(
        r["reason"] == "执行开关关闭，今天不撮合" for e in entries for r in e["record"]["rejected"]
    )
    assert ledger.load_account("acct").pending == pending  # 原样留着
    control.set_value("stages.execution", True, "测试")
    assert run(days[37]).exit_code == 0
    assert ledger.read_journal("acct")[-1]["record"]["fills"]


def test_report_and_fetch_switches(project):
    market, days = project
    control.set_value("stages.report", False, "测试")
    result = run(days[31])
    assert (
        result.exit_code == 0 and "（已关闭）" in result.output
    )  # 这两个开关不影响账面，不算「没有完整运行」
    assert not (ledger.paths.project_root() / "reports").exists()
    control.set_value("stages.fetch", False, "测试")
    online = runner.invoke(app, ["run-daily", "--date", key(days[32])])  # 没加 --no-fetch
    assert online.exit_code == 0 and "联网更新已关闭" in online.output


def test_toggling_switches_over_time_still_replays(project):
    market, days = project
    assert run(days[35]).exit_code == 0
    control.set_value("stages.signal", False, "测试")
    assert run(days[50]).exit_code == 3
    control.set_value("stages.signal", True, "测试")
    control.set_value("stages.execution", False, "测试")
    assert run(days[60]).exit_code == 3
    control.set_value("stages.execution", True, "测试")
    control.set_value("master.enabled", False, "测试")
    assert run(days[70]).exit_code == 3
    control.set_value("master.enabled", True, "测试")
    assert run(days[90]).exit_code == 0
    seen = {
        (e["controls"]["signal"], e["controls"]["execution"], e["controls"]["frozen"])
        for e in ledger.read_journal("acct")
    }
    assert seen == {
        (True, True, False),
        (False, True, False),
        (True, False, False),
        (True, True, True),
    }
    assert ledger.verify("acct", market) == []
    assert runner.invoke(app, ["account-verify", "acct"]).exit_code == 0
    # 重放用的是日志里记的开关：现在把开关全关掉，历史照样对得上
    control.set_value("master.enabled", False, "测试")
    assert ledger.verify("acct", market) == []


def test_replay_notices_when_a_recorded_switch_is_altered(project):
    """日志里记的开关确实参与了重放：把某一天的记录从「冻结」改成「正常」，重算就对不上。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    control.set_value("master.enabled", False, "测试")
    assert run(days[36]).exit_code == 3
    path = ledger.journal_path("acct")
    lines = path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[-2])
    assert entry["controls"]["frozen"] is True
    entry["controls"]["frozen"] = False
    lines[-2] = json.dumps(entry, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    found = ledger.verify("acct", market)
    assert found and found[0].date == entry["date"]


# ---------------------------------------------------------------- 账户中途调整配置


def test_reconfigure_takes_effect_after_the_last_booked_day(quant_home):
    market, days = account()
    ledger.advance("acct", days[60], market)
    mark = ledger.reconfigure(
        "acct", {"sim": {**SimConfig().__dict__, "price_band": 0.5}}, "放宽限价"
    )
    assert mark["after"] == key(days[60]) and mark["diff"] == ["sim.price_band：0.02 → 0.5"]
    assert ledger.load_config("acct").sim["price_band"] == 0.5
    assert ledger.base_config("acct").sim["price_band"] == 0.02  # account.json 不动
    ledger.advance("acct", days[-1], market)
    assert ledger.verify("acct", market) == []
    timeline = ledger.config_timeline("acct")
    assert len(timeline) == 2 and timeline[1][1].sim["price_band"] == 0.5
    assert ledger.config_on(timeline, key(days[60])).sim["price_band"] == 0.02
    assert ledger.config_on(timeline, key(days[61])).sim["price_band"] == 0.5


def test_reconfigured_matching_settings_change_what_actually_happens(quant_home):
    """调整不只是「记下来、重放一致」，还要真的改变撮合：把买入限价收到几乎为 0，之后的买单都因为高于限价而不成交。"""
    market, days = account()
    ledger.advance("acct", days[40], market)
    ledger.reconfigure("acct", {"sim": {**SimConfig().__dict__, "price_band": 1e-6}}, "收紧限价")
    ledger.advance("acct", days[-1], market)
    entries = ledger.read_journal("acct")
    later = [e for e in entries if e["date"] > key(days[40])]
    buys_before = [
        f
        for e in entries
        if e["date"] <= key(days[40])
        for f in e["record"]["fills"]
        if f["side"] == "buy"
    ]
    refused = [r for e in later for r in e["record"]["rejected"] if "高于限价" in r["reason"]]
    assert buys_before and refused
    for entry in later:  # 之后成交的买单，开盘价都没有高出参考价
        for fill in (f for f in entry["record"]["fills"] if f["side"] == "buy"):
            previous = market.last_close(
                fill["symbol"], __import__("pandas").Timestamp(entry["date"]), inclusive=False
            )
            assert fill["open_price"] <= rules.round_price(previous, 0.001) + 1e-9


def test_reconfigured_costs_and_frequency_change_what_actually_happens(quant_home):
    market, days = account()
    ledger.advance("acct", days[40], market)
    costs = {**ledger.load_config("acct").costs, "slippage_rate": 0.01}
    ledger.reconfigure("acct", {"costs": costs}, "滑点改成 1%")
    ledger.advance("acct", days[60], market)
    ledger.reconfigure("acct", {"strategy": {**PARAMS, "frequency": "daily"}}, "改成每日")
    ledger.advance("acct", days[-1], market)
    assert ledger.verify("acct", market) == [] and len(ledger.config_marks("acct")) == 2
    entries = ledger.read_journal("acct")

    def slippage(entry, fill):
        sign = 1 if fill["side"] == "buy" else -1
        return sign * (fill["price"] / fill["open_price"] - 1)

    early = [
        slippage(e, f) for e in entries if e["date"] <= key(days[40]) for f in e["record"]["fills"]
    ]
    late = [
        slippage(e, f)
        for e in entries
        if key(days[40]) < e["date"] <= key(days[60])
        for f in e["record"]["fills"]
    ]
    assert early and late
    assert all(0.0004 < s < 0.0012 for s in early)  # 万 5，向不利方向取整到 0.001 元
    assert all(0.0099 < s < 0.0107 or s < 0.0099 and s > 0.0 for s in late) and max(late) > 0.009
    # 每日调仓：改完之后每个交易日都有信号；之前只有周五有
    assert all(e["record"]["signal"] is not None for e in entries if e["date"] > key(days[60]))
    weekly = [
        e for e in entries if e["date"] <= key(days[60]) and e["record"]["signal"] is not None
    ]
    assert all(__import__("pandas").Timestamp(e["date"]).weekday() == 4 for e in weekly)


def test_reconfigure_with_an_explicit_effective_date(quant_home):
    market, days = account()
    ledger.advance("acct", days[40], market)
    with pytest.raises(ledger.LedgerError, match="已经记账"):
        ledger.reconfigure("acct", {"strategy": {**PARAMS, "top_k": 2}}, "x", after=key(days[38]))
    mark = ledger.reconfigure(
        "acct", {"strategy": {**PARAMS, "top_k": 2}}, "下周起", after=key(days[45])
    )
    assert mark["after"] == key(days[45])
    with pytest.raises(ledger.LedgerError, match="不能比它更早"):
        ledger.reconfigure("acct", {"strategy": {**PARAMS, "top_k": 3}}, "x", after=key(days[42]))
    ledger.advance("acct", days[-1], market)
    timeline = ledger.config_timeline("acct")
    assert ledger.config_on(timeline, key(days[45])).strategy["top_k"] == 1
    assert ledger.config_on(timeline, key(days[46])).strategy["top_k"] == 2
    assert ledger.verify("acct", market) == []


def test_reconfigure_refuses_bad_or_irrelevant_changes(quant_home):
    market, days = account()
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
    market, days = account()
    ledger.advance("acct", days[40], market)
    result = runner.invoke(
        app,
        ["account-reconfigure", "acct", "--top-k", "2", "--set", "sim.price_band=0.03",
         "--set", "costs.fees.fund.commission_min=0", "--reason", "测试"],
        env={"COLUMNS": "300"},
    )  # fmt: skip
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
    dated = runner.invoke(
        app,
        [
            "account-reconfigure",
            "acct",
            "--top-k",
            "1",
            "--from",
            key(days[50]),
            "--reason",
            "测试",
        ],
    )
    assert dated.exit_code == 0 and ledger.config_marks("acct")[-1]["after"] == key(days[49])
    ledger.advance("acct", days[-1], market)
    assert ledger.verify("acct", market) == []


def test_old_journals_without_controls_still_verify(quant_home):
    """升级前的日志条目没有 controls 字段：重放按全部打开算。"""
    market, days = account()
    ledger.advance("acct", days[50], market)
    path = ledger.journal_path("acct")
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        entry.pop("controls", None)
        lines.append(json.dumps(entry, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert ledger.verify("acct", market) == []
