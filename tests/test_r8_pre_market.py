"""第 8 轮 §4：`quant pre-market`——盘前唯一要敲的那一条。

要钉住的四条规矩：

- **只读**：不改账面、不出清单、不写阶段记录，跑两遍与跑一遍看到的东西一样；
- **非交易日安静**：退出 0、只有一条结论，不制造日志与告警噪音；
- **该有而没有要说**：缺清单、缺成交、账户逾期未推进，都要退出 1 并给出下一步命令；
- **按开关没做的不算问题**：执行开关关着时没有清单是正常的（not_run），不能报成 attention。

调度脚本（scripts\\pre_market.ps1、register_task.ps1）的契约由最后一节钉住：
脚本没注册之前什么都不会自己跑，注册与否由使用者决定。
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from conftest import make_costs, make_universe
from r1util import PARAMS, SYMBOLS, key, run, runner

from quant import control, paths
from quant.ops import alerts, stages
from quant.ops.cli import app
from quant.paper import daily, ledger

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def pre(day, *extra: str):
    return runner.invoke(
        app, ["pre-market", "--date", f"{day:%Y-%m-%d}", *extra], env={"COLUMNS": "400"}
    )


def pre_json(day, *extra: str) -> tuple[dict, list[dict]]:
    """跑一次盘前检查，返回 (整体结论, 各项检查)。JSON 是给人写脚本判断用的，口径必须稳。"""
    result = pre(day, "--json", *extra)
    payload = json.loads(result.output[result.output.index("{") :])
    return payload, payload["checks"]


def by_name(rows: list[dict]) -> dict[str, dict]:
    return {row["check"]: row for row in rows}


def make_live(days) -> str:
    ledger.create_account(
        ledger.AccountConfig("live", ledger.LIVE, 20000.0, key(days[30]), dict(PARAMS)),
        make_universe(*SYMBOLS, t0=("518880.SH",)),
        make_costs(slippage_rate=0.0005),
    )
    return "live"


def account_check(rows: list[dict], name: str, part: str) -> dict:
    """取 "账户 <name> <part>" 那一条。part 留空取清单那条。"""
    wanted = f"账户 {name} {part}".strip()
    rows = [row for row in rows if row["check"] == wanted]
    assert rows, f"没有这一项检查：{wanted}；实际有 {[r['check'] for r in rows]}"
    return rows[0]


# ---------------------------------------------------------------- 交易日与噪音


def test_non_trading_day_is_quiet(project):
    """周六：一条结论、退出 0、不写告警。盘前检查每天 09:05 都跑，节假日不能留垃圾。"""
    market, days = project
    saturday = days[34] + pd.Timedelta(days=1)
    assert saturday.day_of_week == 5  # days[34] 是周五，加一天是真的周六
    result = pre(saturday.date())
    assert result.exit_code == 0, result.output
    assert "不是交易日" in result.output
    assert alerts.read_state()[0] == [] and not alerts.alerts_path().exists()


def test_calendar_gap_asks_a_human_and_records_why(project):
    """日历覆盖不到那一天时不能猜成"没事"：退出 1，并留下 calendar_unknown 告警。"""
    market, days = project
    far = (days[34] + pd.Timedelta(days=900)).date()
    assert pre(far).exit_code == 1, "不带 --json 也要按「要人处理」退出"
    payload, rows = pre_json(far)
    assert payload["needs_action"] is True
    assert by_name(rows)["交易日"]["status"] == "unknown"
    found = {a.key: a for a in alerts.list_alerts()}
    assert f"calendar_unknown/{far:%Y-%m-%d}" in found, list(found)
    assert found[f"calendar_unknown/{far:%Y-%m-%d}"].level == "error"


# ---------------------------------------------------------------- 未确认告警


def test_unacked_error_alert_needs_a_human(project):
    market, days = project
    alerts.raise_alert("error", "verify", "replay_mismatch/acct", "回放核对不一致", account="acct")
    alerts.raise_alert("warn", "fetch", "data_health/tdx", "来源不新鲜")
    assert pre(days[35]).exit_code == 1, "不带 --json 也要按「要人处理」退出"
    _, rows = pre_json(days[35])
    row = by_name(rows)["未确认告警"]
    assert row["status"] == "attention"
    assert "replay_mismatch/acct" in row["message"]
    assert "data_health/tdx" not in row["message"], "warn 不该出现在盘前的待处理里"


def test_acked_alerts_are_not_resurfaced(project):
    market, days = project
    alert, _ = alerts.raise_alert("error", "verify", "k", "已经处理完了")
    alerts.ack(alert.id, "已查明")
    result = pre(days[35])
    assert result.exit_code == 0, result.output
    assert "没有未确认的 error 告警" in result.output


# ---------------------------------------------------------------- 清单与成交


def test_paper_account_never_blames_a_missing_ticket(project):
    """模拟盘的执行发生在记账里，没有清单文件可等——把它报成问题就是每周一次的假警报。"""
    market, days = project
    run(days[34])
    payload, rows = pre_json(days[35])
    row = account_check(rows, "acct", "清单")
    assert row["status"] == "ok" and "模拟盘" in row["message"], row
    assert payload["needs_action"] is False
    assert "账户 acct 成交" not in by_name(rows), "模拟盘没有成交可等"


def test_live_execution_day_with_ticket_and_fills_is_quiet(project):
    market, days = project
    name = make_live(days)
    run(days[34], ["--account", name])
    ticket = daily.ticket_path(name, key(days[35]))
    assert ticket.exists(), "实盘账户在信号日应当留下执行日那天的清单"
    assert runner.invoke(app, ["fills-none", name, "--date", key(days[35])]).exit_code == 0
    payload, rows = pre_json(days[35])
    assert account_check(rows, name, "清单")["status"] == "ok"
    assert account_check(rows, name, "成交")["status"] == "ok"
    assert payload["needs_action"] is False, rows


def test_live_execution_day_without_ticket_says_what_to_do(project):
    market, days = project
    name = make_live(days)
    run(days[34], ["--account", name])
    daily.ticket_path(name, key(days[35])).unlink()  # 清单被误删/没落盘
    payload, rows = pre_json(days[35])
    row = account_check(rows, name, "清单")
    assert row["status"] == "attention" and "run-daily" in row["message"], row
    assert payload["needs_action"] is True
    assert "账户 live 成交" not in by_name(rows), "清单都没出，先查流程，别把人引去导入成交"


def test_execution_switch_off_explains_the_absent_ticket(project):
    """按开关的设定本来就不该有清单：not_run，退出 0，也不催导入成交。"""
    market, days = project
    name = make_live(days)
    control.set_value("stages.execution", False, "测试：关闭执行")
    run(days[34], ["--account", name])
    payload, rows = pre_json(days[35])
    row = account_check(rows, name, "清单")
    assert row["status"] == "not_run" and "执行开关" in row["message"], row
    assert "账户 live 成交" not in by_name(rows)
    assert payload["needs_action"] is False, rows


def test_missing_fills_then_fills_none_closes_it(project):
    """产生点与盘前的分工：缺成交由 run-daily 报警，盘前只说该跑哪条命令。"""
    market, days = project
    name = make_live(days)
    run(days[34], ["--account", name])
    payload, rows = pre_json(days[35])
    row = account_check(rows, name, "成交")
    assert row["status"] == "attention", row
    assert "fills-import" in row["message"] and "fills-none" in row["message"]
    assert payload["needs_action"] is True
    assert runner.invoke(app, ["fills-none", name, "--date", key(days[35])]).exit_code == 0
    payload, rows = pre_json(days[35])
    assert account_check(rows, name, "成交")["status"] == "ok"
    assert payload["needs_action"] is False, rows


def test_overdue_account_is_not_reported_as_healthy(project):
    """执行日已经过去而账户还停在原地：不写这一条，盘前看到的"一切正常"是假的。"""
    market, days = project
    run(days[34])
    # days[34] 是周五 2026-02-20，执行日是下周一 2026-02-23；+4 天才是"执行日已过"的周二
    tuesday = (days[34] + pd.Timedelta(days=4)).date()
    payload, rows = pre_json(tuesday)
    row = account_check(rows, "acct", "清单")
    assert row["status"] == "attention" and "账户停在" in row["message"], row
    assert payload["needs_action"] is True


def test_day_after_a_non_signal_day_needs_nothing(project):
    """周四不是信号日（weekly-5）：第二天没有清单要等，也不该让人去跑流程。"""
    market, days = project
    run(days[33])
    payload, rows = pre_json(days[34])
    row = account_check(rows, "acct", "清单")
    assert row["status"] == "ok" and "不是信号日" in row["message"], row
    assert payload["needs_action"] is False


def test_fresh_account_says_it_started_nothing(project):
    market, days = project
    payload, rows = pre_json(days[34])
    assert account_check(rows, "acct", "")["status"] == "ok"
    assert "还没有处理过交易日" in account_check(rows, "acct", "")["message"]


# ---------------------------------------------------------------- 只读承诺


def test_pre_market_touches_nothing_but_its_own_answer(project):
    """跑两遍与跑一遍必须看到一样的东西：账面、清单、阶段记录、控制面都不许动。"""
    market, days = project
    name = make_live(days)
    run(days[34])
    run(days[34], ["--account", name])
    journals = {n: ledger.journal_path(n).read_bytes() for n in ledger.list_accounts()}
    tickets = sorted(
        str(p.relative_to(paths.project_root()))
        for p in (paths.data_dir() / "accounts").glob("*/tickets/*")
    )
    runs = [p.name for p in stages.all_runs()]
    # 控制面文件可能本来就没有（这个 fixture 不预置）：用 None 代表"没有"，
    # 跑了盘前检查却凭空多出/改掉它，一样要判失败
    control_file = paths.config_dir() / "control.toml"
    control_bytes = control_file.read_bytes() if control_file.exists() else None
    first = pre(days[35])
    second = pre(days[35])
    assert first.output == second.output, "同样的输入要给出同样的答案，第二遍不许改状态"
    for n, blob in journals.items():
        assert ledger.journal_path(n).read_bytes() == blob, f"{n} 的账面被改了"
    assert (
        sorted(
            str(p.relative_to(paths.project_root()))
            for p in (paths.data_dir() / "accounts").glob("*/tickets/*")
        )
        == tickets
    )
    assert [p.name for p in stages.all_runs()] == runs, "盘前检查不写阶段记录"
    assert (control_file.read_bytes() if control_file.exists() else None) == control_bytes
    assert first.exit_code == second.exit_code == 1, (first.output, second.output)


def test_broken_control_file_stops_at_that_answer(project):
    market, days = project
    (paths.config_dir() / "control.toml").write_text("[[这不是 TOML", encoding="utf-8")
    payload, rows = pre_json(days[35])
    assert by_name(rows)["控制面"]["status"] == "attention"
    assert payload["needs_action"] is True
    assert len(rows) == 3, "控制面读不出来时后面就不该硬编下去"


# ---------------------------------------------------------------- JSON 口径


def test_json_rows_have_a_stable_shape(project):
    market, days = project
    run(days[34])
    payload, rows = pre_json(days[35])
    assert set(payload) == {"checks", "needs_action"}
    assert all(set(row) == {"check", "status", "message"} for row in rows)
    assert {"交易日", "未确认告警"} <= {row["check"] for row in rows}
    assert all(row["status"] in ("ok", "attention", "not_run", "unknown") for row in rows)
    text = pre(days[35])
    assert (text.exit_code == 1) == payload["needs_action"], (text.output, payload)
    assert "·" in text.output and "!" not in text.output, "全过时不该出现待处理的标记"


# ---------------------------------------------------------------- 调度脚本契约


@pytest.mark.parametrize("name", ["pre_market.ps1", "register_task.ps1", "run_daily.ps1"])
def test_scripts_stay_ascii_only(name):
    """Windows PowerShell 5.1 读无 BOM 的 UTF-8 会错码，脚本里混中文就等于自己造 bug。"""
    raw = (SCRIPTS / name).read_bytes()
    bad = sorted({b for b in raw if b > 0x7F})
    assert not bad, f"{name} 有非 ASCII 字节：{[hex(b) for b in bad][:5]}"


def test_register_script_has_two_phases_and_fixed_names():
    text = (SCRIPTS / "register_task.ps1").read_text(encoding="utf-8")
    for want in (
        '"pre", "post", "both"',
        "QuantDailyPre",
        "QuantDailyPost",
        "pre_market.ps1",
        "run_daily.ps1",
    ):
        assert want in text, want
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "Unregister-ScheduledTask" not in code, (
        "注册脚本不许动它没创建的任务（含老的 QuantDaily）"
    )
    assert "Register-ScheduledTask" in code
    # 既有口径不破：老脚本用 -Time 改盘后时间，手册第 1 节也是这么写的
    assert '[string]$Time = "18:30"' in code and '[string]$PreTime = "09:05"' in code
    # 8 轮尾批（54723e5）定的兼容口径：**不带 -Phase 仍然是老的单任务 QuantDaily**——
    # 机器上已经注册着的那个任务就靠这三件事（名字 QuantDaily、脚本 run_daily.ps1、默认 18:30）维持不变，
    # 注册脚本不许在一次无参数的重跑里把它换成两个新任务。两个新任务必须显式 -Phase both/pre/post。
    # （这一条原来写的是 `$Phase = "both"`，与尾批之后的脚本正好相反，从那次提交起就一直红。）
    assert '[string]$Phase = ""' in code, "不带参数必须还是老的 QuantDaily，不能悄悄改注册两个任务"
    assert '"", "pre", "post", "both"' in code, "ValidateSet 要接受空串，否则无参数写法直接报错"
    assert 'if ($Phase -eq "") {' in code, "要有显式的空串分支"
    assert '{ "QuantDaily" }' in code and '-ScriptFile "run_daily.ps1"' in code, (
        "空串分支的内容就是老的那份：任务名 QuantDaily、跑 run_daily.ps1"
    )


def test_pre_market_script_only_calls_the_read_only_command():
    text = (SCRIPTS / "pre_market.ps1").read_text(encoding="utf-8")
    assert "pre-market" in text
    assert "run-daily" not in text, "盘前脚本不能顺手把流程跑起来"
    assert "Register-ScheduledTask" not in text, "调度由 register_task.ps1 负责"
    assert "from quant.data import calendar" in text, "是不是交易日要用项目自己的日历"
    # 日志规则：非交易日不留 pre_*.log，只追加一行时间戳
    assert "pre_last.txt" in text and "pre_$stamp.log" in text
