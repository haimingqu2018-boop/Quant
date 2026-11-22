"""每日流程在各种开关组合下的行为：实盘账户、冻结、暂停记账、出错的账户。

来自评审 R1 的复现用例（原件在 review/tests_r1/test_r1_flow.py）。与原件不同的地方：
- 退出码：按开关的设定没有完整运行时是 3（评审的异议 7），原件里写的是 0。
- 「关掉量化、保留持仓」用量化开关（master.enabled / 账户的 enabled）来做，它会撤掉挂单；
  信号开关的含义是「不再出新信号，已经挂着的委托再执行一次」（评审的异议 2 要求把两种意思分开命名）。
- 数据校验不再是开关，相应的用例在 test_r1_validate.py。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from conftest import make_costs, make_universe
from r1util import PARAMS, SYMBOLS, key, run, where

from quant import control
from quant.paper import ledger


def add_account(name, mode, days):
    ledger.create_account(
        ledger.AccountConfig(name, mode, 20000.0, key(days[30]), dict(PARAMS)),
        make_universe(*SYMBOLS, t0=("518880.SH",)), make_costs(slippage_rate=0.0005),
    )  # fmt: skip


def test_live_account_with_execution_off_is_not_stuck_the_next_day(project):
    """实盘账户的执行开关关着：信号日照样产生委托，但不出清单；之后不要求用户报告下单结果。"""
    market, days = project
    add_account("live", ledger.LIVE, days)
    control.set_value("execution", False, "先不下单", account="live")
    first = run(days[34], ["--account", "live"])  # 周五，信号日
    assert first.exit_code == 3 and "不出清单：执行开关关闭" in first.output
    assert not (ledger.account_dir("live") / "tickets").exists()
    second = run(days[35], ["--account", "live"])
    assert second.exit_code == 3, second.output
    assert ledger.load_account("live").last_day == key(days[35])
    entry = ledger.read_journal("live")[-1]
    assert entry["record"]["fills"] == [] and entry["state"]["pending"]  # 委托留着
    assert entry["record"]["rejected"][0]["reason"] == "执行开关关闭，今天不撮合"
    # 用户自己下了单的话，照常导入，照记
    assert ledger.verify("live", market) == []


def test_live_account_without_a_ticket_is_never_asked_for_fills(project):
    """清单被风控挡住（没有写出文件）的日子，同样不要求确认成交：系统没有让用户去下单。"""
    market, days = project
    add_account("live", ledger.LIVE, days)
    risk = Path(ledger.paths.config_dir()) / "risk.toml"
    risk.write_text(risk.read_text(encoding="utf-8").replace("trading_enabled = true", "trading_enabled = false"),
                    encoding="utf-8")  # fmt: skip
    first = run(days[34], ["--account", "live"])
    assert "不出清单：出清单的开关处于关闭状态" in first.output
    assert run(days[36], ["--account", "live"]).exit_code == 0
    entries = ledger.read_journal("live")[-2:]
    assert [e["controls"]["no_ticket"] for e in entries] == [True, True]
    assert all("没有出过这一天的调仓清单" in e["record"]["rejected"][0]["reason"] for e in entries)
    assert ledger.verify("live", market) == []


def test_live_account_with_a_ticket_still_has_to_report_fills(project):
    """正常出了清单的日子，规则不变：必须导入成交或确认没有成交。"""
    market, days = project
    add_account("live", ledger.LIVE, days)
    assert run(days[34], ["--account", "live"]).exit_code == 0
    assert (ledger.account_dir("live") / "tickets" / f"{key(days[35])}.csv").exists()
    stuck = run(days[35], ["--account", "live"])
    assert stuck.exit_code == 1 and "委托在等待结果" in stuck.output
    assert ledger.load_account("live").last_day == key(days[34])


def test_live_account_with_signal_off_does_not_need_a_confirmation_every_day(project):
    """实盘账户：周五出了清单，用户决定不做，并把信号关掉。确认一次「没有成交」之后，账户一直往下记账。"""
    market, days = project
    add_account("live", ledger.LIVE, days)
    assert run(days[34], ["--account", "live"]).exit_code == 0
    assert ledger.load_account("live").pending
    control.set_value("signal", False, "不再调仓", account="live")
    ledger.write_inputs("live", key(days[35]), ledger.DayInputs(fills=[], note="没有下单"))
    later = run(days[45], ["--account", "live"])
    assert later.exit_code == 3, later.output
    assert ledger.load_account("live").last_day == key(days[45])
    monday = next(e for e in ledger.read_journal("live") if e["date"] == key(days[35]))
    assert monday["state"]["pending"] == []
    assert any(
        "信号开关关闭，没成交的委托不再顺延" in r["reason"] for r in monday["record"]["rejected"]
    )


def test_frozen_live_account_gets_no_ticket_and_no_questions(project):
    """账户的量化开关关着（冻结）的实盘账户：挂单撤掉，不出清单，照常估值记账。"""
    market, days = project
    add_account("live", ledger.LIVE, days)
    assert run(days[34], ["--account", "live"]).exit_code == 0
    tickets = ledger.account_dir("live") / "tickets"
    assert tickets.exists(), "前提：正常情况下周五会出清单"
    shutil.rmtree(tickets)
    control.set_value("enabled", False, "暂停这个账户", account="live")
    result = run(days[40], ["--account", "live"])  # 一周之后
    assert result.exit_code == 3 and "量化已关闭（冻结）" in result.output
    assert not tickets.exists()
    entries = ledger.read_journal("live")[-6:]
    assert all(e["controls"]["frozen"] and e["record"]["signal"] is None for e in entries)
    assert entries[0]["record"]["rejected"][0]["reason"] == "量化已关闭，撤销挂着的委托"
    assert all(e["record"]["positions"] == {} and e["state"]["pending"] == [] for e in entries)
    assert ledger.load_account("live").last_day == key(days[40])


def test_account_with_advance_off_is_skipped_and_gets_no_ticket(project):
    """记账环节关着：账户停在原处，不出清单，不出错。"""
    market, days = project
    add_account("live", ledger.LIVE, days)
    assert run(days[34], ["--account", "live"]).exit_code == 0
    shutil.rmtree(ledger.account_dir("live") / "tickets")
    control.set_value("stages.advance", False, "暂停处理")
    result = run(days[40], ["--account", "live"])
    assert result.exit_code == 3 and "跳过 live" in result.output
    assert not (ledger.account_dir("live") / "tickets").exists()
    assert ledger.load_account("live").last_day == key(days[34])


@pytest.mark.parametrize("damage", ["journal", "account.json", "config-mark"])
def test_one_broken_account_does_not_stop_the_others(project, damage):
    """一个账户的文件坏了，其余账户照常处理，坏的那个标为需要处理、退出码 1。"""
    market, days = project
    add_account("other", ledger.PAPER, days)
    assert run(days[33]).exit_code == 0
    if damage == "journal":
        with open(ledger.journal_path("acct"), "a", encoding="utf-8") as handle:
            handle.write('{"kind": "day", "date": "2026-02-2')  # 写到一半断电
    elif damage == "account.json":
        (ledger.account_dir("acct") / "account.json").write_text("{", encoding="utf-8")
    else:  # 日志里有一条没法用的配置调整（正常途径写不进去，这里直接写）
        sim = {**ledger.load_config("acct").sim, "price_band": "abc"}
        mark = {
            "kind": "config",
            "after": key(days[33]),
            "config": {"sim": sim},
            "diff": [],
            "reason": "x",
        }
        with open(ledger.journal_path("acct"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(mark, ensure_ascii=False) + "\n")
    result = run(days[35])
    assert ledger.load_account("other").last_day == key(days[35]), (
        f"other 没有被处理：{where(result.exception)}"
    )
    assert result.exit_code == 1 and "需要处理 acct" in result.output


def test_every_run_leaves_a_line_in_the_run_log(project):
    """每次执行每日流程都在 logs/runs.jsonl 留一行，包括量化关着的时候。"""
    market, days = project
    control.set_value("master.enabled", False, "测试")
    assert run(days[35]).exit_code == 3
    lines = (Path(ledger.paths.logs_dir()) / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[-1])
    assert entry["date"] == key(days[35]) and entry["exit"] == 3 and entry["master"] is False
    assert (
        entry["accounts"][0]["account"] == "acct"
        and entry["accounts"][0]["flags"]["frozen"] is True
    )


def test_freezing_right_after_a_signal_day_keeps_the_positions(project):
    """「关掉量化、保留持仓」：周五收盘后（信号已出、委托挂着）把量化关掉，持仓保持周五收盘时的样子。"""
    market, days = project
    friday = next(
        i for i in range(34, 110, 5)
        if run(days[i]).exit_code == 0 and ledger.load_account("acct").pending
        and ledger.read_journal("acct")[-1]["record"]["positions"]
    )  # fmt: skip
    held = ledger.read_journal("acct")[-1]["record"]["positions"]
    control.set_value("master.enabled", False, "关掉量化，保留持仓")
    assert run(days[friday + 12]).exit_code == 3
    entries = ledger.read_journal("acct")[-12:]
    assert all(e["record"]["positions"] == held and e["record"]["fills"] == [] for e in entries)
    assert len({round(e["record"]["equity"], 2) for e in entries}) > 1  # 估值照常
    # 再打开：下一个信号日照常出委托
    control.set_value("master.enabled", True, "恢复")
    assert run(days[friday + 17]).exit_code == 0
    assert any(e["record"]["orders"] for e in ledger.read_journal("acct")[-5:])


def test_signal_off_right_after_a_signal_day_finishes_that_rebalance_then_holds(project):
    """信号开关的含义：不再出新信号。周五已经发出的调仓周一照常执行一次，之后持仓不动。"""
    market, days = project
    friday = next(
        i for i in range(34, 110, 5)
        if run(days[i]).exit_code == 0 and ledger.load_account("acct").pending
    )  # fmt: skip
    planned = [(o.symbol, o.side) for o in ledger.load_account("acct").pending]
    control.set_value("stages.signal", False, "不再调仓")
    assert run(days[friday + 12]).exit_code == 3
    entries = ledger.read_journal("acct")[-12:]
    assert [(f["symbol"], f["side"]) for f in entries[0]["record"]["fills"]] == planned
    assert all(e["record"]["fills"] == [] and e["state"]["pending"] == [] for e in entries[1:])
    assert len({json.dumps(e["record"]["positions"], sort_keys=True) for e in entries}) == 1


def test_live_account_catches_up_after_the_quant_switch_was_off(project):
    """实盘账户，量化开关关了两周再打开，期间每天照常运行：那两周按冻结记账，打开后不卡。"""
    market, days = project
    add_account("live", ledger.LIVE, days)
    assert run(days[31], ["--account", "live"]).exit_code == 0  # 周二，账户里没有委托
    control.set_value("master.enabled", False, "出门两周")
    assert run(days[41], ["--account", "live"]).exit_code == 3
    control.set_value("master.enabled", True, "回来了")
    result = run(days[45], ["--account", "live"])
    assert ledger.load_account("live").last_day == key(days[45]), result.output
    assert result.exit_code == 0
    assert ledger.verify("live", market) == []


def test_live_account_catches_up_after_the_machine_was_off(project):
    """实盘账户，电脑关了两周（没有任何一次运行）：补跑时过去那些天没有出过清单，不要求逐日确认。"""
    market, days = project
    add_account("live", ledger.LIVE, days)
    assert run(days[31], ["--account", "live"]).exit_code == 0
    result = run(days[45], ["--account", "live"])
    assert result.exit_code == 0 and ledger.load_account("live").last_day == key(days[45]), (
        result.output
    )
    assert "这次补记了 14 个交易日" in result.output
    journal = ledger.read_journal("live")
    assert all(e["record"]["fills"] == [] for e in journal)  # 过去的委托没有人下过单
    # 最后一天挂着的委托出了清单，从明天起恢复正常的规则
    assert (ledger.account_dir("live") / "tickets" / f"{key(days[46])}.csv").exists()
    assert run(days[46], ["--account", "live"]).exit_code == 1


def test_frozen_state_is_shown_in_the_report(project):
    market, days = project
    control.set_value("enabled", False, "测试", account="acct")
    assert run(days[33]).exit_code == 3
    html = (ledger.paths.project_root() / "reports" / "acct" / "latest.html").read_text(
        encoding="utf-8"
    )
    assert "量化已关闭（冻结）" in html
