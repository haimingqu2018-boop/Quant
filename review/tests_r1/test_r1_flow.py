"""每日流程在各种开关组合下的行为：实盘账户、被跳过的账户、出错的账户、总开关。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from qhelpers import make_costs, make_universe
from r1util import PARAMS, SYMBOLS, key, run, where

from quant import control
from quant.paper import ledger


def add_account(name, mode, days):
    ledger.create_account(
        ledger.AccountConfig(name, mode, 20000.0, key(days[30]), dict(PARAMS)),
        make_universe(*SYMBOLS, t0=("518880.SH",)), make_costs(slippage_rate=0.0005),
    )  # fmt: skip


def test_live_account_with_execution_off_is_not_stuck_the_next_day(project):
    """实盘账户的执行开关关着：信号日照样产生委托，但不出清单。

    应当：既然系统没有给清单，下一个交易日不该再要求用户「导入成交或确认无成交」。
    实际：第二天起账户停住，run-daily 每天退出码 1，要每天手工 fills-none。
    """
    market, days = project
    add_account("live", ledger.LIVE, days)
    control.set_value("execution", False, "先不下单", account="live")
    first = run(days[34], ["--account", "live"])  # 周五，信号日
    assert first.exit_code == 0 and "不出清单：执行开关关闭" in first.output
    assert not (ledger.account_dir("live") / "tickets").exists()
    second = run(days[35], ["--account", "live"])
    assert second.exit_code == 0, second.output
    assert ledger.load_account("live").last_day == key(days[35])


def test_live_account_with_signal_off_does_not_need_a_confirmation_every_day(project):
    """实盘账户：周五出了清单，用户决定不做，并把信号关掉（「关掉量化、保留持仓」）。

    应当：确认一次「没有成交」之后，账户能一直往下记账。
    实际：旧委托永远挂着（没有新的信号日来取代它），每个交易日都要再确认一次，否则账户停住、退出码 1。
    """
    market, days = project
    add_account("live", ledger.LIVE, days)
    assert run(days[34], ["--account", "live"]).exit_code == 0
    assert ledger.load_account("live").pending
    control.set_value("signal", False, "关掉量化，保留持仓", account="live")
    ledger.write_inputs("live", key(days[35]), ledger.DayInputs(fills=[], note="没有下单"))
    later = run(days[45], ["--account", "live"])
    assert later.exit_code == 0, later.output
    assert ledger.load_account("live").last_day == key(days[45])


def test_disabled_live_account_gets_no_ticket(project):
    """账户开关关着（不记账）的实盘账户，不应该再拿到一张可以照着下单的清单。

    实际：run-daily 把它标成「跳过」，却照旧把清单写进 tickets/，而且清单上的交易日早已过去。
    """
    market, days = project
    add_account("live", ledger.LIVE, days)
    assert run(days[34], ["--account", "live"]).exit_code == 0
    tickets = ledger.account_dir("live") / "tickets"
    assert tickets.exists(), "前提：正常情况下周五会出清单"
    shutil.rmtree(tickets)
    control.set_value("enabled", False, "暂停这个账户", account="live")
    result = run(days[40], ["--account", "live"])  # 一周之后
    assert "跳过 live" in result.output
    written = sorted(p.name for p in tickets.glob("*.csv")) if tickets.exists() else []
    assert written == [], f"被跳过的账户仍然写出了清单：{written}（今天是 {key(days[40])}）"


@pytest.mark.parametrize("damage", ["journal", "account.json"])
def test_one_broken_account_does_not_stop_the_others(project, damage):
    """一个账户的文件坏了，其余账户应当照常处理，坏的那个标为需要处理、退出码 1。

    实际：run_daily 在进入逐账户的循环之前就要读每个账户的配置时间线（data_universe），
    异常从那里直接抛出，所有账户都没有处理。
    """
    market, days = project
    add_account("other", ledger.PAPER, days)
    assert run(days[33]).exit_code == 0
    if damage == "journal":
        with open(ledger.journal_path("acct"), "a", encoding="utf-8") as handle:
            handle.write('{"kind": "day", "date": "2026-02-2')  # 写到一半断电
    else:
        (ledger.account_dir("acct") / "account.json").write_text("{", encoding="utf-8")
    result = run(days[35])
    assert ledger.load_account("other").last_day == key(days[35]), (
        f"other 没有被处理：{where(result.exception)}"
    )
    assert result.exit_code == 1


def test_master_off_leaves_a_line_in_the_log(project):
    """规格：总开关关掉后 run-daily 不做任何事，「只在日志里记一行」。实际只往终端打印，没有落盘。

    这一条取决于怎么读「日志」：经 scripts/run_daily.ps1 运行时，终端输出会被重定向到
    logs/daily/run_*.log，那一行确实在文件里；手工执行 quant run-daily 时什么都没留下。
    这里按「命令自己留痕」来断言。
    """
    market, days = project
    control.set_value("master.enabled", False, "测试")
    assert run(days[35]).exit_code == 0
    logs = Path(ledger.paths.logs_dir())
    others = [p for p in logs.rglob("*") if p.is_file() and p.name != "control_changes.jsonl"]
    assert others, "总开关关着的这次运行没有在 logs/ 下留下任何记录"


def test_signal_off_right_after_a_signal_day_keeps_the_positions(project):
    """「关掉量化、保留持仓」：周五收盘后（信号已出、委托挂着）把信号关掉。

    应当：持仓保持周五收盘时的样子。实际：周一照旧把周五的调仓做完，持仓变了。
    （tests/test_control.py 里的同名场景选在周一关开关，委托已经执行完，所以看不到这个问题。）
    """
    market, days = project
    friday = next(
        i for i in range(34, 110, 5)
        if run(days[i]).exit_code == 0 and ledger.load_account("acct").pending
        and ledger.read_journal("acct")[-1]["record"]["positions"]
    )  # fmt: skip
    held = ledger.read_journal("acct")[-1]["record"]["positions"]
    control.set_value("stages.signal", False, "关掉量化，保留持仓")
    assert run(days[friday + 3]).exit_code == 0
    after = ledger.read_journal("acct")[-1]["record"]["positions"]
    assert after == held, f"关掉信号之后持仓仍然变了：{held} → {after}"


def test_live_account_catches_up_after_the_master_switch_was_off(project):
    """实盘账户，总开关关了两周再打开。那两周系统没有运行，没有出过任何清单。

    应当：一次 run-daily 把漏掉的交易日补上（规格：「之后打开会把漏掉的交易日按顺序补上」）。
    实际：补到那两周里的第一个信号日就停住，要求为「过去的」每个交易日逐日确认无成交，
    每确认一天只前进一天，直到下一个过去的信号日把委托换掉，然后再来一轮。
    """
    market, days = project
    add_account("live", ledger.LIVE, days)
    assert run(days[31], ["--account", "live"]).exit_code == 0  # 周二，账户里没有委托
    control.set_value("master.enabled", False, "出门两周")
    assert run(days[41], ["--account", "live"]).exit_code == 0
    control.set_value("master.enabled", True, "回来了")
    result = run(days[45], ["--account", "live"])
    assert ledger.load_account("live").last_day == key(days[45]), result.output
    assert result.exit_code == 0


def test_an_account_with_a_bad_reconfigure_does_not_stop_the_others(project):
    """acct 被调成了一个撮合对象「构造得出来」但没法用的配置（见 test_r1_reconfigure）。

    应当：acct 标为需要处理，other 照常。实际：做清单时抛出的异常没有被接住，整个 run-daily 崩掉，
    排在后面的账户都没有处理，也没有日报。
    """
    from r1util import runner

    from quant.ops.cli import app

    market, days = project
    add_account("other", ledger.PAPER, days)
    assert run(days[34]).exit_code == 0  # 周五：两个账户都挂着委托
    changed = runner.invoke(
        app, ["account-reconfigure", "acct", "--set", "sim.price_band=abc", "--reason", "手滑"]
    )
    assert changed.exit_code == 0, "前提：这个值被接受了"
    result = run(days[35])
    assert ledger.load_account("other").last_day == key(days[35]), (
        f"other 没有被处理：{where(result.exception)}"
    )
    assert result.exit_code == 1


def test_validate_off_is_shown_in_the_report_even_on_a_clean_day(project):
    """规格：validate 关掉之后「日报顶部有醒目提示」。

    实际：只有当天恰好有校验错误被放过时才提示。数据正常的日子日报里看不出这道闸是关着的，
    关了忘记打开的话，要等到某天真的带着坏数据记了账才会知道。
    """
    market, days = project
    control.set_value("stages.validate", False, "测试")
    assert run(days[33]).exit_code == 0
    html = (ledger.paths.project_root() / "reports" / "acct" / "latest.html").read_text(
        encoding="utf-8"
    )
    assert "校验" in html and "关闭" in html
