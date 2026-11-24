"""第 10 轮遗留 #4：`quant pre-market` 现在要说得出"上一次运行有没有跑完"。

第 9 轮把这条写进了「已知的限制」：半程运行只有 `daily-log` 说得出，盘前检查**一次都不读阶段记录**
（当时对着源码核实：`commands_observability.py` 的 `pre_market` 里没有一处 `stages.` 调用）。
问题是人的习惯是盘前敲 `pre-market`，不是 `daily-log`——于是"账已经记上去了、日报和告警那几步没跑"
这种状态在盘前看到的就是"一切正常"。本轮补上这一步，判据用退出码：`exit` 是 `None` 就是崩在半路，
正常退出一定会写退出码。

钉住的五件事：

- 崩在半路 → attention、点名缺哪几个阶段、把退出码顶到 1（用同一个账户前后对照证明是这一步顶的）；
- 正常跑完（退出码 0）→ ok，且不改变整体退出码；
- 一份记录都还没有（升级前的运行不留记录）→ not_run，**不催**（第 8 轮定的口径：按设定没做 ≠ 要人处理）；
- 记录读不出来 → attention，但绝不把整条盘前检查崩掉，也不谎报"跑完了"；
- 非交易日仍然只有"交易日"那一句、退出 0——新加的这一步不许在周末制造噪音（第 8 轮 §4 的硬规矩）。
"""

from __future__ import annotations

import json

from r1util import runner  # tests/ 里的 CliRunner，与 test_r8_pre_market 同一个

from quant.ops import stages
from quant.ops.cli import app

RECORDED = (("fetch", "ok"), ("validate", "ok"), ("verify", "ok"), ("advance", "ok"))


def pre(day, *extra: str):
    return runner.invoke(
        app, ["pre-market", "--date", f"{day:%Y-%m-%d}", *extra], env={"COLUMNS": "400"}
    )


def pre_rows(day, *extra: str) -> tuple[dict, dict[str, dict]]:
    result = pre(day, "--json", *extra)
    payload = json.loads(result.output[result.output.index("{") :])
    return payload, {row["check"]: row for row in payload["checks"]}


def write_run(day, *, exit_code: int | None, recorded=RECORDED):
    """落一份阶段记录，返回文件路径。`exit_code=None` 就是"崩在半路、没来得及写退出码"。"""
    log = stages.StagesLog(day=day)
    for name, status in recorded:
        log.add(name, status)
    if exit_code is not None:
        log.finish(exit_code)
    return log.path


def test_一份记录都没有时不催_升级前的运行不留这份记录(project) -> None:
    _, days = project
    _, rows = pre_rows(days[35])
    assert "上次运行" in rows, rows.keys()
    assert rows["上次运行"]["status"] == "not_run", rows["上次运行"]
    assert "run-daily" in rows["上次运行"]["message"]


def test_崩在半路的那次要点名缺哪几步并把退出码顶到1(project) -> None:
    _, days = project
    # 先取一次"跑完了"的基线：后面那个退出码 1 才能归功于这一步，而不是别的检查
    write_run(days[34], exit_code=0)
    _, rows = pre_rows(days[35])
    assert rows["上次运行"]["status"] == "ok", rows["上次运行"]
    基线 = pre(days[35]).exit_code

    path = write_run(days[35], exit_code=None, recorded=(("fetch", "ok"), ("validate", "ok")))
    _, rows = pre_rows(days[35])
    row = rows["上次运行"]
    assert row["status"] == "attention", row
    assert "没跑完" in row["message"] and "退出码没写" in row["message"], row
    # 缺的是记账与它之后的几步：`unrecorded()` 只在退出码没写时才报
    for name in ("advance", "signal", "execution", "report", "alerts"):
        assert name in row["message"], f"没点名 {name}：{row['message']}"
    assert "daily-log" in row["message"], "要给出下一步该敲什么"
    assert path.name in row["message"], f"要说清是哪一份记录：{row['message']}"
    assert pre(days[35]).exit_code == 1, "半程运行必须让盘前退 1"
    assert 基线 == 0, f"基线本来就该是 0，否则这组对照证明不了什么：{基线}"


def test_退出码非0的那次也要报但文案指向daily_log(project) -> None:
    _, days = project
    write_run(days[34], exit_code=1, recorded=(("fetch", "attention"),))
    _, rows = pre_rows(days[35])
    row = rows["上次运行"]
    assert row["status"] == "attention", row
    assert "退出码 1" in row["message"] and "daily-log" in row["message"], row


def test_记录读不出来时不崩也不谎报跑完(project) -> None:
    _, days = project
    path = write_run(days[34], exit_code=0)
    path.write_text("{ 半截", encoding="utf-8")  # 外部改坏：原子替换不会自己写出这种文件
    result = pre(days[35])
    assert result.exit_code == 1, result.output
    _, rows = pre_rows(days[35])
    row = rows["上次运行"]
    assert row["status"] == "attention", row
    assert "读不出来" in row["message"], row
    assert "跑完了" not in row["message"], row


def test_非交易日仍然只有交易日那一句(project) -> None:
    _, days = project
    write_run(days[34], exit_code=None, recorded=(("fetch", "ok"),))
    saturday = days[0].to_pydatetime().date()
    from datetime import timedelta

    while saturday.weekday() != 5:
        saturday = saturday + timedelta(days=1)
    payload, rows = pre_rows(saturday)
    assert list(rows) == ["交易日"], f"周末不该多出别的检查：{list(rows)}"
    assert payload["needs_action"] is False
    assert pre(saturday).exit_code == 0
