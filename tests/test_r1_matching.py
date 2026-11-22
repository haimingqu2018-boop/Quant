"""开关与撮合规则的交界：顺延的委托、记录里的说明、规则文档、日报。"""

from __future__ import annotations

from pathlib import Path

from r1util import account, key, run, runner

from quant.ops.cli import app
from quant.paper import ledger

OFF = {"signal": False, "execution": False}


def test_order_does_not_survive_weeks_of_pause_and_then_execute(quant_home):
    """周五出了委托；之后信号和执行都关掉三周（「关掉量化、保留持仓」的唯一办法，见 test_r1_flow）；
    再把执行打开（信号仍然关着）。

    应当：三周前按当时的总资产和收盘价算出来的委托已经过期，不再执行。撮合规则第 4 节的前提是
    「下一个信号日到来时，旧委托被新信号取代」，一笔委托最多活一个调仓周期。
    实际：信号关着的时候没有任何东西会取代它，执行一打开就按三周前的数量成交。
    """
    market, days = account()
    ledger.advance("acct", days[34], market)
    created = {o.created for o in ledger.load_account("acct").pending}
    assert created == {key(days[34])}
    ledger.advance("acct", days[49], market, controls=OFF)
    ledger.advance("acct", days[50], market, controls={"signal": False, "execution": True})
    fills = ledger.read_journal("acct")[-1]["record"]["fills"]
    assert fills == [], f"{key(days[50])} 执行了 {key(days[34])} 生成的委托：{fills}"


def test_record_does_not_call_an_order_deferred_when_it_was_replaced(quant_home):
    """执行开关关着的信号日：旧委托在记录里写「顺延」，同一天的新信号却已经把它取代了。

    记录里的说明应当与账户状态一致（写「被新信号取代」或不写）。
    """
    market, days = account()
    ledger.advance("acct", days[34], market)
    ledger.advance("acct", days[39], market, controls={"signal": True, "execution": False})
    entry = ledger.read_journal("acct")[-1]
    assert entry["record"]["orders"], "前提：这一天是信号日，出了新委托"
    still_pending = {(o["symbol"], o["side"], o["created"]) for o in entry["state"]["pending"]}
    old = {
        (o["symbol"], o["side"]) for o in entry["state"]["pending"] if o["created"] < entry["date"]
    }
    wrong = [
        r for r in entry["record"]["rejected"]
        if "顺延" in r["reason"] and (r["symbol"], r["side"]) not in old
    ]  # fmt: skip
    assert not wrong, f"记录说顺延，实际挂着的是 {sorted(still_pending)}：{wrong}"


def test_rules_document_describes_the_switches():
    """docs/撮合规则.md 自称是「一个交易日怎么算」的唯一权威说明。

    这一轮给 Simulator.step 加了「执行开关关着时跳过第 6、7 步」「信号开关关着时跳过第 9 步、旧委托不被取代」，
    文档一个字没改；第 5 节里的「总开关」指的还是 config/risk.toml 的 trading_enabled，
    而现在 config/control.toml 里又有一个也叫「总开关」的 master.enabled。
    """
    text = (Path(__file__).resolve().parents[1] / "docs" / "撮合规则.md").read_text(
        encoding="utf-8"
    )
    assert "执行开关" in text or "control.toml" in text


def test_report_header_names_the_frequency_after_reconfigure(project):
    """account-reconfigure --frequency daily 之后，日报抬头应当写「每日调仓」。实际写的是「每月调仓」。"""
    market, days = project
    assert run(days[33]).exit_code == 0
    changed = runner.invoke(
        app, ["account-reconfigure", "acct", "--frequency", "daily", "--reason", "改成每日"]
    )
    assert changed.exit_code == 0, changed.output
    assert run(days[36]).exit_code == 0
    html = (ledger.paths.project_root() / "reports" / "acct" / "latest.html").read_text(
        encoding="utf-8"
    )
    assert "每月调仓" not in html
