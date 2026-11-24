"""第 9 轮 §8：写不进去的时候，账还是不是那笔账。

崩在哪一步由 `test_r9_crash.py` 管；这一文件问的是另一件事：**盘写不下去**（只读、满、
权限、被外部程序占住、半截被改坏）时，记账结果与执行结果会不会跟着变。口径来自规格 §8，
五类落盘点加一类读取侧：

1. `alerts/alerts.jsonl`（告警留痕）——写不出去只少一条留痕，**不参与退出码**。
2. `data/adjudications.jsonl`（裁决留痕）与 `data/overrides.jsonl`（取代它的那套，
   `validate.py` 实际读的是后者）——写不出去必须拒得干净，绝不能"旧的被标成已取代、
   新的没进去"，那等于把人工裁决删掉。
3. `runs/daily/<时间>.json`（阶段记录）——它是"这次跑过"的证据，不是记账的输入；
   写不下去时流程照跑完，并在输出里说明。
4. `runs/live/<资金账号>/<日>/channel_messages.jsonl`（柜台推送留痕）——写不下去只补一句疑点，
   委托状态由同步查询决定。
5. 网络外发（`ops/notify.py`）——返回状态字符串、永不抛，字符串写进告警自身的 `notified`。
6. 读取侧：半行、空文件、被截断的文件，要报"哪个文件第几行、能怎么修"，
   并且不许把其余历史一起变没。

对着源码核实过的注入形状：`faults.fail_writes_to` 顶替 `open`（w/x/a/+ 模式）、`os.replace`
（只匹配**目标**）、`Path.write_text`、`Path.touch`；`overrides._atomic_write` 先写
`overrides.jsonl.part`，再 `os.replace` 成正式文件，`adjudicate` 同理。注入台架返回命中列表，
**用例必须断言命中非空**——没命中就等于故障根本没注入成功，绿灯是假的。
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import faults
import pytest
import r1util
from r1util import SYMBOLS, key, run

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_xtquant as fxq  # noqa: E402

from quant import paths  # noqa: E402
from quant.data import adjudicate, overrides  # noqa: E402
from quant.execution.ticket import Ticket, TicketLine  # noqa: E402
from quant.live import executor as ex  # noqa: E402
from quant.live import order as om  # noqa: E402
from quant.live import qmt as qmt_module  # noqa: E402
from quant.live.qmt import QmtChannel  # noqa: E402
from quant.ops import alerts, notify, report, stages  # noqa: E402
from quant.paper import ledger  # noqa: E402

BJT = timezone(timedelta(hours=8))
PHRASE = qmt_module.DEFAULT_CONFIRM_PHRASE
DAY = date(2026, 11, 20)
ACCOUNT = "1000000365"


def daily_dir() -> str:
    """阶段记录目录。QUANT_HOME 由 fixture 决定，所以必须在使用时才取，不能模块级算好。"""
    return str(paths.runs_dir() / "daily")


@pytest.fixture(autouse=True)
def _留痕写进临时目录(quant_home):
    """QUANT_HOME 指到临时目录：留痕、告警、裁决、阶段记录都不许写进仓库。

    少了这一条，本文件会往真实项目的 `runs/`、`alerts/`、`data/` 里放假数据
    （规格 §9 第 8 条专门查这种污染）。
    """
    return quant_home


def break_last_day() -> None:
    """把账面最后一天的现金改一分钱：下一次 `run-daily` 必然报回放不一致（error 级告警）。"""
    path = ledger.journal_path("acct")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    rows[-1]["state"]["cash"] = float(rows[-1]["state"]["cash"]) + 0.01
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def stage_record(name: str) -> dict:
    """最新一份阶段记录里名为 `name` 的那一段（读不到就返回空 dict，断言会把它露出来）。"""
    path = stages.latest_run()
    if path is None:
        return {}
    return next((r for r in stages.read_run(path)["stages"] if r["name"] == name), {})


def new_alert_rows() -> list[dict]:
    return [row for row in alerts.read_lines(alerts.alerts_path()) if row.get("op") == "new"]


# --------------------------------------------------------------- 1. 告警留痕写不下去


def test_告警写不下去_记账与退出码不变_输出和阶段记录都说清(project, monkeypatch):
    market, days = project
    run(days[34])
    break_last_day()
    blocked = {"on": True}
    hit = faults.fail_writes_to(
        monkeypatch, lambda p: "alerts.jsonl" in str(p) and blocked["on"]
    )  # fmt: skip
    result = run(days[35])
    assert hit, "注入根本没命中：这一条等于没测"
    # 退出码由"回放核对不一致"决定：告警写不出去不往里加东西，也不许把它抹平
    assert result.exit_code == 1, result.output
    assert "告警写不下去：1 条" in result.output, result.output
    assert "不影响记账与退出码" in result.output, result.output
    record = stage_record("alerts")
    assert record.get("counts", {}).get("failed") == 1, record
    assert "有 1 条告警写不下去" in record.get("reason", ""), record
    assert not alerts.alerts_path().exists()
    # 记账结果一个字没变：不一致那一天照样不推进
    assert faults.journal_dates("acct") == [key(d) for d in days[30:35]]


def test_告警写不下去的那一份_盘能写之后照样补得回来(project, monkeypatch):
    """写不下去只少一份留痕：等盘能写了再跑一次，同一条告警该正常落地。"""
    market, days = project
    run(days[34])
    break_last_day()
    blocked = {"on": True}
    hit = faults.fail_writes_to(monkeypatch, lambda p: "alerts.jsonl" in str(p) and blocked["on"])
    assert run(days[35]).exit_code == 1
    assert hit, "注入根本没命中：这一条等于没测（规格 §9.7）"
    assert not alerts.alerts_path().exists()

    blocked["on"] = False
    again = run(days[35])
    assert again.exit_code == 1, again.output
    # 注意用"告警写不下去："整句判断：pytest 的临时目录名里带着用例名，光匹配前半句会命中路径
    assert "告警写不下去：" not in again.output, again.output
    rows = new_alert_rows()
    assert len(rows) == 1, rows
    assert rows[0]["key"] == "replay_mismatch/acct", rows[0]
    assert rows[0]["level"] == "error", rows[0]


# --------------------------------------------------------------- 2. 人工裁决写不下去


def set_override(symbol: str, day, value: float, reason: str):
    return r1util.runner.invoke(
        r1util.app,
        [
            "data-override", symbol, "--date", key(day),
            "--set", f"close={value}", "--reason", reason,
        ],
        env={"COLUMNS": "400"},
    )  # fmt: skip


def set_adjudication(symbol: str, day, value: str, reason: str):
    return r1util.runner.invoke(
        r1util.app,
        ["data-adjudicate", symbol, key(day), "close", value, "--reason", reason],
        env={"COLUMNS": "400"},
    )  # fmt: skip


def test_裁决写不下去_已有裁决一个字没变(project, monkeypatch):
    market, days = project
    first = set_override(SYMBOLS[0], days[30], 1.777, "第一次：来源都录错")
    assert first.exit_code == 0, first.output
    before = overrides.overrides_path().read_text(encoding="utf-8")

    hit = faults.fail_writes_to(monkeypatch, "overrides.jsonl")
    second = set_override(SYMBOLS[0], days[30], 1.888, "第二次：又想改一版")
    assert hit, "注入没命中：等于没测写不下去"
    assert second.exit_code == 1, second.output
    assert "裁决写不下去" in second.output, second.output
    assert "已有裁决一个字没变" in second.output, second.output
    assert overrides.overrides_path().read_text(encoding="utf-8") == before
    # 失败发生在打开临时文件那一刻：连半个 .part 都不该留下
    assert not overrides.overrides_path().with_suffix(".jsonl.part").exists()


def test_覆盖裁决时中途失败不会把裁决弄丢(project, monkeypatch):
    """本轮查出来并修掉的缺陷：旧行被标成 superseded、新行却没写进去，等于把这条裁决删了。

    原来分两步写（先 `_supersede` 改写旧行、再 append 新行），两步之间写不下去就出现
    "覆盖过的值又没了"——比报错难查得多。现在取代与追加在同一次原子替换里完成。
    """
    market, days = project
    assert set_override(SYMBOLS[0], days[30], 1.777, "第一次").exit_code == 0
    hit = faults.fail_writes_to(monkeypatch, "overrides.jsonl")
    assert set_override(SYMBOLS[0], days[30], 1.888, "第二次").exit_code == 1
    assert hit
    active = overrides.active_overrides(SYMBOLS[0])
    assert len(active) == 1, active
    assert active[0].value == pytest.approx(1.777), active[0]
    assert active[0].superseded is None, f"裁决被标成已取代却没写新的：{active[0]}"


def test_原子替换失败时留下的临时文件是完整可读的(project, monkeypatch):
    """`os.replace` 失败（目标被别的程序占住是现场最常见的原因）：旧文件一个字不动，
    临时文件是一份完整、能解析的记录，不会读出一半行。
    """
    market, days = project
    assert set_override(SYMBOLS[0], days[30], 1.777, "第一次").exit_code == 0
    before = overrides.overrides_path().read_text(encoding="utf-8")

    blocked = {"on": True}
    hit = faults.fail_writes_to(
        monkeypatch, lambda p: blocked["on"] and Path(p).name == "overrides.jsonl"
    )  # fmt: skip
    assert set_override(SYMBOLS[0], days[30], 1.888, "第二次").exit_code == 1
    assert hit, "注入没命中 os.replace"
    assert overrides.overrides_path().read_text(encoding="utf-8") == before
    part = overrides.overrides_path().with_suffix(".jsonl.part")
    assert part.exists(), "临时文件应当留着——它是一份完整记录，可以手工核对"
    rows = [json.loads(line) for line in part.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2, rows  # 旧行已标记被取代 + 新行，成对出现
    assert rows[0]["superseded"] and rows[1]["superseded"] is None, rows

    # 盘能写了再跑一次：同一次原子替换把正式文件带到新状态，临时文件被 replace 带走
    blocked["on"] = False
    assert set_override(SYMBOLS[0], days[30], 1.888, "第二次补上").exit_code == 0
    assert not part.exists(), "os.replace 成功后不该留下临时文件"
    active = overrides.active_overrides(SYMBOLS[0])
    assert len(active) == 1 and active[0].value == pytest.approx(1.888), active


def test_撤销裁决写不下去也拒得干净(project, monkeypatch):
    """撤销同样是一次原子替换：写不下去时旧裁决保持生效，不许出现"撤了一半"。"""
    market, days = project
    assert set_override(SYMBOLS[0], days[30], 1.777, "第一次").exit_code == 0
    before = overrides.overrides_path().read_text(encoding="utf-8")
    hit = faults.fail_writes_to(monkeypatch, "overrides.jsonl")
    revoke = r1util.runner.invoke(
        r1util.app,
        [
            "data-override", SYMBOLS[0], "--revoke", "--date", key(days[30]),
            "--field", "close", "--reason", "手滑",
        ],
        env={"COLUMNS": "400"},
    )  # fmt: skip
    assert hit and revoke.exit_code == 1, (hit, revoke.output)
    assert "裁决写不下去" in revoke.output, revoke.output
    assert overrides.overrides_path().read_text(encoding="utf-8") == before
    assert len(overrides.active_overrides(SYMBOLS[0])) == 1, "撤销失败却把裁决撤掉了"


def test_那份平行留痕也拒得干净(project, monkeypatch):
    """`data/adjudications.jsonl` 与 overrides 是两套留痕：一起改成原子替换，别留半边。"""
    market, days = project
    assert set_adjudication(SYMBOLS[0], days[30], "1.5", "测试").exit_code == 0
    before = adjudicate.adjudications_path().read_text(encoding="utf-8")
    hit = faults.fail_writes_to(monkeypatch, "adjudications.jsonl")
    assert set_adjudication(SYMBOLS[0], days[30], "1.6", "改一版").exit_code == 1
    assert hit, "注入没命中"
    assert "裁决写不下去" in set_adjudication(SYMBOLS[0], days[30], "1.7", "再来").output
    assert adjudicate.adjudications_path().read_text(encoding="utf-8") == before
    records = adjudicate.read_adjudications()
    assert len(records) == 1 and records[0].value == pytest.approx(1.5), records


# --------------------------------------------------------------- 3. 阶段记录写不下去


def test_阶段记录写不下去_记账与日报照做_说明落在输出里(project, monkeypatch):
    """本轮修掉的缺陷：原来 `StagesLog` 构造时第一次落盘就把 `run-daily` 打断，
    结果"盘只读"能把"本来该记的账"整个拖没（journal 一条都没写）。
    """
    market, days = project
    hit = faults.fail_writes_to(monkeypatch, daily_dir())
    result = run(days[34])
    assert hit, "注入没命中"
    assert result.exit_code == 0, result.output
    assert "阶段记录写不下去" in result.output, result.output
    assert "记账与日报不受影响" in result.output, result.output
    # 记账与日报都做了：账面走完 5 个交易日，报告文件在
    assert faults.journal_dates("acct") == [key(d) for d in days[30:35]]
    assert (report.reports_dir("acct") / f"{key(days[34])}.html").exists()
    # 少的只是这一份证据
    assert stages.latest_run() is None


def test_阶段记录写不下去时汇总日志仍有这次运行的记录(project, monkeypatch):
    """`logs/runs.jsonl` 与阶段记录是两处独立落盘：前者写进去了，事后就不是完全没有痕迹。"""
    market, days = project
    hit = faults.fail_writes_to(monkeypatch, daily_dir())
    assert run(days[34]).exit_code == 0
    assert hit, "注入根本没命中：这一条等于没测（规格 §9.7）"
    line = (paths.logs_dir() / "runs.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    entry = json.loads(line)
    assert entry["date"] == key(days[34]), entry
    assert entry["exit"] == 0, entry
    assert [s["name"] for s in entry["stages"]], entry


def test_阶段记录恢复可写后新记录照常落盘(project, monkeypatch):
    market, days = project
    blocked = {"on": True}
    hit = faults.fail_writes_to(monkeypatch, lambda p: daily_dir() in str(p) and blocked["on"])
    assert run(days[34]).exit_code == 0
    assert hit, "注入根本没命中：这一条等于没测（规格 §9.7）"
    assert stages.latest_run() is None
    blocked["on"] = False
    assert run(days[35]).exit_code == 0
    path = stages.latest_run()
    assert path is not None, "恢复可写之后阶段记录该正常落盘"
    payload = stages.read_run(path)
    assert payload["date"] == key(days[35]), payload
    assert payload["exit"] == 0, payload


# --------------------------------------------------------------- 4. 通道留痕写不下去


@pytest.fixture
def trader(monkeypatch):
    """假闸门全开（报单闸、时段闸门、确认门控都过），只观察"写不下去"这一件事。"""
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    return fxq.XtQuantTrader(path="fake", session_id=42)


def _chan(trader, tmp_path) -> QmtChannel:
    path = tmp_path / "userdata_mini"
    path.mkdir(exist_ok=True)
    return QmtChannel(
        account=ACCOUNT,
        path=str(path),
        session_id=42,
        confirm_phrase=PHRASE,
        trader=trader,
        clock=lambda: datetime(2026, 11, 20, 10, 0, tzinfo=BJT),
        trading_day=lambda _day: True,
    )  # fmt: skip


def _executor(trader, tmp_path, *, alert_path=None):
    ch = _chan(trader, tmp_path)
    cfg = ex.ExecutorConfig(
        enabled=True,
        mode="live",
        qmt=ex.QmtConfig(
            path=(tmp_path / "userdata_mini").as_posix(), session_id=1, account=ACCOUNT
        ),
    )  # fmt: skip
    return ex.Executor(cfg, channel=ch, alert_path=alert_path), ch


def _ticket(qty: int = 1000, price: float = 4.0) -> Ticket:
    return Ticket(
        account="paper1",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine("510300.SH", "沪深300", "buy", qty, price, price, qty * price)],
    )


def test_通道留痕写不下去_委托状态与执行结果一个字不变(trader, tmp_path, monkeypatch):
    """R8 承诺的完整版：留痕是"柜台说过什么"，不是执行结果的输入。

    而且写不下去就是**没写**，不是写一半——不许留下半个 jsonl 让事后读出一半行。
    """
    hit = faults.fail_writes_to(monkeypatch, "channel_messages.jsonl")
    executor, _ch = _executor(trader, tmp_path, alert_path=tmp_path / "alerts.jsonl")
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    assert hit, "注入没命中：留痕其实写成功了"
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 400, 4.0)
    polled = {order.client_order_id: order for order in executor.poll(tmp_path, DAY)}[cid]
    assert polled.status == "partial" and polled.filled_quantity == 400, polled
    assert any("通道留痕没写进去" in note for note in result.anomalies), result.anomalies
    booked = om.read_orders(om.orders_path(tmp_path, DAY))[cid]
    assert booked.status == "partial" and booked.filled_quantity == 400, booked
    assert list(paths.runs_dir().rglob("channel_messages.jsonl")) == [], "不许留下半行留痕"


def test_留痕写不下去不影响断线告警那一条路(trader, tmp_path, monkeypatch):
    """留痕和告警是两个出口：一个写不下去，另一个照常响。"""
    store = tmp_path / "alerts.jsonl"
    executor, _ch = _executor(trader, tmp_path, alert_path=store)
    first = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    oid = int(first.submitted[0].external_order_id)
    trader.fill(oid, 400, 4.0)
    executor.poll(tmp_path, DAY)

    hit = faults.fail_writes_to(monkeypatch, "channel_messages.jsonl")
    trader.push_disconnected()
    again = executor.submit_ticket(_ticket(qty=200), tmp_path, nav=2e6, targets={}, gate_open=True)
    assert hit, "注入没命中"
    assert again.error and "断线" in again.error, again
    assert trader.order_stock_calls == 1, "断线期间又报出一笔新单"
    keys = {row.get("key"): row.get("level") for row in alerts.read_lines(store)}
    assert keys.get("channel_disconnected/1000000365") == "error", keys
    assert any("通道留痕没写进去" in note for note in again.anomalies), again.anomalies


# --------------------------------------------------------------- 5. 网络外发


def notify_toml(text: str) -> None:
    config_dir = paths.config_dir()
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "notify.toml").write_text(text, encoding="utf-8")


def test_外发超时_状态字符串记进告警自身_每日流程退出码不变(project, monkeypatch):
    """发不出去是通知的失败，不是记账的失败：字符串进 `notified`，退出码仍由账面决定。"""

    market, days = project
    notify_toml(
        '[notify]\nenabled = true\nurl = "https://example.invalid/hook"\nmin_level = "warn"\n'
    )
    run(days[34])
    break_last_day()

    def timeout(config, text):
        raise TimeoutError("注入的外发超时")

    monkeypatch.setattr(notify, "_post", timeout)
    result = run(days[35])
    assert result.exit_code == 1, result.output  # 与不发通知时一样：回放不一致才是原因
    rows = new_alert_rows()
    assert len(rows) == 1, rows
    assert "发送失败" in rows[0]["notified"], rows[0]["notified"]
    # socket.timeout 在 3.10+ 就是 TimeoutError 的别名，类型名进的是字符串不是 traceback
    assert "TimeoutError" in rows[0]["notified"], rows[0]["notified"]


def test_外发成功与低于阈值不外发_告警里写的都是真发生的事(project, monkeypatch):
    market, days = project
    notify_toml(
        '[notify]\nenabled = true\nurl = "https://example.invalid/hook"\nmin_level = "error"\n'
    )
    sent: list[str] = []

    def ok(config, text):
        sent.append(text)
        return "已发送 HTTP 200"

    monkeypatch.setattr(notify, "_post", ok)
    run(days[34])
    break_last_day()
    assert run(days[35]).exit_code == 1
    assert len(sent) == 1, sent  # error 级 >= min_level=error，确实打了一次网络
    assert new_alert_rows()[0]["notified"] == "已发送 HTTP 200", new_alert_rows()

    # 换成 warn 级：低于阈值就不该碰网络，字符串也要说清为什么没发
    sent.clear()
    alert, _ = alerts.raise_alert(
        "warn", "test", "below_threshold/x", "低阈值下的例子", now="2026-03-02T09:00:00"
    )
    assert sent == [], "低于 min_level 却打了网络"
    assert "低于 min_level" in alert.notified, alert.notified


def test_通知配置写坏_只说没发出去_不拖垮每日流程(project):
    """`config/notify.toml` 是 TOML 语法错误：`deliver` 返回一句说明，告警照写、记账照记。"""
    market, days = project
    notify_toml("[notify\nenabled = ")
    run(days[34])
    break_last_day()
    result = run(days[35])
    assert result.exit_code == 1, result.output
    assert "通知配置有问题，未发送" in new_alert_rows()[0]["notified"], new_alert_rows()


# --------------------------------------------------------------- 6. 半行与被截断（读取侧）


def test_裁决文件半行_每日流程停住并说清是哪一行(project):
    """取数与校验都读裁决文件，坏行不能让流程"猜着算"：停住、退出码 1、一行数据都不动。"""
    market, days = project
    assert set_override(SYMBOLS[0], days[30], 1.777, "第一次").exit_code == 0
    target = overrides.overrides_path()
    target.write_text(target.read_text(encoding="utf-8") + '{"date": "2026-', encoding="utf-8")
    result = run(days[34])
    assert result.exit_code == 1, result.output
    assert "人工裁决文件有问题，今天什么都不做" in result.output, result.output
    assert "第 2 行读不出来" in result.output, result.output
    assert faults.journal_dates("acct") == [], "裁决文件读不出来时不该记任何账"


def test_裁决文件半行_读取命令也给同一句可操作的错(project):
    market, days = project
    assert set_override(SYMBOLS[0], days[30], 1.777, "第一次").exit_code == 0
    target = overrides.overrides_path()
    target.write_text(target.read_text(encoding="utf-8") + "坏行\n", encoding="utf-8")
    listed = r1util.runner.invoke(r1util.app, ["data-override"], env={"COLUMNS": "400"})
    assert listed.exit_code == 1, listed.output
    assert "第 2 行读不出来" in listed.output, listed.output
    with pytest.raises(overrides.OverrideError, match="第 2 行读不出来"):
        overrides.read_overrides()


def test_那份平行留痕半行同样报可操作的错(project):
    market, days = project
    assert set_adjudication(SYMBOLS[0], days[30], "1.5", "测试").exit_code == 0
    target = adjudicate.adjudications_path()
    target.write_text(target.read_text(encoding="utf-8") + '{"date": "20', encoding="utf-8")
    listed = r1util.runner.invoke(r1util.app, ["data-adjudications"], env={"COLUMNS": "400"})
    assert listed.exit_code == 1, listed.output
    assert "第 2 行读不出来" in listed.output, listed.output


def test_阶段记录被截断_dailylog跳过它并显示其余(project, monkeypatch):
    """一份证据读不出来，不该把整段历史一起变没（本轮把 `read_run` 换成会说明的报错）。"""
    market, days = project
    assert run(days[34]).exit_code == 0
    blocked = {"on": True}
    hit = faults.fail_writes_to(monkeypatch, lambda p: daily_dir() in str(p) and blocked["on"])
    assert run(days[35]).exit_code == 0  # 这次运行没有阶段记录落盘
    assert hit, "注入根本没命中：这一条等于没测（规格 §9.7）"
    blocked["on"] = False
    assert run(days[36]).exit_code == 0

    # 手工造出"同一天两份、其中一份被截断"：模拟外部程序（同步盘、杀毒）动过
    first = stages.all_runs()[0]
    text = first.read_text(encoding="utf-8")
    twin = first.with_name(f"{first.stem}_2.json")
    twin.write_text(text[: len(text) // 2], encoding="utf-8")

    listed = r1util.runner.invoke(
        r1util.app, ["daily-log", "--date", key(days[34])], env={"COLUMNS": "400"}
    )
    assert "有一份阶段记录读不出来" in listed.output, listed.output
    assert key(days[34]) in listed.output, listed.output
    assert listed.exit_code == 1, listed.output  # 有历史看不见就是要人处理

    other = r1util.runner.invoke(
        r1util.app, ["daily-log", "--date", key(days[36])], env={"COLUMNS": "400"}
    )
    # 另一天的记录照样显示出来：坏掉的那一份不会把整段历史一起变没
    assert key(days[36]) in other.output, other.output
    # 但缺口仍然要说出来，退出码也仍然是"要人处理"——看不见的那一份不能当没事
    assert "有一份阶段记录读不出来" in other.output, other.output
    assert "不是合法的 JSON" in other.output, other.output
    assert other.exit_code == 1, other.output


def test_告警文件半行_读取侧跳过坏行并报出条数(project):
    """告警是只追加留痕：坏行跳过而不是让 `quant alerts` 崩掉，但坏行数必须让人看见。"""
    market, days = project
    store = alerts.alerts_path()
    alerts.raise_alert("error", "test", "replay_mismatch/acct", "重放不一致", path=store)
    with open(store, "a", encoding="utf-8") as handle:
        handle.write('{"op": "new", "id": \n')
    assert {"op": "broken"} in alerts.read_lines(store)
    current, broken = alerts.read_state(store)
    assert broken == 1, (current, broken)
    assert [a.key for a in current] == ["replay_mismatch/acct"], current
    text = "\n".join(alerts.render(current, broken, path=store))
    assert "有 1 行读不出来" in text, text
    assert str(store) in text, text
    assert alerts.counts(path=store)["total"] == 1, alerts.counts(path=store)


def test_空文件与纯空行不算坏_读取侧正常(project):
    """断电常留下 0 字节文件：这种情况不该报错，也不该凭空造出一条告警。"""
    market, days = project
    store = alerts.alerts_path()
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("\n\n", encoding="utf-8")
    assert alerts.read_lines(store) == []
    assert alerts.read_state(store) == ([], 0)
    overrides.overrides_path().parent.mkdir(parents=True, exist_ok=True)
    overrides.overrides_path().write_text("", encoding="utf-8")
    assert overrides.read_overrides() == []
    assert overrides.active_overrides() == []
