"""第 8 轮 §5 接线：R7 推送队列的消费者 + `quant channel-reconnect`。

覆盖（规格 §6「R7 接线」那条的下限，全部用 fake xtquant，不碰真柜台、不联网）：

1. 三类推送各写出一行 `channel_messages.jsonl`，字段与行文口径钉住；
2. 队列溢出真的变成一条 key 稳定的告警（而不是只留在日志里）；断线同理；
3. 留痕/告警写不下去时**执行结果一个字都不变**——这是项目到处都在用的取向；
4. `channel-reconnect` 的四道闸门各关掉一层都被拒、时段闸门非交易时段被拒；
5. 重连成功后队列恢复可用，且真的做了一次全量对账、没有报出任何新委托。

`drain_anomalies` 的既有消费者是 `executor._drain_channel_notes`，本文件也把它的老行为钉了一遍
（疑点照旧全部回到 `ExecutionResult.anomalies`），接线不许把它改坏。

落盘目录用 `QUANT_HOME` 指到临时目录（`quant_home` fixture），告警用 `raise_alert(path=…)`
注入的路径读，两边都不碰项目真实数据。
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_xtquant as fxq  # noqa: E402

from quant.live import channel_trace as ct  # noqa: E402
from quant.live import executor as ex  # noqa: E402
from quant.live import qmt as qmt_module  # noqa: E402
from quant.live.channel import OrderRequest  # noqa: E402
from quant.live.channel_trace import ChannelTrace  # noqa: E402
from quant.live.qmt import PUSH_QUEUE_MAX, QmtChannel  # noqa: E402
from quant.ops import alerts  # noqa: E402

BJT = timezone(timedelta(hours=8))
PHRASE = qmt_module.DEFAULT_CONFIRM_PHRASE
DAY = date(2026, 11, 20)
ACCOUNT = "1000000365"


def _at(hour: int, minute: int, day: date = DAY) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=BJT)


def _clock_ok() -> datetime:
    return _at(10, 0)


def _trading(_day: date) -> bool:
    return True


def _chan(trader, tmp_path, *, clock=_clock_ok, account=ACCOUNT, **kw) -> QmtChannel:
    path = tmp_path / "userdata_mini"
    path.mkdir(exist_ok=True)
    return QmtChannel(
        account=account,
        path=str(path),
        session_id=42,
        confirm_phrase=PHRASE,
        trader=trader,
        clock=clock,
        trading_day=_trading,
        **kw,
    )


def _req(cid="paper1/2026-11-20/001@abcdef12", price=4.0, qty=1000, symbol="510300.SH"):
    return OrderRequest(client_order_id=cid, symbol=symbol, side="buy", quantity=qty, price=price)


def _ticket(qty=1000, price=4.0):
    from quant.execution.ticket import Ticket, TicketLine

    return Ticket(
        account="paper1",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine("510300.SH", "沪深300", "buy", qty, price, price, qty * price)],
    )


@pytest.fixture
def trader(monkeypatch):
    """fake 柜台。构造 QmtChannel 要 QMT_CONFIRM 与 confirm_phrase 一致，
    本文件的留痕用例都在"闸门全开"的前提下观察接线，所以这里把话说上；
    专门验某道闸门被拒的用例自己 delenv / 改配置，不依赖这个 fixture。
    """
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    return fxq.XtQuantTrader(path="fake", session_id=42)


def _rows(path: Path) -> list[dict]:
    assert path.exists(), f"留痕文件没写出来：{path}"
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n"), "append-only 的每一行都要以换行结束"
    return [json.loads(line) for line in text.splitlines() if line.strip()]


# ---------------------------------------------------------------- 三类消息落盘


def test_成交推送写出一行message(quant_home, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req())
    oid = int(ack.external_id)
    trader.fill(oid, 400, 4.0)
    trace = ChannelTrace(ch.account_id, trade_day=DAY)
    assert trace.drain(ch) == []
    rows = _rows(ct.channel_messages_path(ACCOUNT, DAY))
    # 报单本身也会推状态，按 kind 筛出成交那一条
    rows = [r for r in rows if r["kind"] == "message"]
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "message"
    assert row["account"] == ACCOUNT
    assert row["trade_day"] == "2026-11-20"
    assert row["time"]
    assert row["payload"]["quantity"] == 400
    assert row["payload"]["client_order_id"] == "paper1/2026-11-20/001@abcdef12"
    assert row["payload"]["symbol"] == "510300.SH"


def test_状态推送写出一行status(quant_home, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    ch.trader.callback.on_stock_order(
        fxq.FakeRecord(
            order_remark=qmt_module.make_remark("paper1/2026-11-20/001@abcdef12"),
            order_id=7,
            order_status=qmt_module.XT_REPORTED,
            traded_volume=0,
            traded_price=0.0,
            status_msg="已报",
        )
    )
    ChannelTrace(ch.account_id, trade_day=DAY).drain(ch)
    rows = _rows(ct.channel_messages_path(ACCOUNT, DAY))
    assert [r["kind"] for r in rows] == ["status"]
    assert rows[0]["payload"]["status"] == "accepted"
    assert rows[0]["payload"]["order_id"] == 7


def test_连接与持仓推送写出一行info(quant_home, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    trader.push_position("510300.SH", 1000)
    ChannelTrace(ch.account_id, trade_day=DAY).drain(ch)
    rows = _rows(ct.channel_messages_path(ACCOUNT, DAY))
    assert [r["kind"] for r in rows] == ["info"]
    payload = rows[0]["payload"]
    # drain_info 返回 (kind, payload) 二元组：外层记队列里的种类，内层才是柜台的原始对象
    assert payload["type"] == "position"
    assert payload["data"]["stock_code"] == "510300.SH"
    assert payload["data"]["volume"] == 1000


def test_三类一起drain时每行字段齐全(quant_home, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req())
    trader.fill(int(ack.external_id), 1000, 4.0)
    trader.push_position("510300.SH", 1000)
    ch.trader.callback.on_stock_order(
        fxq.FakeRecord(order_remark="", order_id=9, order_status=qmt_module.XT_SUCCEEDED)
    )
    ChannelTrace(ch.account_id, trade_day=DAY).drain(ch)
    rows = _rows(ct.channel_messages_path(ACCOUNT, DAY))
    assert {r["kind"] for r in rows} == {"message", "info", "status"}
    for row in rows:
        assert set(row) >= {"time", "account", "trade_day", "kind", "payload"}
    # 中文不能被判成 \uXXXX：整行按 ensure_ascii=False 写
    raw = ct.channel_messages_path(ACCOUNT, DAY).read_text(encoding="utf-8")
    assert "\\u" not in raw


def test_重复drain是追加而不是覆盖(quant_home, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req())
    oid = int(ack.external_id)
    trace = ChannelTrace(ch.account_id, trade_day=DAY)
    trader.fill(oid, 400, 4.0)
    trace.drain(ch)
    trader.fill(oid, 600, 4.0)
    trace.drain(ch)
    rows = _rows(ct.channel_messages_path(ACCOUNT, DAY))
    msgs = [r for r in rows if r["kind"] == "message"]
    assert [r["payload"]["quantity"] for r in msgs] == [400, 600]


def test_模拟通道没有这些队列时什么都不写(quant_home, tmp_path):
    """SimChannel 没有 drain_*，留痕不许给它凭空造一个空文件。"""
    cfg = ex.ExecutorConfig(enabled=True)
    executor = ex.Executor(cfg)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    assert result.submitted
    assert not list((quant_home / "runs" / "live").glob("**/*.jsonl"))


# ---------------------------------------------------------------- 溢出与断线告警


def test_队列溢出转成一条key稳定的告警(quant_home, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    store = quant_home / "alerts" / "test.jsonl"
    trace = ChannelTrace(ch.account_id, trade_day=DAY, alert_path=store)
    for i in range(PUSH_QUEUE_MAX + 5):
        ch._push_status({"remark": f"r{i}", "status": "accepted"})
    notes = ch.drain_anomalies()
    assert any(f"{PUSH_QUEUE_MAX} 条" in n for n in notes), "R7 的疑点文案不能改"
    kept = trace.report(notes)
    assert kept == notes, "疑点必须原样回给调用方（老行为不能破）"
    rows = alerts.read_lines(store)
    new = [r for r in rows if r.get("op") == "new"]
    assert len(new) == 1
    hit = new[0]
    assert hit["key"] == f"channel_overflow/{ACCOUNT}/柜台状态推送"
    assert hit["level"] == "warn"
    assert hit["source"] == "execution"
    assert hit["account"] == ACCOUNT
    assert "积压" in hit["title"] or "积压" in hit["body"]


def test_溢出的key不含队列名以外的正文且跨队列分开(quant_home, tmp_path, trader):
    """两条队列各自积压 → 两条告警（key 不同），而不是并成一条看不出是谁堵了。"""
    ch = _chan(trader, tmp_path)
    store = quant_home / "alerts" / "test.jsonl"
    trace = ChannelTrace(ch.account_id, trade_day=DAY, alert_path=store)
    notes = [
        f"柜台状态推送积压到 {PUSH_QUEUE_MAX} 条，最旧的已被丢弃——上层一直没取（drain_*）",
        f"成交推送积压到 {PUSH_QUEUE_MAX} 条，最旧的已被丢弃——上层一直没取（drain_*）",
    ]
    trace.report(notes)
    keys = [r["key"] for r in alerts.read_lines(store) if r.get("op") == "new"]
    assert keys == [
        f"channel_overflow/{ACCOUNT}/柜台状态推送",
        f"channel_overflow/{ACCOUNT}/成交推送",
    ]


def test_同一次调用的重复疑点由告警自己去重(quant_home, tmp_path, trader):
    """去重规则在 ops/alerts 里（同 key 24 小时内 bump 不新增）。接线只负责每次都报。"""
    ch = _chan(trader, tmp_path)
    store = quant_home / "alerts" / "test.jsonl"
    trace = ChannelTrace(ch.account_id, trade_day=DAY, alert_path=store)
    note = f"连接与持仓推送积压到 {PUSH_QUEUE_MAX} 条，最旧的已被丢弃——上层一直没取（drain_*）"
    for _ in range(3):
        trace.report([note])
    rows = alerts.read_lines(store)
    assert [r["op"] for r in rows] == ["new", "bump", "bump"]
    assert alerts.fold(rows)[0][0].count == 3
    assert trace.overflow_count == 3, "自己知道报了几次，别把去重当成没发生"


def test_断线推送转成error告警(quant_home, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    store = quant_home / "alerts" / "test.jsonl"
    trace = ChannelTrace(ch.account_id, trade_day=DAY, alert_path=store)
    trader.push_disconnected()
    trace.drain(ch)
    new = [r for r in alerts.read_lines(store) if r.get("op") == "new"]
    assert len(new) == 1
    assert new[0]["key"] == f"channel_disconnected/{ACCOUNT}"
    assert new[0]["level"] == "error"
    assert "channel-reconnect" in new[0]["body"]
    # 断线那条推送本身也要留下痕
    rows = _rows(ct.channel_messages_path(ACCOUNT, DAY))
    assert [r["kind"] for r in rows] == ["info"]
    assert rows[0]["payload"]["type"] == "disconnected"


def test_断线在同一次drain里只报一条(quant_home, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    store = quant_home / "alerts" / "test.jsonl"
    trace = ChannelTrace(ch.account_id, trade_day=DAY, alert_path=store)
    trader.push_disconnected()
    ch._note_disconnect_push()  # 旗标已经落了，但队列里多了一条
    trace.drain(ch)
    assert len([r for r in alerts.read_lines(store) if r.get("op") == "new"]) == 1


# ---------------------------------------------------------------- 写失败不影响执行


def test_留痕写不进去时订单账本和执行结果不变(quant_home, tmp_path, trader):
    """把 runs/live 换成一个同名普通文件：mkdir 必炸。执行链路只能当"没留下痕"。"""
    blocker = quant_home / "runs" / "live"
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("占位", encoding="utf-8")
    cfg = ex.ExecutorConfig(
        enabled=True,
        mode="live",
        qmt=ex.QmtConfig(
            path=(tmp_path / "userdata_mini").as_posix(), session_id=1, account=ACCOUNT
        ),
    )
    ch = _chan(trader, tmp_path)
    executor = ex.Executor(cfg, channel=ch, alert_path=quant_home / "a.jsonl")
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    assert len(result.submitted) == 1, result.error
    assert result.submitted[0].status == "accepted"
    assert result.error == ""
    assert any("通道留痕没写进去" in n for n in result.anomalies)
    # 订单账本照常落盘
    from quant.live import order as om

    orders = om.read_orders(om.orders_path(tmp_path, DAY))
    assert len(orders) == 1


def test_告警写不进去时也只留一句话(quant_home, tmp_path, trader, monkeypatch):
    ch = _chan(trader, tmp_path)
    trace = ChannelTrace(ch.account_id, trade_day=DAY)
    monkeypatch.setattr(
        ct.alerts, "raise_alert", lambda *a, **k: (_ for _ in ()).throw(OSError("磁盘满"))
    )
    notes = [f"成交推送积压到 {PUSH_QUEUE_MAX} 条，最旧的已被丢弃——上层一直没取（drain_*）"]
    assert trace.report(notes) == notes
    assert any("告警没写进去" in n for n in trace.notes)


def test_队列drain本身抛异常也不打断执行(quant_home, tmp_path, trader):
    ch = _chan(trader, tmp_path)

    def boom():
        raise RuntimeError("队列坏了")

    ch.drain_status = boom
    trace = ChannelTrace(ch.account_id, trade_day=DAY)
    assert trace.drain(ch) == []
    assert ct.trace_failures and "drain_status" in ct.trace_failures[-1]


# ---------------------------------------------------------------- 执行器接线


def _executor(trader, tmp_path, *, clock=_clock_ok, alert_path=None, **cfgkw):
    ch = _chan(trader, tmp_path, clock=clock)
    cfg = ex.ExecutorConfig(
        enabled=True,
        mode="live",
        qmt=ex.QmtConfig(
            path=(tmp_path / "userdata_mini").as_posix(), session_id=1, account=ACCOUNT
        ),
        **cfgkw,
    )
    return ex.Executor(cfg, channel=ch, alert_path=alert_path), ch


def test_poll把三类推送都落盘且疑点照旧回到结果(quant_home, tmp_path, trader):
    store = quant_home / "alerts" / "test.jsonl"
    executor, ch = _executor(trader, tmp_path, alert_path=store)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 1000, 4.0)
    orders = executor.poll(tmp_path, DAY)
    assert orders[0].status == "filled"
    rows = _rows(ct.channel_messages_path(ACCOUNT, DAY))
    kinds = {r["kind"] for r in rows}
    assert "message" in kinds and "status" in kinds, kinds
    # 老行为不能破：全额成交不该多出任何疑点，anomalies 也不该被接线吃掉
    assert result.anomalies == [], result.anomalies
    assert executor.anomalies == [], executor.anomalies
    # 落盘的那条成交推送指的就是这笔委托（留痕要能追回"柜台说过这笔成交"）
    assert [r["payload"]["client_order_id"] for r in rows if r["kind"] == "message"] == [cid]
    assert orders[0].client_order_id == cid


def test_疑点仍然一条不少地回到执行结果(quant_home, tmp_path, trader):
    """接线前：drain_anomalies 的每条都进 ExecutionResult.anomalies。接线后必须还是这样。"""
    store = quant_home / "alerts" / "test.jsonl"
    executor, ch = _executor(trader, tmp_path, alert_path=store)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 300, 4.0)
    trader.fill(oid, 500, 4.0, settle=False)  # 成交表比委托表多 → 一条"对不上"
    executor.poll(tmp_path, DAY)
    assert any("对不上" in n for n in executor.anomalies)
    # 这条不是溢出，不该变成告警
    assert [r for r in alerts.read_lines(store) if r.get("op") == "new"] == []


def test_溢出经执行器也会变成告警(quant_home, tmp_path, trader):
    store = quant_home / "alerts" / "test.jsonl"
    executor, ch = _executor(trader, tmp_path, alert_path=store)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    # 让上层一直不取，队列先满一次
    for i in range(PUSH_QUEUE_MAX + 5):
        ch._push_status({"remark": f"r{i}", "status": "accepted"})
    executor.poll(tmp_path, DAY)
    new = [r for r in alerts.read_lines(store) if r.get("op") == "new"]
    assert new and new[0]["key"] == f"channel_overflow/{ACCOUNT}/柜台状态推送"
    assert new[0]["level"] == "warn"
    assert result.submitted  # 执行结果不受影响


# ---------------------------------------------------------------- channel-reconnect 闸门


def _write_execution(quant_home, *, mode="live", enabled=True, policy="block"):
    text = f"""\
[auto_trade]
enabled = {str(enabled).lower()}
mode = "{mode}"
confirm_phrase = "{PHRASE}"

[executor]
poll_interval_sec = 5
close_auction_time = "15:00"
unresolved_policy = "{policy}"

[qmt]
path = "{(quant_home / "userdata_mini").as_posix()}"
session_id = 4242
account = "{ACCOUNT}"
account_type = "STOCK"
strategy_name = "quant"
order_remark_prefix = "Q"
"""
    target = quant_home / "config" / "execution.toml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def _write_control(quant_home, **overrides) -> None:
    """master / stages / 账户三段各只出现一次：overrides 给了哪段就整段替换默认值。

    段名用 `__` 分隔（`account__live1` → `[account.live1]`），写重复表头 TOML 直接解析失败。
    """
    sections = {"master": {"enabled": True}, "stages": {"execution": True}}
    for key, pairs in overrides.items():
        sections[key.replace("__", ".")] = dict(pairs)
    lines: list[str] = []
    for name, pairs in sections.items():
        lines.append(f"[{name}]")
        for flag, value in pairs.items():
            lines.append(f"{flag} = {str(value).lower()}")
        lines.append("")
    target = quant_home / "config" / "control.toml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")


def _make_live_account(quant_home, name="live1") -> Path:
    folder = quant_home / "data" / "accounts" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "account.json").write_text(
        json.dumps(
            {
                "name": name,
                "mode": "live",
                "initial_cash": 100000.0,
                "start": "2026-11-20",
                "universe": {},
                "costs": {},
                "strategy": {},
                "risk": {},
                "sim": {},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return folder


def _invoke(args):
    from quant.ops.cli import app

    return CliRunner().invoke(app, args)


def test_reconnect缺QMT_CONFIRM被拒(quant_home, monkeypatch):
    _write_execution(quant_home)
    _write_control(quant_home)
    _make_live_account(quant_home)
    monkeypatch.delenv("QMT_CONFIRM", raising=False)
    out = _invoke(["channel-reconnect", "live1"])
    assert out.exit_code == 1
    assert "QMT_CONFIRM" in out.output


def test_reconnect总闸关闭被拒(quant_home, monkeypatch):
    _write_execution(quant_home)
    _write_control(quant_home, master={"enabled": False})
    _make_live_account(quant_home)
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    out = _invoke(["channel-reconnect", "live1"])
    assert out.exit_code == 1
    assert "量化总开关关闭" in out.output


def test_reconnect账户开关关闭被拒(quant_home, monkeypatch):
    _write_execution(quant_home)
    _write_control(quant_home, master={}, stages={}, account__live1={"enabled": False})
    _make_live_account(quant_home)
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    out = _invoke(["channel-reconnect", "live1"])
    assert out.exit_code == 1
    assert "config/control.toml" in out.output and "live1" in out.output


def test_reconnect执行环节关闭被拒(quant_home, monkeypatch):
    _write_execution(quant_home)
    _write_control(quant_home, master={}, stages={"execution": False})
    _make_live_account(quant_home)
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    out = _invoke(["channel-reconnect", "live1"])
    assert out.exit_code == 1
    assert "stages.execution" in out.output


def test_reconnect自动执行未开启被拒(quant_home, monkeypatch):
    _write_execution(quant_home, enabled=False)
    _write_control(quant_home, master={}, stages={})
    _make_live_account(quant_home)
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    out = _invoke(["channel-reconnect", "live1"])
    assert out.exit_code == 1
    assert "[auto_trade].enabled" in out.output


def test_reconnectqmt段缺path被拒(quant_home, monkeypatch):
    target = _write_execution(quant_home)
    text = target.read_text(encoding="utf-8").replace(
        f'path = "{(quant_home / "userdata_mini").as_posix()}"', 'path = ""'
    )
    target.write_text(text, encoding="utf-8")
    _write_control(quant_home, master={}, stages={})
    _make_live_account(quant_home)
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    out = _invoke(["channel-reconnect", "live1"])
    assert out.exit_code == 1
    assert "path" in out.output


def test_reconnect闸门全开但非交易时段被拒(quant_home, monkeypatch):
    _write_execution(quant_home)
    _write_control(quant_home, master={}, stages={})
    _make_live_account(quant_home)
    (quant_home / "userdata_mini").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    # 午休：撤单窗口两头都宽，但 11:30–13:00 一律拒绝（fail-closed）
    monkeypatch.setattr(
        "quant.live.window.utc_now", lambda: datetime(2026, 11, 20, 12, 30, tzinfo=BJT)
    )
    out = _invoke(["channel-reconnect", "live1"])
    assert out.exit_code == 1
    assert "不在撤单允许的时段内" in out.output
    # 产生点 7：命令行这一层被闸门拦下也要留一条告警——这条命令以后是计划任务敲的，红字没人看
    store = alerts.alerts_path()
    assert store.is_relative_to(quant_home), "告警要落在 QUANT_HOME 里，不许碰项目真实目录"
    new = [r for r in alerts.read_lines() if r.get("op") == "new"]
    assert [r["key"] for r in new] == ["gate_blocked/live1/cancel"], new
    assert new[0]["level"] == "error" and new[0]["account"] == "live1"
    assert "撤单被闸门拒绝" in new[0]["title"]
    assert "不在撤单允许的时段内" in new[0]["body"]


def test_reconnect日历不知道今天是不是交易日也被拒(quant_home, monkeypatch):
    """时段闸门 fail-closed：日历覆盖不到就拒绝，绝不"不知道就当可以"。"""
    from quant.data import calendar

    _write_execution(quant_home)
    _write_control(quant_home, master={}, stages={})
    _make_live_account(quant_home)
    (quant_home / "userdata_mini").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    monkeypatch.setattr(
        "quant.live.window.utc_now", lambda: datetime(2026, 11, 20, 10, 0, tzinfo=BJT)
    )
    calendar.calendar_path().unlink()
    calendar._load.cache_clear()
    out = _invoke(["channel-reconnect", "live1"])
    assert out.exit_code == 1
    assert "确认不了" in out.output
    calendar._load.cache_clear()


def test_reconnect成功做一次对账且不报新单(quant_home, monkeypatch, tmp_path):
    """四道闸门全开 + 交易时段内：新建通道（一次 connect）、全量对账、order_stock 零调用。"""
    import types

    _write_execution(quant_home)
    _write_control(quant_home, master={}, stages={})
    folder = _make_live_account(quant_home)
    (quant_home / "userdata_mini").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    monkeypatch.setattr(
        "quant.live.window.utc_now", lambda: datetime(2026, 11, 20, 10, 0, tzinfo=BJT)
    )

    fake = fxq.XtQuantTrader(path="fake", session_id=4242)
    pkg = types.ModuleType("xtquant")
    xttrader = types.ModuleType("xtquant.xttrader")
    # 命令内部会自己 XtQuantTrader(path, session_id)：把构造器换成返回同一个 fake，
    # 这样 connect_calls / order_stock_calls 数的就是重连真正走过的那次连接
    xttrader.XtQuantTrader = lambda path, session_id: fake
    pkg.xttrader = xttrader
    xttypes = types.ModuleType("xtquant.xttype")
    xttypes.StockAccount = fxq.StockAccount
    pkg.xttype = xttypes
    monkeypatch.setitem(sys.modules, "xtquant", pkg)
    monkeypatch.setitem(sys.modules, "xtquant.xttrader", xttrader)
    monkeypatch.setitem(sys.modules, "xtquant.xttype", xttypes)

    # 先手工挂一张未决委托，重连后的对账才有东西可问
    from quant.live import order as om

    cid = f"live1/{DAY:%Y-%m-%d}/001@deadbeef"
    remark = qmt_module.make_remark(cid)
    order = om.Order(
        client_order_id=cid,
        account="live1",
        trade_date=str(DAY),
        symbol="510300.SH",
        side="buy",
        quantity=1000,
        price=4.0,
    )
    oid = fake.add_order(
        stock_code="510300.SH",
        order_type=fxq.STOCK_BUY,
        order_volume=1000,
        price=4.0,
        strategy_name="quant",
        order_remark=remark,
        status=fxq.STATUS_SUCCEEDED,
    )
    fake.orders[oid].traded_volume = 1000
    fake.orders[oid].traded_price = 4.0
    # 账本上的外部号与柜台编号一致（oid 由 fake 的计数器给，不写死）
    om.append_order(
        om.orders_path(folder, DAY), order.transition("submitted", external_order_id=str(oid))
    )

    out = _invoke(["channel-reconnect", "live1", "--date", "2026-11-20"])
    assert out.exit_code == 0, out.output
    assert fake.connect_calls == 1, "重连只允许一次 connect（U1 硬约束：不自动重连）"
    assert fake.order_stock_calls == 0, "重连不许报出任何新委托"
    orders = om.read_orders(om.orders_path(folder, DAY))
    assert orders[cid].status == "filled"
    assert "重连成功" in out.output


def test_reconnect输出里的方括号不被rich吃掉(quant_home, monkeypatch):
    """`[qmt]`、`[auto_trade]` 这类段名是 rich 的样式标记，动态文本必须 markup=False。"""
    _write_execution(quant_home, enabled=False)
    _write_control(quant_home, master={}, stages={})
    _make_live_account(quant_home)
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    out = _invoke(["channel-reconnect", "live1"])
    assert "[auto_trade].enabled" in out.output


def test_reconnect后队列恢复可用(quant_home, tmp_path, trader):
    """新通道实例 = 新队列：断线期间攒下的推送被留痕取走，之后仍可继续收新推送。"""
    store = quant_home / "alerts" / "test.jsonl"
    old = _chan(trader, tmp_path)
    ack = old.submit(_req())
    oid = int(ack.external_id)
    trader.fill(oid, 1000, 4.0)
    trace = ChannelTrace(old.account_id, trade_day=DAY, alert_path=store)
    trace.drain(old)
    before = len(_rows(ct.channel_messages_path(ACCOUNT, DAY)))
    trader.push_disconnected()
    trace.drain(old)
    assert trader.connect_calls == 1, "断线后适配器绝不能自己 connect"

    fresh = _chan(trader, tmp_path)  # 显式重连：新建实例
    assert fresh.connected is True
    assert fresh.heartbeat() is True
    req = _req(cid="paper1/2026-11-20/002@abcdef12")
    second = fresh.submit(req)
    assert second.status == "accepted"
    fresh.trader.fill(int(second.external_id), 1000, 4.0)
    trace.drain(fresh)
    rows = _rows(ct.channel_messages_path(ACCOUNT, DAY))
    assert len(rows) > before
    assert rows[-1]["kind"] == "message"
    assert rows[-1]["payload"]["client_order_id"] == "paper1/2026-11-20/002@abcdef12"


def test_reconnect装配失败退出码1(quant_home, monkeypatch):
    """闸门都开、时段也对，但 path 指向不存在的目录：装配失败要说清并退出 1，不 traceback。"""
    _write_execution(quant_home)
    _write_control(quant_home, master={}, stages={})
    _make_live_account(quant_home)
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    monkeypatch.setattr(
        "quant.live.window.utc_now", lambda: datetime(2026, 11, 20, 10, 0, tzinfo=BJT)
    )
    out = _invoke(["channel-reconnect", "live1"])
    assert out.exit_code == 1
    assert "装配失败" in out.output


def test_reconnect通道仍不可用时退出码1(quant_home, tmp_path, trader, monkeypatch):
    """重连后 heartbeat 说没连着：不做对账、给 error、退出码 1。"""
    cfg = ex.ExecutorConfig(
        enabled=True,
        mode="live",
        qmt=ex.QmtConfig(
            path=(tmp_path / "userdata_mini").as_posix(), session_id=1, account=ACCOUNT
        ),
    )
    ch = _chan(trader, tmp_path)
    executor = ex.Executor(cfg, channel=ch, alert_path=quant_home / "a.jsonl")
    trader.fail_connect = True
    trader.connected = False
    result = executor.reconnect(tmp_path, DAY)
    assert result.error and "heartbeat" in result.error
    assert result.reconciled == [] and result.unresolved == []
    assert trader.order_stock_calls == 0


def test_默认配置下不发网络(quant_home, tmp_path, trader, monkeypatch):
    """config/notify.toml 的 enabled=false 是默认值：接线产生的告警一次网络调用都不许有。"""
    import urllib.request

    def no_network(*args, **kwargs):
        raise AssertionError("测试里不许联网")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    ch = _chan(trader, tmp_path)
    trace = ChannelTrace(ch.account_id, trade_day=DAY, alert_path=quant_home / "a.jsonl")
    trace.report([f"成交推送积压到 {PUSH_QUEUE_MAX} 条，最旧的已被丢弃——上层一直没取（drain_*）"])
    trader.push_disconnected()
    trace.drain(ch)
    assert alerts.read_lines(quant_home / "a.jsonl")


# ---------------------------------------------------------------- 闸门拒绝转告警（产生点 7）


def test_时段闸门拒了报单也变成告警(quant_home, tmp_path, trader):
    """R7 的 fail-closed 时段闸门把报单拦下来时，红字只打在终端上；计划任务敲的就没人看见了。"""
    store = quant_home / "alerts" / "test.jsonl"
    executor, ch = _executor(trader, tmp_path, clock=lambda: _at(20, 0), alert_path=store)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    assert result.error and "时段" in result.error, result.error
    assert trader.order_stock_calls == 0, "闸门拦下来必须真的没碰柜台"
    new = [r for r in alerts.read_lines(store) if r.get("op") == "new"]
    assert [r["key"] for r in new] == ["gate_blocked/paper1/submit"], new
    assert new[0]["level"] == "error"
    assert new[0]["account"] == "paper1"
    assert "报单被闸门拒绝" in new[0]["title"]
    assert "auto-run" in new[0]["body"], "告警要给出下一步，而不是只说被拒了"


def test_撤单被时段闸门拦住也变成告警(quant_home, tmp_path, trader):
    """真实通道的撤单被闸门拦下时不抛异常（返回拒撤），告警只能挂在那条回执上。

    用另一把时钟的通道做对账：报单窗口 09:30–14:57，撤单窗口更宽但不含午休，
    所以 12:30 这一刻"单子还在、撤不动"。
    """
    store = quant_home / "alerts" / "test.jsonl"
    executor, ch = _executor(trader, tmp_path, alert_path=store)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 300, 4.0, settle=False)  # 部分成交，剩 700 未决
    executor.channel = _chan(trader, tmp_path, clock=lambda: _at(12, 30))
    reconciled = executor.reconcile(tmp_path, DAY, unresolved_policy="cancel")
    assert reconciled.unresolved, "撤不动就该留成未决，不能假装收回来了"
    new = [r for r in alerts.read_lines(store) if r.get("op") == "new"]
    assert [r["key"] for r in new] == ["gate_blocked/paper1/cancel"], new
    assert "撤单被闸门拒绝" in new[0]["title"]


def test_柜台自己的拒单不当成闸门拒绝(quant_home, tmp_path, trader):
    """模拟通道的拒单、同委托号内容冲突这些不是闸门拦的，报成 error 就是每跑一次演练攒一条假警报。"""
    from quant.live.channel import SubmitRefused

    store = quant_home / "alerts" / "test.jsonl"
    executor, ch = _executor(trader, tmp_path, alert_path=store)
    executor._trace_trade_day = DAY
    executor._alert_gate("submit", SubmitRefused("同委托号内容冲突"), name="paper1")
    executor._alert_gate("submit", RuntimeError("柜台返回 -1"), name="paper1")
    assert alerts.read_lines(store) == []
    executor._alert_gate(
        "submit", qmt_module.QmtConfirmMismatch("QMT_CONFIRM 不匹配"), name="paper1"
    )
    new = [r for r in alerts.read_lines(store) if r.get("op") == "new"]
    assert [r["key"] for r in new] == ["gate_blocked/paper1/submit"], new  # fmt: skip


def test_装配门控在命令行这一层拒绝也留告警(quant_home, monkeypatch):
    """`_build_executor` 是人在终端敲的入口，装配失败同样要落进告警文件（同 key 口径）。"""
    from quant.ops import commands_live as cl

    def boom(cfg):
        raise qmt_module.QmtConfirmMismatch("mode=live 需要 QMT_CONFIRM 与 confirm_phrase 一致")

    monkeypatch.setattr(ex, "Executor", boom)
    with pytest.raises(typer.Exit):
        cl._build_executor(None, name="live1", action="submit")
    new = [r for r in alerts.read_lines() if r.get("op") == "new"]
    assert [r["key"] for r in new] == ["gate_blocked/live1/submit"], new
    assert new[0]["level"] == "error"
    assert alerts.alerts_path().is_relative_to(quant_home), "不许写进项目真实目录"


# ---------------------------------------------------------------- 日报「通道留痕」段


def _write_rows(day: date, rows: list[dict]) -> Path:
    path = ct.channel_messages_path(ACCOUNT, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )
    return path


def test_日报留痕段汇总柜台原话与委托(quant_home, tmp_path):
    import pandas as pd

    from quant.live import order as om
    from quant.ops import report
    from quant.paper import ledger

    cid = "paper1/2026-11-20/001@abcdef12"
    _write_rows(
        DAY,
        [
            {"kind": "message", "account": ACCOUNT, "time": "t", "payload":
             {"client_order_id": cid, "quantity": 300, "price": 4.0}},
            {"kind": "status", "account": ACCOUNT, "time": "t", "payload":
             {"client_order_id": cid, "status": "partial"}},
            {"kind": "info", "account": ACCOUNT, "time": "t", "payload": {"type": "asset", "data": {"available": 1}}},
        ],
    )  # fmt: skip
    path = om.orders_path(ledger.account_dir("paper1"), DAY)
    om.append_order(
        path,
        om.Order(
            client_order_id=cid, account="paper1", trade_date="2026-11-20", symbol="510300.SH",
            side="buy", quantity=1000, price=4.0, status="partial", filled_quantity=300,
            external_order_id="1001",
        ),
    )  # fmt: skip
    html = report._channel_html("paper1", pd.Timestamp(DAY))
    assert "通道留痕" in html
    assert html.count("<table") == 3, "推送汇总、委托、柜台原话三张表"
    assert ACCOUNT in html and cid in html
    assert "1001" in html
    assert "partial" in html
    # 未决委托要当场点出来（柜台没推到终态，第二天就查无此事）
    assert "不在终态" in html
    # 有成交但留痕里没有成交推送 → 缺口提示（这里 payload 里的委托号是有推的，不该出现）
    assert "账面上有成交、留痕里却没有" not in html


def test_日报留痕段指出成交记进了账面却没收到推送(quant_home, tmp_path):
    import pandas as pd

    from quant.live import order as om
    from quant.ops import report
    from quant.paper import ledger

    cid = "paper1/2026-11-20/002@abcdef12"
    _write_rows(
        DAY,
        [{"kind": "status", "account": ACCOUNT, "time": "t", "payload": {"status": "filled"}}],
    )
    om.append_order(
        om.orders_path(ledger.account_dir("paper1"), DAY),
        om.Order(
            client_order_id=cid, account="paper1", trade_date="2026-11-20", symbol="510300.SH",
            side="buy", quantity=1000, price=4.0, status="filled", filled_quantity=1000,
            external_order_id="1002",
        ),
    )  # fmt: skip
    html = report._channel_html("paper1", pd.Timestamp(DAY))
    assert "账面上有成交、留痕里却没有" in html and cid in html
    assert "不在终态" not in html, "全部终态就别再喊未决"


def test_日报留痕段空态说清今天什么都没留下(quant_home, tmp_path):
    import pandas as pd

    from quant.ops import report

    html = report._channel_html("paper1", pd.Timestamp(DAY))
    assert "通道留痕" in html
    assert "既没有报出委托，也没有取到柜台推送" in html
    assert "<table" not in html, "没有内容就不要摆三张空表骗人"
