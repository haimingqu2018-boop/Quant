"""第 8 轮 §1：分阶段记录。

要钉住的几件事：
- 三态（正常 / 要处理 / 没做）能区分开，特别是「按开关没做」和「做了但要人处理」；
- 崩在中途时，已经记下的阶段还在文件里（每记一步重写一次）；
- `--no-fetch` 与 `stages.fetch = false` 在事后能分开看；
- `logs/runs.jsonl` 的旧字段一个不动，只是多带一份同样的 stages；
- `quant daily-log` 的输出与退出码。
"""

from __future__ import annotations

import json

import pytest
from r1util import key, run, runner

from quant import control, paths
from quant.ops import stages
from quant.ops.cli import app

WANT_STAGES = ("fetch", "validate", "verify", "signal", "execution", "advance", "report", "alerts")


def record_map(payload: dict) -> dict:
    return {r["name"]: r for r in payload["stages"]}


def last_run() -> dict:
    return stages.read_run(stages.all_runs()[-1])


def stage_order(output: str) -> list[str]:
    """把 `quant daily-log` 打印的阶段按出现顺序抽出来（账户前缀 [acct] 要去掉才能比名字）。"""
    order = []
    for line in output.splitlines():
        text = line.removeprefix("  ").strip()
        if text.startswith("[acct] "):
            text = text[len("[acct] ") :]
        for name in WANT_STAGES:
            if text.startswith(f"{name} "):
                order.append(name)
                break
    return order


# ---------------------------------------------------------------- 记录器本身


def test_three_states_are_distinguishable(tmp_path):
    log = stages.StagesLog(command="run-daily", day="2026-11-23", root=tmp_path, stamp="t1")
    log.add("fetch", "ok", counts={"rows": 3})
    log.add("signal", "attention", account="acct", reason="风控挡住了清单")
    log.add("report", "not_run", account="acct", reason="stages.report 关着")
    log.finish(1)
    payload = stages.read_run(log.path)
    got = record_map(payload)
    assert [r["status"] for r in payload["stages"]] == ["ok", "attention", "not_run"]
    assert got["fetch"]["counts"] == {"rows": 3} and got["fetch"]["account"] == ""
    assert got["signal"]["account"] == "acct" and got["signal"]["reason"] == "风控挡住了清单"
    assert payload["exit"] == 1 and payload["date"] == "2026-11-23"
    assert payload["finished_at"] and payload["command"] == "run-daily"
    assert not list(tmp_path.glob("*.tmp"))  # 只用临时文件做原子替换，不留残骸


@pytest.mark.parametrize(
    ("name", "status", "message"),
    [
        ("data", "ok", "不认识的阶段"),
        ("fetch", "failed", "不认识的阶段状态"),
        ("fetch", "OK", "不认识的阶段状态"),
    ],
)
def test_unknown_names_are_refused(tmp_path, name, status, message):
    log = stages.StagesLog(root=tmp_path, stamp="t2")
    with pytest.raises(stages.StageError, match=message):
        log.add(name, status)


def test_memory_only_log_writes_nothing(tmp_path):
    """库调用（研究、单测）用 root=None：走同一条代码路径，但不在磁盘上留记录。"""
    log = stages.StagesLog(root=None, day="2026-11-23")
    log.add("fetch", "ok")
    assert log.path is None and log.root is None
    log.finish(0)
    assert list(tmp_path.iterdir()) == []
    assert [r.name for r in log.records] == ["fetch"]


def test_crash_mid_run_leaves_the_earlier_stages_on_disk(tmp_path):
    log = stages.StagesLog(root=tmp_path, day="2026-11-23", stamp="t3")
    log.add("fetch", "ok")
    log.add("validate", "attention", reason="有 error")
    with pytest.raises(RuntimeError, match="模拟流程中途崩掉"):
        raise RuntimeError("模拟流程中途崩掉")  # 真实情况是这里抛出后进程走了
    payload = stages.read_run(log.path)
    assert [r["name"] for r in payload["stages"]] == ["fetch", "validate"]
    assert payload["exit"] is None and payload["finished_at"] is None


def test_two_runs_in_the_same_second_do_not_overwrite(tmp_path):
    first = stages.StagesLog(root=tmp_path, day="2026-11-23", stamp="20261123_090000")
    second = stages.StagesLog(root=tmp_path, day="2026-11-23", stamp="20261123_090000")
    assert first.path != second.path
    first.add("fetch", "ok")
    second.add("fetch", "attention", reason="第二次")
    first.finish(0)
    second.finish(1)
    payloads = [stages.read_run(p) for p in stages.all_runs(tmp_path)]
    assert sorted(p["exit"] for p in payloads) == [0, 1]
    assert len(payloads) == 2


def test_seconds_use_the_started_clock(tmp_path):
    log = stages.StagesLog(root=None)
    log.add("fetch", "ok", started=log.clock())
    log.add("validate", "ok", seconds=12.5)
    got = {r.name: r for r in log.records}
    assert got["fetch"].seconds >= 0.0
    assert got["validate"].seconds == 12.5
    assert got["fetch"].to_dict()["seconds"] == round(got["fetch"].seconds, 3)


def test_text_lines_and_summarize_agree(tmp_path):
    log = stages.StagesLog(root=tmp_path, day="2026-11-23", stamp="t5")
    log.add("fetch", "not_run", reason="--no-fetch")
    log.add("signal", "attention", account="acct", reason="被风控挡住", counts={"lines": 1})
    log.finish(1)
    lines = log.text_lines()
    assert lines[0] == "fetch 没做（0.00s）：--no-fetch"
    assert "[acct] signal 要处理" in lines[1] and "lines=1" in lines[1]
    head = stages.summarize(log.path)
    assert head[0].startswith("2026-11-23 run-daily") and "退出码 1" in head[0]
    assert head[1:] == ["  " + line for line in lines]


def test_order_for_display_puts_problems_first():
    records = [
        {"name": "fetch", "status": "ok"},
        {"name": "advance", "status": "attention", "account": "b"},
        {"name": "report", "status": "not_run", "account": "a"},
        {"name": "signal", "status": "ok", "account": "a"},
    ]
    assert [r["status"] for r in stages.order_for_display(records)] == [
        "attention",
        "not_run",
        "ok",
        "ok",
    ]
    # 认不出的状态排到最后而不是把排序炸掉（老记录、手改的文件都可能碰上）
    assert stages.order_for_display([{"status": "别的"}]) == [{"status": "别的"}]


def test_runs_for_day_and_latest(tmp_path):
    for day, stamp in (("2026-11-23", "s1"), ("2026-11-24", "s2"), ("2026-11-24", "s3")):
        log = stages.StagesLog(root=tmp_path, day=day, stamp=stamp)
        log.add("fetch", "ok")
        log.finish(0)
    assert [p.name for p in stages.runs_for_day("2026-11-24", tmp_path)] == ["s2.json", "s3.json"]
    assert stages.runs_for_day("2026-11-25", tmp_path) == []
    assert stages.latest_run(tmp_path).name == "s3.json"
    assert stages.all_runs(tmp_path / "没有这个目录") == []
    assert stages.latest_run(tmp_path / "没有这个目录") is None


def test_stage_names_match_the_control_plane():
    assert set(stages.STATUS_TEXT) == set(stages.STATUSES)
    # control.toml 里能关的五个环节，阶段名必须一模一样（顺序按流程走，不必与配置一致）
    assert set(stages.SWITCH_STAGES) == set(control.STAGES)
    # validate / verify / alerts 有意不是开关（第 1 轮评审定的），但同样要报状态
    assert {"validate", "verify", "alerts"} == set(stages.STAGES) - set(stages.SWITCH_STAGES)


# ---------------------------------------------------------------- 每日流程接线


def test_run_daily_writes_one_stage_file_per_run(project):
    market, days = project
    result = run(days[34])
    assert result.exit_code in (0, 3), result.output
    runs = stages.all_runs()
    assert len(runs) == 1
    payload = stages.read_run(runs[0])
    names = [r["name"] for r in payload["stages"]]
    for want in WANT_STAGES:
        assert want in names, f"缺阶段 {want}：{names}"
    assert all(r["status"] in stages.STATUSES for r in payload["stages"])
    assert payload["exit"] == result.exit_code and payload["date"] == key(days[34])
    assert [a["account"] for a in payload["accounts"]] == ["acct"]
    got = record_map(payload)
    # 全局阶段不属于任何账户，账户阶段必须写明是哪个账户
    assert got["fetch"]["account"] == "" and got["validate"]["account"] == ""
    assert got["advance"]["account"] == "acct" and got["signal"]["account"] == "acct"
    json.dumps(payload, ensure_ascii=False)  # 整份都能序列化（不然 jsonl 那份写不出去）


def test_runs_jsonl_keeps_the_old_fields_and_mirrors_stages(project):
    market, days = project
    run(days[34])
    lines = (paths.logs_dir() / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[-1])
    assert {"time", "date", "exit", "fetch", "master", "accounts"} <= set(entry)
    assert entry["date"] == key(days[34]) and isinstance(entry["master"], bool)
    assert [a["account"] for a in entry["accounts"]] == ["acct"]
    payload = last_run()
    assert [s["name"] for s in entry["stages"]] == [r["name"] for r in payload["stages"]]
    assert [s["status"] for s in entry["stages"]] == [r["status"] for r in payload["stages"]]


def test_fetch_off_by_flag_and_by_switch_say_different_things(project, monkeypatch):
    """规格 §1 的核心：事后要能看出「命令行没要求联网」和「配置里把联网关了」。"""
    from quant.data import update
    from quant.paper import daily

    market, days = project
    # 联网这条路本身在 test_sources_offline.py 与探针里另有覆盖，测试里不打网络
    monkeypatch.setattr(daily.update, "update_all", lambda scope, fetch=True: update.UpdateReport())
    control.set_value("stages.fetch", False, "测试：关掉联网更新")
    runner.invoke(app, ["run-daily", "--date", key(days[34])], env={"COLUMNS": "400"})
    by_switch = record_map(last_run())["fetch"]
    assert by_switch["status"] == "not_run" and "stages.fetch" in by_switch["reason"]
    assert by_switch["counts"]["requested"] is True and by_switch["counts"]["switch"] is False

    control.set_value("stages.fetch", True, "测试：恢复")
    run(days[35])
    by_flag = record_map(last_run())["fetch"]
    assert by_flag["status"] == "not_run" and "--no-fetch" in by_flag["reason"]
    assert by_flag["counts"]["requested"] is False and by_flag["counts"]["switch"] is True


def test_fetch_attention_when_a_source_failed(project, monkeypatch):
    from quant.data import update
    from quant.paper import daily

    market, days = project
    report = update.UpdateReport()
    report.calendar = "日历更新失败：网络不通"
    monkeypatch.setattr(daily.update, "update_all", lambda scope, fetch=True: report)
    runner.invoke(app, ["run-daily", "--date", key(days[34])], env={"COLUMNS": "400"})
    got = record_map(last_run())["fetch"]
    assert got["status"] == "attention" and got["counts"]["failures"] == 1
    assert "日历" in got["reason"]


def test_report_switch_off_records_not_run_with_the_switch_name(project):
    market, days = project
    control.set_value("stages.report", False, "测试：不生成日报")
    run(days[34])
    got = record_map(last_run())
    assert got["report"]["status"] == "not_run"
    assert got["report"]["account"] == "acct" and "stages.report" in got["report"]["reason"]


def test_report_failure_does_not_take_the_account_down(project, monkeypatch):
    from quant.paper import daily

    market, days = project

    def boom(*args, **kwargs):
        raise ValueError("日报炸了")

    monkeypatch.setattr(daily.report, "build_report", boom)
    run(days[34])
    got = record_map(last_run())
    assert got["report"]["status"] == "attention" and "日报生成失败" in got["report"]["reason"]
    assert got["advance"]["status"] == "ok", "日报失败不该影响记账阶段的结论"


def test_advance_switch_off_records_not_run_for_that_account(project):
    market, days = project
    control.set_value("stages.advance", False, "测试：暂停记账")
    run(days[34])
    got = record_map(last_run())
    assert got["advance"]["status"] == "not_run" and got["advance"]["account"] == "acct"
    assert "stages.advance" in got["advance"]["reason"]
    assert got["execution"]["status"] == "ok", "模拟盘的执行阶段说的是开关状态，不是撮合结果"


def test_frozen_account_says_why_it_did_nothing(project):
    market, days = project
    control.set_value("master.enabled", False, "测试：关掉量化")
    run(days[34])
    got = record_map(last_run())
    assert got["signal"]["status"] == "not_run" and "冻结" in got["signal"]["reason"]
    assert got["verify"]["status"] == "ok", "冻结不免除回放核对"


def test_broken_account_is_recorded_instead_of_vanishing(project):
    market, days = project
    config = paths.accounts_dir() / "acct" / "account.json"
    assert config.exists()
    config.write_text("这不是合法的 JSON", encoding="utf-8")
    result = run(days[34])
    payload = last_run()
    got = record_map(payload)
    assert got["verify"]["status"] == "not_run" and got["verify"]["account"] == "acct"
    assert "读不出来" in got["verify"]["reason"]
    assert payload["exit"] == result.exit_code
    assert [a["account"] for a in payload["accounts"]] == ["acct"]


def test_alerts_stage_tallies_this_run(project, monkeypatch):
    from quant.ops import alerts
    from quant.paper import daily

    market, days = project
    monkeypatch.setattr(
        daily.validate,
        "validate",
        lambda *a, **k: [daily.validate.Problem("error", "510300.SH", "测试用的校验错误")],
    )
    result = run(days[34])
    state, broken = alerts.read_state()
    assert broken == 0
    assert [a.key for a in state] == [f"validate_error/510300.SH/{key(days[34])}"]
    got = record_map(last_run())
    assert got["validate"]["status"] == "attention" and got["validate"]["counts"]["error"] == 1
    assert got["alerts"]["status"] == "attention"
    assert got["alerts"]["counts"]["new"] == 1 and got["alerts"]["counts"]["error"] == 1
    assert got["advance"]["status"] == "not_run", "本账户有 error，按规则不该记账"
    assert result.exit_code == 1, result.output


# ---------------------------------------------------------------- quant daily-log


def test_daily_log_without_records_explains_itself(quant_home):
    result = runner.invoke(app, ["daily-log"], env={"COLUMNS": "400"})
    assert result.exit_code == 1
    assert "还没有任何阶段记录" in result.output


def test_daily_log_prints_stages_and_exit_code(project):
    market, days = project
    result = run(days[34])
    invoke = runner.invoke(app, ["daily-log"], env={"COLUMNS": "400"})
    assert "run-daily" in invoke.output and "fetch" in invoke.output
    assert any(word in invoke.output for word in ("正常", "要处理", "没做"))
    assert (invoke.exit_code == 0) == (result.exit_code == 0), invoke.output


def test_daily_log_puts_problems_first_when_the_run_failed(project, monkeypatch):
    from quant.paper import daily

    market, days = project
    monkeypatch.setattr(
        daily.validate,
        "validate",
        lambda *a, **k: [daily.validate.Problem("error", "159915.SZ", "测试")],
    )
    assert run(days[34]).exit_code == 1
    invoke = runner.invoke(app, ["daily-log"], env={"COLUMNS": "400"})
    assert invoke.exit_code == 1
    order = stage_order(invoke.output)
    # 出问题的阶段排在前面：要处理的 validate 早于没做的 fetch，fetch 又早于正常的 verify
    assert order[0] == "validate", invoke.output
    assert order.index("fetch") < order.index("verify"), order


def test_daily_log_can_filter_by_date_and_dump_json(project):
    market, days = project
    run(days[34])
    run(days[35])
    invoke = runner.invoke(app, ["daily-log", "--date", key(days[34])], env={"COLUMNS": "400"})
    assert invoke.output.count("run-daily") == 1
    as_json = runner.invoke(app, ["daily-log", "--date", key(days[34]), "--json"])
    assert as_json.exit_code == 0
    payload = json.loads(as_json.output[as_json.output.index("{") :])
    assert payload["date"] == key(days[34]) and payload["stages"]
