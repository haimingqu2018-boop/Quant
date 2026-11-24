"""第 9 轮：崩溃与中断。

这一文件只问一个问题：**进程在流程中间死掉之后，账面会不会算错、会不会重记、第二天重跑能不能接上。**
实现上的落盘方式决定了期望是什么（对着源码核实过）：

- 每天一条日志，`record` / `state` / `inputs` / `controls` 全在同一行里，写完 `flush` + `os.fsync`
  （`ledger.append_journal`）。所以"崩在记账中途"只可能是"某几天已经整行落盘、剩下的没有"，
  不存在半天的账。
- 阶段记录每记一个阶段就临时文件 + `os.replace` 原子替换（`stages.StagesLog._flush`），
  所以崩掉的那次文件在，但 `finished_at` / `exit` 是空——这是"这次没跑完"的证据，不是脏数据。
- 崩溃用 `faults.Crash`，它继承 **BaseException**：业务代码里满是 `except Exception`
  （"一个账户出错只停它自己"、"日报生成失败不该把流程带走"），注入的崩溃如果继承 Exception
  就会被这些兜底吃掉，测试看到的"命令正常返回"是假绿。所以这里的写法是 `pytest.raises(faults.Crash)`。
- 注入都是一次性的（崩一次自动解除），因为用例接下来要模拟"重启之后再跑一遍"。
"""

from __future__ import annotations

import json

import faults
import pytest
import r1util
from conftest import make_costs, make_universe
from r1util import SYMBOLS, key, run, runner

from quant import control
from quant.ops import alerts, report, stages
from quant.ops.cli import app
from quant.paper import ledger

NEW_DAYS = 5  # days[30] 建账，跑到 days[34] 共 5 个交易日


def add_account(name: str, days, mode: str = ledger.PAPER) -> None:
    ledger.create_account(
        ledger.AccountConfig(name, mode, 20000.0, key(days[30]), dict(r1util.PARAMS)),
        make_universe(*SYMBOLS, t0=("518880.SH",)),
        make_costs(slippage_rate=0.0005),
    )


def stage_names() -> list[str]:
    path = stages.latest_run()
    if path is None:
        return []
    return [r["name"] for r in stages.read_run(path)["stages"]]


def crashed_run(path) -> dict:
    """崩掉那次的阶段记录：`finished_at` 与 `exit` 必须还是空，否则记录就是在谎报。"""
    payload = stages.read_run(path)
    assert payload["finished_at"] is None, payload
    assert payload["exit"] is None, payload
    return payload


def crash_under(day, extra=()):
    """跑一次命令，期望它被注入的崩溃打断（`Crash` 继承 BaseException，不会被业务兜底吃掉）。"""
    with pytest.raises(faults.Crash):
        run(day, extra)


# ---------------------------------------------------------------- 阶段之间崩


def test_崩在fetch之后_账户一个字没动(project, monkeypatch):
    market, days = project
    hits = faults.crash_after_stage(monkeypatch, "fetch")
    crash_under(days[34])
    assert hits == ["fetch"]
    assert faults.journal_dates("acct") == [], "fetch 之后崩掉不该动过账面"
    assert [r["name"] for r in crashed_run(stages.latest_run())["stages"]] == ["fetch"]
    assert run(days[34]).exit_code == 0
    assert faults.journal_dates("acct") == [key(d) for d in days[30:35]]
    assert ledger.verify("acct", market) == []


def test_崩在validate之后_账户一个字没动(project, monkeypatch):
    market, days = project
    hits = faults.crash_after_stage(monkeypatch, "validate")
    crash_under(days[34])
    assert hits == ["validate"], "注入没命中就等于没测（规格 §9.7）"
    assert faults.journal_dates("acct") == []
    assert stage_names() == ["fetch", "validate"]
    assert run(days[34]).exit_code == 0
    assert ledger.verify("acct", market) == []


def test_崩在verify之后_记账一行都还没写(project, monkeypatch):
    """核对已经记完一条，advance 还没开始——这时账面必须停在原处，重跑从头记。"""
    market, days = project
    hits = faults.crash_after_stage(monkeypatch, "verify")
    crash_under(days[34])
    assert hits == ["verify"]
    assert faults.journal_dates("acct") == []
    assert "advance" not in stage_names()
    assert run(days[34]).exit_code == 0
    assert ledger.load_account("acct").last_day == key(days[34])


def test_崩在report之后_账面与日报都已落盘(project, monkeypatch):
    market, days = project
    hits = faults.crash_after_stage(monkeypatch, "report")
    crash_under(days[34])
    assert hits == ["report"], "注入没命中就等于没测（规格 §9.7）"
    assert len(faults.journal_dates("acct")) == NEW_DAYS
    latest = report.reports_dir("acct") / "latest.html"
    assert latest.read_text(encoding="utf-8").rstrip().endswith("</html>")
    assert run(days[34]).exit_code == 0
    assert len(faults.journal_dates("acct")) == NEW_DAYS, "重跑把已经记过的日子又记了一遍"


def test_崩在alerts环节之后_日报已经写完(project, monkeypatch):
    """alerts 是最后一个阶段：死在这里只是少了一条汇总，前面的账和日报都不该受影响。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    latest = report.reports_dir("acct") / "latest.html"
    before = latest.read_text(encoding="utf-8")
    hits = faults.crash_after_stage(monkeypatch, "alerts")
    crash_under(days[35])
    assert hits == ["alerts"], "注入没命中就等于没测（规格 §9.7）"
    after = latest.read_text(encoding="utf-8")
    assert after != before, "崩之前日报没换成新的一天，这条注入等于没生效"
    assert after.rstrip().endswith("</html>")
    assert len(faults.journal_dates("acct")) == NEW_DAYS + 1
    assert run(days[35]).exit_code == 0
    assert ledger.verify("acct", market) == []


# ---------------------------------------------------------------- 记账中途崩


def test_崩在记账中途_已落盘的日子不重记(project, monkeypatch):
    market, days = project
    written = faults.crash_after_journal_writes(monkeypatch, times=3)
    crash_under(days[34])
    assert [w["date"] for w in written] == [key(d) for d in days[30:33]], written
    assert faults.journal_dates("acct") == [key(d) for d in days[30:33]]
    assert run(days[34]).exit_code == 0
    dates = faults.journal_dates("acct")
    assert dates == [key(d) for d in days[30:35]], dates
    assert len(set(dates)) == len(dates), "同一天记了两遍"
    assert ledger.verify("acct", market) == []


def test_一条都没落盘就崩_等于这些天没发生过(project, monkeypatch):
    market, days = project
    written = faults.crash_before_journal_writes(monkeypatch)
    crash_under(days[34])
    assert written == []
    assert faults.journal_dates("acct") == []
    assert ledger.load_account("acct").last_day is None
    assert run(days[34]).exit_code == 0
    assert len(faults.journal_dates("acct")) == NEW_DAYS


def test_journal写了但advance的阶段记录没写_daily_log要说清缺哪几步(project, monkeypatch):
    """规格 §4 表第 4 行：记账写到一半崩，`journal` 已经有几天、`advance` 那条阶段记录却没有。

    账面这一侧上一组用例已经钉过（不重不漏）；这里钉的是**看的人能不能一眼看出这次没跑完**。
    只把记过的那几步列出来是不够的——崩掉的那次往往正是在 `advance` 里少写了什么，
    要人自己数"咦怎么没有 advance"就是把证据留了一半。
    """
    market, days = project
    written = faults.crash_after_journal_writes(monkeypatch, times=2)
    crash_under(days[34])
    assert [w["date"] for w in written] == [key(d) for d in days[30:32]], (
        f"注入没命中就等于没测（规格 §9.7）：{written}"
    )
    assert faults.journal_dates("acct") == [key(d) for d in days[30:32]]
    记过 = [r["name"] for r in crashed_run(stages.latest_run())["stages"]]
    assert "advance" not in 记过, 记过

    result = runner.invoke(app, ["daily-log"], env={"COLUMNS": "400"})
    assert "没跑完" in result.output, result.output
    缺 = result.output.split("缺的阶段记录：")[1].split("\n")[0]
    for name in ("advance", "signal", "execution", "report", "alerts"):
        assert name in 缺, f"缺的阶段里没列出 {name}：{缺}｜完整输出：{result.output}"
    for name in 记过:
        assert name not in 缺, f"已经记过的阶段被一起算成缺的了：{缺}｜{result.output}"

    assert run(days[34]).exit_code == 0
    assert faults.journal_dates("acct") == [key(d) for d in days[30:35]], (
        "补跑把已经记过的日子又记了一遍"
    )
    assert ledger.verify("acct", market) == []  # fmt: skip


def test_正常跑完的那次不该被报成缺阶段(project):
    """`unrecorded` 只在退出码没写的时候报缺。正常退出的运行里后面几步本来就轮不到
    （开关关着、不是信号日、账户已追平），把它们列成"缺"是谎报。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    done = stages.read_run(stages.latest_run())
    assert done["exit"] == 0 and stages.unrecorded(done) == []
    result = runner.invoke(app, ["daily-log"], env={"COLUMNS": "400"})
    assert "没跑完" not in result.output, result.output


def test_崩在半程时账户状态从最后一行日志读出(project, monkeypatch):
    """`load_account` 只认日志最后一行的 state，所以"崩在哪一行"不影响读出来的账面。"""
    market, days = project
    written = faults.crash_after_journal_writes(monkeypatch, times=2)
    crash_under(days[34])
    assert [w["date"] for w in written] == [key(d) for d in days[30:32]], (
        f"注入没命中就等于没测（规格 §9.7）：{written}"
    )
    account = ledger.load_account("acct")
    assert account.last_day == key(days[31])
    entry = ledger.read_journal("acct")[-1]
    assert entry["state"]["last_day"] == key(days[31])
    assert account.cash == pytest.approx(entry["state"]["cash"])
    assert ledger.verify("acct", market) == [], "崩过一半之后核对就该报不出不一致"


# ---------------------------------------------------------------- 清单


def test_清单已写盘后崩_重跑不重复写清单也不重复挂单(project, monkeypatch):
    market, days = project
    add_account("live", days, ledger.LIVE)
    first = run(days[34], ["--account", "live"])
    assert first.exit_code in (0, 1), first.output
    tickets = sorted((ledger.account_dir("live") / "tickets").glob("*.csv"))
    assert tickets, "信号日的清单要真的写出来才谈得上重复"
    content = tickets[0].read_text(encoding="utf-8")
    pending = len(ledger.load_account("live").pending)
    hits = faults.crash_after_stage(monkeypatch, "signal")
    crash_under(days[34], ["--account", "live"])
    assert hits == ["signal"], "注入没命中就等于没测（规格 §9.7）"
    assert run(days[34], ["--account", "live"]).exit_code in (0, 1)
    again = sorted((ledger.account_dir("live") / "tickets").glob("*.csv"))
    assert [p.name for p in again] == [p.name for p in tickets], "多出一张清单文件"
    assert again[0].read_text(encoding="utf-8") == content, "清单被追加成两份"
    assert len(ledger.load_account("live").pending) == pending


def test_清单写好之前崩_重跑把清单补出来(project, monkeypatch):
    """清单在 advance 之后才生成：崩在记账那条阶段记录上，清单文件还不该存在，补跑要补出来。"""
    market, days = project
    add_account("live", days, ledger.LIVE)
    hits = faults.crash_after_stage(monkeypatch, "advance")
    crash_under(days[34], ["--account", "live"])
    assert hits == ["advance"], "注入没命中就等于没测（规格 §9.7）"
    assert not list((ledger.account_dir("live") / "tickets").glob("*.csv"))
    assert run(days[34], ["--account", "live"]).exit_code in (0, 1)
    assert list((ledger.account_dir("live") / "tickets").glob("*.csv")), "补跑没把清单补出来"


# ---------------------------------------------------------------- 日志被写坏


def test_日志最后一行只有半条_读取报错且不推进账户(project):
    market, days = project
    assert run(days[32]).exit_code == 0
    target = ledger.journal_path("acct")
    good = target.read_text(encoding="utf-8").splitlines()
    path = faults.truncate_journal_last_line("acct")
    with pytest.raises(ledger.LedgerError) as exc:
        ledger.read_journal("acct")
    assert "不完整" in str(exc.value) and path in str(exc.value)
    result = run(days[34])
    assert result.exit_code == 1, result.output
    assert "不完整" in result.output, result.output
    assert faults.journal_line_count("acct") == len(good), "报错的那次往坏日志里又追加了行"
    # 把那半行去掉之后能照常接上：说明那次只是拒绝，没有把账搞坏
    lines = target.read_text(encoding="utf-8").splitlines()
    target.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    assert run(days[34]).exit_code == 0
    assert faults.journal_dates("acct") == [key(d) for d in days[30:35]]


def test_中间某行损坏_报出是哪一行(project):
    market, days = project
    assert run(days[32]).exit_code == 0
    target = ledger.journal_path("acct")
    before = len(target.read_text(encoding="utf-8").splitlines())
    path = faults.corrupt_journal_middle_line("acct", index=0)
    with pytest.raises(ledger.LedgerError) as exc:
        ledger.read_journal("acct")
    assert "第 1 行损坏" in str(exc.value), exc.value
    assert path in str(exc.value)
    assert run(days[34]).exit_code == 1
    assert len(target.read_text(encoding="utf-8").splitlines()) == before


def test_外部追加的半行垃圾_报的是最后一行不完整(project):
    market, days = project
    assert run(days[32]).exit_code == 0
    path = faults.append_garbage_tail("acct")
    with pytest.raises(ledger.LedgerError) as exc:
        ledger.read_journal("acct")
    assert "不完整" in str(exc.value) and path in str(exc.value)
    assert run(days[34]).exit_code == 1


def test_空日志文件当成还没记过账(project):
    market, days = project
    target = ledger.journal_path("acct")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("", encoding="utf-8")
    assert ledger.read_journal("acct") == []
    assert run(days[30]).exit_code == 0
    assert faults.journal_dates("acct") == [key(days[30])]


# ---------------------------------------------------------------- 锁


def test_残留锁被清掉时要说清是哪把(project, monkeypatch):
    """清掉残留锁本身是对的（不然一次崩溃之后这个账户永远走不动），但"悄悄清掉"会让人以为
    没人动过——上一次运行是怎么死的值得看一眼，所以要留一条 warn 告警写明是哪把锁。"""
    market, days = project
    alerts.alerts_path().unlink(missing_ok=True)
    lock = faults.write_stale_lock("acct", older_than_hours=2)
    assert run(days[34]).exit_code == 0
    assert not lock.exists()
    rows = [r for r in alerts.read_lines() if str(r["key"]).startswith("lock_stolen/acct")]
    assert len(rows) == 1, rows
    assert rows[0]["level"] == "warn"
    assert "acct" in rows[0]["title"]
    assert "小时" in rows[0]["body"], rows[0]
    assert str(lock) in rows[0]["body"], rows[0]


def test_残留锁没到一小时的仍然挡住(project):
    """一小时内不算残留：计划任务和自己手动跑的撞在一起是最常见的情况，不能抢。"""
    market, days = project
    lock = ledger.account_dir("acct") / ".lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("99999 2026-01-01T00:00:00", encoding="utf-8")
    result = run(days[34])
    assert result.exit_code == 1, result.output
    assert "正被另一个进程处理" in result.output, result.output
    assert lock.exists(), "锁还在被别人用时不该删掉它"
    assert faults.journal_dates("acct") == []


def test_进程里已经持锁时第二次执行明确退出(project):
    market, days = project
    with ledger.account_lock("acct"):
        result = run(days[34])
    assert result.exit_code == 1, result.output
    assert "正被另一个进程处理" in result.output
    assert faults.journal_dates("acct") == []
    assert run(days[34]).exit_code == 0
    assert len(faults.journal_dates("acct")) == NEW_DAYS


# ---------------------------------------------------------------- 日报


def test_日报写到一半崩_已有的latest不被截断(project, monkeypatch):
    """latest.html 是人第二天双击打开的那一份：写坏半份比不写更糟，因为看不出来是半份。
    所以它必须先在临时文件里写完整再原子替换。"""
    market, days = project
    assert run(days[32]).exit_code == 0
    folder = report.reports_dir("acct")
    latest = folder / "latest.html"
    before = latest.read_text(encoding="utf-8")
    assert before.rstrip().endswith("</html>")

    hit = faults.die_mid_write(monkeypatch, "latest.html", chars=200)
    crash_under(days[34])
    assert hit, "注入没命中日报的写入，这条用例等于没测"
    assert latest.read_text(encoding="utf-8") == before, "latest.html 被截断了"
    assert not list(folder.glob("*.tmp")), "崩过一次之后留下了临时文件"
    dated = folder / f"{key(days[34])}.html"
    if dated.exists():  # 归档那份可以是新的，但不能是半的
        assert dated.read_text(encoding="utf-8").rstrip().endswith("</html>")
    assert run(days[34]).exit_code == 0
    assert latest.read_text(encoding="utf-8") != before


# ---------------------------------------------------------------- 开关与中断


def test_关掉记账时停在原处_打开后按那时的开关补算(project):
    market, days = project
    control.set_value("stages.advance", False, "先停记账")
    assert run(days[32]).exit_code == 3
    assert faults.journal_dates("acct") == []
    control.set_value("stages.advance", True, "补上")
    assert run(days[34]).exit_code == 0
    assert faults.journal_dates("acct") == [key(d) for d in days[30:35]]
    entry = json.loads(ledger.journal_path("acct").read_text(encoding="utf-8").splitlines()[-1])
    assert entry["controls"]["signal"] is True and entry["controls"]["execution"] is True


def test_崩掉的那次不会留下finished标记(project, monkeypatch):
    market, days = project
    hits = faults.crash_after_stage(monkeypatch, "validate")
    crash_under(days[34])
    assert hits == ["validate"], "注入没命中就等于没测（规格 §9.7）"
    crashed = crashed_run(stages.latest_run())
    assert "validate" in [r["name"] for r in crashed["stages"]]
    assert run(days[34]).exit_code == 0
    done = stages.read_run(stages.latest_run())
    assert done["finished_at"] is not None and done["exit"] == 0
    assert len(stages.all_runs()) == 2, [p.name for p in stages.all_runs()]
