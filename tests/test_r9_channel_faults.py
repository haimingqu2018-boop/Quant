"""第 9 轮 §6：柜台接口自己不守约的时候，系统站在哪一边。

这一文件的对手不是自己的代码，而是 **xtquant 的行为**：查询返 None、推送重复、推送比查询旧、
撤单返回 0 却没撤成、subscribe 失败、队列挤爆。口径全部对着 `review/U1_broker_api_facts.md` 与
`src/quant/live/qmt.py`、`src/quant/live/executor.py` 核实过，三条总原则：

1. **柜台表（同步查询）是权威，推送只是观测**（U1 §1.4：所有推送排在同一个单线程池里，
   顺序并不保证比同步查询新）。所以重复推送不能把成交翻倍，旧推送不能让状态倒退。
2. **"不知道"不等于"没有"，也不等于"成交了"**：`query_stock_orders` 返 None 时空与失败分不开
   （U1 §2.1），这笔只能留在未决，不许进任何终态。
3. **不自动重连**是硬约束（U1 §1.1 + 官方 FAQ 的 3 秒间隔）：`heartbeat()` 只读旗标，
   任何时候都不许顺手 `connect()`。

与 R7/R8 的分工：`test_r7_qmt.py`/`test_r7_qmt_rework2.py` 钉的是接口口径的基础契约
（connect 任意非 0、unknown 回执、remark 匹配、撤单在途、队列有界），`test_r8_channel.py` 钉的是
留痕与告警的接线。这里只补它们没演的**对抗形状**：重复推送、旧推送、查询整段失灵、
柜台先说撤单成功后说全成、闸门"不该响的一面"。

全部用 `tests/fake_xtquant.py`，真柜台一行代码都不碰、不联网；`quant_home` 把 QUANT_HOME 指到
临时目录，留痕与告警都落在临时目录里。**live 模式仍然只有这些离线契约测试**——现场没实测过的东西
（无响应会不会永久阻塞、非交易时段柜台怎么处理）不假装已经通过（规格 §6 清单第 2、3、12 项）。
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_xtquant as fxq  # noqa: E402

from quant.live import channel_trace as ct  # noqa: E402
from quant.live import executor as ex  # noqa: E402
from quant.live import order as om  # noqa: E402
from quant.live import qmt as qmt_module  # noqa: E402
from quant.live.channel import OrderRequest  # noqa: E402
from quant.live.qmt import (  # noqa: E402
    PUSH_QUEUE_MAX,
    XT_CANCELED,
    XT_JUNK,
    XT_PART_CANCEL,
    XT_PART_SUCC,
    XT_REPORTED,
    XT_SUCCEEDED,
    Disconnected,
    IdempotencyConflict,
    OrderStateUnknown,
    QmtChannel,
    QmtSubscribeError,
)
from quant.ops import alerts  # noqa: E402

BJT = timezone(timedelta(hours=8))
PHRASE = qmt_module.DEFAULT_CONFIRM_PHRASE
DAY = date(2026, 11, 20)
ACCOUNT = "1000000365"


def _at(hour: int, minute: int) -> datetime:
    return datetime(DAY.year, DAY.month, DAY.day, hour, minute, tzinfo=BJT)


def _clock_ok() -> datetime:
    return _at(10, 0)


def _trading(_day: date) -> bool:
    return True


def _chan(trader, tmp_path, *, clock=_clock_ok, account=ACCOUNT, session_id=42, **kw) -> QmtChannel:
    path = tmp_path / "userdata_mini"
    path.mkdir(exist_ok=True)
    return QmtChannel(
        account=account,
        path=str(path),
        session_id=session_id,
        confirm_phrase=PHRASE,
        trader=trader,
        clock=clock,
        trading_day=_trading,
        **kw,
    )  # fmt: skip


def _req(cid="paper1/2026-11-20/001@abcdef12", price=4.0, qty=1000, symbol="510300.SH"):
    return OrderRequest(client_order_id=cid, symbol=symbol, side="buy", quantity=qty, price=price)


def _ticket(qty: int = 1000, price: float = 4.0):
    from quant.execution.ticket import Ticket, TicketLine

    return Ticket(
        account="paper1",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine("510300.SH", "沪深300", "buy", qty, price, price, qty * price)],
    )


@pytest.fixture(autouse=True)
def _留痕写进临时目录(quant_home):
    """执行器会把柜台推送落盘到 `QUANT_HOME/runs/live/<资金账号>/<日>/`（R8 §5.1）。

    不指临时目录就会把假柜台的推送写进仓库的 runs/：污染真实留痕，用例之间还互相看得见。
    """
    return quant_home


@pytest.fixture
def trader(monkeypatch):
    """假柜台。构造 QmtChannel 要 QMT_CONFIRM 与 confirm_phrase 一致，本文件的用例都在
    "闸门全开"的前提下观察柜台耍赖，所以这里把环境变量摆好。
    """
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    return fxq.XtQuantTrader(path="fake", session_id=42)


def _executor(trader, tmp_path, *, clock=_clock_ok, alert_path=None, **cfgkw):
    ch = _chan(trader, tmp_path, clock=clock)
    cfg = ex.ExecutorConfig(
        enabled=True,
        mode="live",
        qmt=ex.QmtConfig(
            path=(tmp_path / "userdata_mini").as_posix(), session_id=1, account=ACCOUNT
        ),
        **cfgkw,
    )  # fmt: skip
    return ex.Executor(cfg, channel=ch, alert_path=alert_path), ch


def _book(account_dir: Path, cid: str):
    return om.read_orders(om.orders_path(account_dir, DAY))[cid]


def _log_rows(account_dir: Path) -> list[dict]:
    """订单日志的原始行（一行 = 一次落盘的状态），用来数"同一个转换出现了几遍"。"""
    text = om.orders_path(account_dir, DAY).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _steps(account_dir: Path, to: str) -> list[dict]:
    """订单日志里"最后一步转换是 → to"的那些行。pending 行没有转换，跳过。"""
    return [
        row for row in _log_rows(account_dir) if row["events"] and row["events"][-1]["to"] == to
    ]


def _rows(store: Path) -> list[dict]:
    return [r for r in alerts.read_lines(store) if r.get("op") == "new"]


def _trace_rows(kind: str) -> list[dict]:
    path = ct.channel_messages_path(ACCOUNT, DAY)
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip() and kind in line]


# ---------------------------------------------------------------- 查询整段失灵（§6 第 1 条）


def test_查询返None时什么都不能断定_委托停在原状等下一次问(trader, tmp_path):
    """U1 §2.1：None 既可能是"当日没有委托"也可能是"查询失败"，接口没有给区分的手段。

    所以这一笔只能保持原样：不进终态、不猜"没报出去"、也不猜"成交了"。默认策略是 block，
    收盘对账也只会把它列进 unresolved，而不是趁人不在时替它做决定。
    """
    executor, ch = _executor(trader, tmp_path)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 400, 4.0)
    assert _book(tmp_path, cid).status == "accepted"

    trader.fail_query_none = True
    unknown = ch.query(cid)
    assert unknown.status == "unknown", unknown
    assert "query_stock_orders" in unknown.reason and "无法区分" in unknown.reason, unknown.reason
    assert unknown.filled_quantity == 0, "查不到却把成交量报出来了"

    after = executor.poll(tmp_path, DAY)
    assert {o.client_order_id: o.status for o in after}[cid] == "accepted", after
    assert not _book(tmp_path, cid).is_terminal, "查询失败被当成了终态"

    reconciled = executor.reconcile(tmp_path, DAY)  # 默认 block
    assert [o.client_order_id for o in reconciled.unresolved] == [cid], reconciled
    assert reconciled.reconciled == [], reconciled
    assert trader.cancel_calls == 0, "查不清的情况下 block 策略却动了撤单"

    trader.fail_query_none = False
    recovered = {o.client_order_id: o for o in executor.poll(tmp_path, DAY)}[cid]
    assert recovered.status == "partial" and recovered.filled_quantity == 400, (
        recovered,
        "查询恢复之后该看见的那笔成交没看见",
    )


# ---------------------------------------------------------------- 推送重复（§6 第 2 条）


def test_同一笔成交推三次_留痕三条都在_记账只认一次(trader, tmp_path):
    """网络重传、断线补发都会把同一条成交推好几遍（U1 §1.4 的排队口径）。

    留痕侧故意不去重：柜台说过三次就留三行，这是 R8 定的"只追加"设计。
    记账侧必须只认一次——`_map_status` 的成交量来自同步查询，不是推送累加。
    规格 §6 说的"journal 里这笔成交只有一行"，在这一层落在订单日志上：
    进 partial 的转换只许出现一次，已成交量停在 400 而不是 1200。
    """
    executor, _ch = _executor(trader, tmp_path)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)

    trader.fill(oid, 400, 4.0)
    trader.push_trade()
    trader.push_trade()

    orders = executor.poll(tmp_path, DAY)
    booked = {o.client_order_id: o for o in orders}[cid]
    assert booked.status == "partial" and booked.filled_quantity == 400, booked
    assert booked.avg_fill_price == pytest.approx(4.0), booked

    partial_steps = _steps(tmp_path, "partial")
    assert len(partial_steps) == 1, f"同一笔成交被记了 {len(partial_steps)} 遍：{partial_steps}"
    assert partial_steps[0]["filled_quantity"] == 400, partial_steps

    # 再来一次 poll：查询没变，就不该多出任何一条转换
    before = len(_log_rows(tmp_path))
    executor.poll(tmp_path, DAY)
    assert len(_log_rows(tmp_path)) == before

    messages = [r for r in _trace_rows('"kind": "message"') if r["kind"] == "message"]
    assert len(messages) == 3, f"柜台的三次成交推送在留痕里该是三条：{len(messages)}"
    assert {m["payload"]["quantity"] for m in messages} == {400}, messages


# ---------------------------------------------------------------- 推送乱序 / 先于查询（§6 第 3 条）


def test_旧推送不能让状态倒退_疑点里说清是顺序问题(trader, tmp_path):
    """推送排在单线程池里，不保证比同步查询新（U1 §1.4）；柜台还会主动重发旧消息。

    两种形状都要认出来，并且只是"认出来"：状态与成交量一律以查询为准。
    ① 部成 400 之后推来一条"已报、成交 0"；
    ② 已成 1000 之后推来一条"部成 400"。
    """
    executor, _ch = _executor(trader, tmp_path)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)

    trader.fill(oid, 400, 4.0)
    trader.push_order_snapshot(oid, status=XT_REPORTED, traded_volume=0, traded_price=0.0)
    first = {o.client_order_id: o for o in executor.poll(tmp_path, DAY)}[cid]
    assert first.status == "partial" and first.filled_quantity == 400, first
    assert any("推送顺序异常" in a and "400 倒退到 0" in a for a in executor.anomalies), (
        executor.anomalies
    )

    trader.fill(oid, 600, 4.0)  # 柜台表：1000 份、已成（56）
    trader.push_order_snapshot(oid, status=XT_PART_SUCC, traded_volume=400)
    second = {o.client_order_id: o for o in executor.poll(tmp_path, DAY)}[cid]
    assert second.status == "filled" and second.filled_quantity == 1000, second
    assert any("先收到 56" in a and "又收到 55" in a for a in executor.anomalies), (
        executor.anomalies
    )

    # 本地状态机本来就不接受倒退：partial → accepted 是非法转换，qmt 之外的任何调用方也越不过去
    with pytest.raises(om.IllegalTransition):
        second.transition("accepted")


def test_状态机自己也不给倒退留后门(trader, tmp_path):
    """终态是终态：就算柜台后来推来一句"还在挂着"，本地也不许把它从终态拉回来。"""
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req())
    cid = ack.client_order_id
    oid = int(ack.external_id)
    trader.fill(oid, 1000, 4.0)
    assert ch.query(cid).status == "filled"

    trader.push_order_snapshot(oid, status=XT_REPORTED, traded_volume=0)
    assert ch.query(cid).status == "filled", "推送把柜台表也带旧了？权威该是查询"
    rows = ch.drain_status()
    assert rows[-1]["status"] == "accepted", rows  # 留痕保留柜台原话，不粉饰
    notes = ch.drain_anomalies()
    assert any("推送顺序异常" in n for n in notes), notes


# ---------------------------------------------------------------- 撤单返回 0（§6 第 4 条）


def test_撤单指令发出去后柜台说撤不动已成交的部分保住(trader, tmp_path):
    """U1 §1.3：返回 0 只代表"撤单指令成功发出"，撤没撤成看后续状态。

    这正是 `pending_cancel` 那条路径存在的理由——对账不能因为 rc==0 就把单子划成已撤。
    这里让柜台先拒（推 on_cancel_error"已成交不可撤"），再把委托表最终落实成"已成"，
    要求系统跟着柜台走：终态 filled、成交量 1000，而不是 cancelled、成交 0。
    """
    executor, _ch = _executor(trader, tmp_path)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 300, 4.0)

    first = executor.reconcile(tmp_path, DAY, unresolved_policy="cancel")
    assert [o.client_order_id for o in first.unresolved] == [cid], first
    assert any("撤单回执 pending" in a for a in first.anomalies), first.anomalies
    assert trader.cancel_calls == 1

    trader.push_cancel_error(oid, "已成交不可撤")
    trader.set_order_state(oid, XT_SUCCEEDED, traded_volume=1000, traded_price=4.0)
    second = executor.reconcile(tmp_path, DAY, unresolved_policy="cancel")
    booked = _book(tmp_path, cid)
    assert booked.status == "filled", booked
    assert booked.filled_quantity == 1000 and booked.avg_fill_price == pytest.approx(4.0), booked
    assert [o.client_order_id for o in second.reconciled] == [cid], second
    assert second.unresolved == [], second
    assert trader.cancel_calls == 1, "已经终态了还补发撤单"


def test_部撤落地时柜台的成交量不会被撤单抹掉(trader, tmp_path):
    """52→53（部成待撤→部撤）带着已成交数量：只写本地值的话这 300 份就从账面上消失了。"""
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req())
    oid = int(ack.external_id)
    trader.fill(oid, 300, 3.9)
    cancel = ch.cancel(ack.client_order_id)
    assert cancel.status == "pending", cancel
    assert trader.orders[oid].status == qmt_module.XT_PARTSUCC_CANCEL

    trader.set_order_state(oid, XT_PART_CANCEL, traded_volume=300, traded_price=3.9)
    status = ch.query(ack.client_order_id)
    assert status.status == "cancelled" and status.filled_quantity == 300, status


# ---------------------------------------------------------------- 连接与订阅（§6 第 5 条）


def test_subscribe失败时不补connect_失败理由说清是订阅这一步(trader, tmp_path):
    """R7 已经把"connect 任意非 0 都拒绝启动"钉住了；这里钉另一半：订阅失败。

    构造失败之后适配器不许"再试一次"——官方同一 session 两次 connect 之间要隔 3 秒以上
    （U1 §5.1），自作主张重试会把下一次真正的连接也拖失败。
    """
    trader.fail_subscribe = True
    with pytest.raises(QmtSubscribeError) as exc:
        _chan(trader, tmp_path)
    assert "subscribe" in str(exc.value) and "订阅" in str(exc.value), exc.value
    assert trader.connect_calls == 1, (
        f"构造失败之后适配器自己又补了 connect：{trader.connect_calls}"
    )
    assert trader.connected is True, "fake 的 connect 该是成功的，失败只发生在订阅这一步"


def test_断线期间报单被拒且一次都不重连(trader, tmp_path):
    """硬约束：`heartbeat()` 不等于重连，`submit` 也不等于"顺便连一下"。"""
    ch = _chan(trader, tmp_path)
    assert trader.connect_calls == 1
    oid = int(ch.submit(_req()).external_id)
    assert oid > 0

    trader.push_disconnected()
    assert ch.heartbeat() is False
    assert ch.heartbeat() is False
    assert trader.connect_calls == 1, "heartbeat 把 connect 偷偷调了"
    with pytest.raises(Disconnected):
        ch.submit(_req(cid="paper1/2026-11-20/002@abcdef12"))
    with pytest.raises(Disconnected):
        ch.query("paper1/2026-11-20/002@abcdef12")
    assert trader.connect_calls == 1
    assert trader.order_stock_calls == 1, "断线期间还把新单报出去了"


# ---------------------------------------------------------------- 闸门该响与不该响（§6 第 8 条）


def test_三重开关关着时反复跑命令_gate_blocked一条都不新增(trader, tmp_path):
    """R8 写进操作手册的承诺：`stages.execution` 没开是常态，不是异常，不该天天报警。

    同一份清单连敲三次：一次柜台调用都不许有、订单日志不许落 pending
    （落了下次就会把这笔当成"已经在柜台挂着"），告警文件里一条 gate_blocked 都不许多出来。
    """
    store = tmp_path / "gate_off_alerts.jsonl"
    executor, _ch = _executor(trader, tmp_path, alert_path=store)
    for _ in range(3):
        result = executor.submit_ticket(
            _ticket(), tmp_path, nav=1e6, targets={}, gate_open=False,
            gate_reason="stages.execution 是关的",
        )  # fmt: skip
        assert result.blocked_by_gate == ["stages.execution 是关的"], result
        assert result.submitted == [], result
    assert trader.order_stock_calls == 0
    assert not om.orders_path(tmp_path, DAY).exists(), "闸门没过却把委托写进了订单日志"
    assert alerts.read_lines(store) == [], _rows(store)


def test_时段闸门与非交易时段撤单该响的都响(trader, tmp_path):
    """另一半：真的拦下了动作，就必须留下一条能看的告警（R8 已钉 key 与正文，这里补故障叠加）。

    在时段外报单被拦下之后紧接着再敲一次：闸门每响一次都是独立事件，
    但告警按 key 去重（24 小时窗口），人不该被同一条刷屏。
    """
    store = tmp_path / "gate_on_alerts.jsonl"
    executor, _ch = _executor(trader, tmp_path, clock=lambda: _at(20, 0), alert_path=store)
    for _ in range(2):
        result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
        assert result.error and "时段" in result.error, result.error
    assert trader.order_stock_calls == 0, "闸门拦下来必须真的没碰柜台"
    new = _rows(store)
    assert [r["key"] for r in new] == ["gate_blocked/paper1/submit"], new
    assert new[0]["level"] == "error"
    lines = [r for r in alerts.read_lines(store)]
    assert sum(r.get("op") == "bump" for r in lines) == 1, lines  # 第二次合并进同一条

    # 撤单窗口外：柜台侧不抛异常，只返回"指令未发出"，告警 key 与报单分开
    in_hours = _executor(trader, tmp_path, alert_path=store)
    in_hours[0].submit_ticket(_ticket(qty=1000), tmp_path, nav=1e6, targets={}, gate_open=True)
    in_hours[0].channel = _chan(trader, tmp_path, clock=lambda: _at(12, 30))
    blocked = in_hours[0].reconcile(tmp_path, DAY, unresolved_policy="cancel")
    assert blocked.unresolved, blocked
    assert [r["key"] for r in _rows(store)][-1] == "gate_blocked/paper1/cancel", _rows(store)


# ---------------------------------------------------------------- 留痕写不下去（§6 第 7 条）


def test_推送队列挤爆与断线各响一次_委托状态一个字不变(trader, tmp_path):
    """队列有界是 R7 的设计，满了丢最旧的并记一句疑点（不能无上限攒内存）。

    这一条要的是接线后的完整后果：疑点变成告警（`channel_overflow/<账号>/<队列>` warn、
    `channel_disconnected/<账号>` error），**而执行结果里的委托状态一个字都不许多**。
    """
    store = tmp_path / "overflow_alerts.jsonl"
    executor, ch = _executor(trader, tmp_path, alert_path=store)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 400, 4.0)

    for _ in range(PUSH_QUEUE_MAX + 50):
        trader.push_order_snapshot(oid, status=XT_PART_SUCC, traded_volume=400)
    orders = executor.poll(tmp_path, DAY)
    booked = {o.client_order_id: o for o in orders}[cid]
    assert booked.status == "partial" and booked.filled_quantity == 400, booked
    keys = {r["key"]: r["level"] for r in _rows(store)}
    assert "channel_overflow/1000000365/柜台状态推送" in keys, keys
    assert keys["channel_overflow/1000000365/柜台状态推送"] == "warn", keys

    trader.push_disconnected()
    again = executor.submit_ticket(_ticket(), tmp_path, nav=2e6, targets={}, gate_open=True)
    assert again.error and "断线" in again.error, again
    assert trader.order_stock_calls == 1, "断线期间又报出一笔新单"
    keys = {r["key"]: r["level"] for r in _rows(store)}
    assert keys.get("channel_disconnected/1000000365") == "error", keys
    assert _book(tmp_path, cid).status == "partial", "断线把已经查到的委托状态改掉了"


def test_留痕文件写坏时只少一份留痕_委托与告警照旧(trader, tmp_path):
    """留痕目录被占成一个文件（现场最常见的"写不下去"）：不许把命令拖崩。"""
    blocker = ct.live_runs_dir() / ACCOUNT
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("这不是目录", encoding="utf-8")

    executor, _ch = _executor(trader, tmp_path)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 1000, 4.0)
    orders = {o.client_order_id: o for o in executor.poll(tmp_path, DAY)}[cid]
    assert orders.status == "filled" and orders.filled_quantity == 1000, orders
    notes = executor.anomalies
    assert any("通道留痕没写进去" in n for n in notes), notes


# ---------------------------------------------------------------- 重启之后（§5 与 §6 的交界）


def test_新通道实例先问过柜台之后_同内容不重报_不同内容坚决拒(trader, tmp_path):
    """规格 §5 最后一条在通道侧的落点：缓存是内存里的，柜台表才是当日的账。

    `query()` 会把重启后缺失的缓存按柜台记录补齐（`_ack_from_counter` + `_request_from_order`），
    补齐之后同内容的第二次 submit 走早退分支，不再碰柜台；内容变了则必须先核对再报错，
    绝不复用旧回执——旧回执对应的是旧的量价。
    """
    first = _chan(trader, tmp_path)
    ack = first.submit(_req())
    assert ack.ok and trader.order_stock_calls == 1

    second = _chan(trader, tmp_path, session_id=43)  # 新建实例 = 进程重启
    assert second.trader is trader and second._cache == {}
    rebuilt = second.query(ack.client_order_id)
    assert rebuilt.status == "accepted", rebuilt

    same = second.submit(_req())
    assert same.ok and trader.order_stock_calls == 1, (same, "同内容重报，多报了一张")

    with pytest.raises(IdempotencyConflict):
        second.submit(_req(qty=2000))
    assert trader.order_stock_calls == 1, "内容冲突却把新单报出去了"


def test_柜台查不清这笔时既不复用旧回执也不确认没报出去(trader, tmp_path):
    """`OrderStateUnknown` 是最糟的中间态：只能停下来让人去查，不能假装成功。"""
    first = _chan(trader, tmp_path)
    ack = first.submit(_req())
    second = _chan(trader, tmp_path, session_id=44)
    second.query(ack.client_order_id)  # 重启后按柜台补齐，本地有了这笔的记录
    trader.fail_query_none = True
    with pytest.raises(OrderStateUnknown) as exc:
        second.submit(_req(qty=2000))
    assert trader.order_stock_calls == 1
    assert "人工" in str(exc.value) and "order-status" in str(exc.value), exc.value


def test_全新通道实例没查过柜台时同委托号仍会重报_护栏在订单日志(trader, tmp_path):
    """把 R9 §5 的设计讲清楚：通道自己**不**在 submit 前问柜台，去重靠盘上的订单日志。

    这不是缺陷修复的目标（每个新实例都先查一遍柜台，会把 3 秒连接间隔和查询成本一起拖进来），
    但它必须被人看见：`submit-order`/`auto-run` 每次都新建通道实例，所以真正挡住重复报单的是
    `orders/<日>.jsonl` 里的 client_order_id（`test_r9_idempotency.py` 钉的就是那条路）。
    这里把"绕过那一层会怎样"钉成用例，防止后面有人以为通道内存靠得住。
    """
    first = _chan(trader, tmp_path)
    first.submit(_req())
    fresh = _chan(trader, tmp_path, session_id=45)
    fresh.submit(_req())
    assert trader.order_stock_calls == 2, "假柜台居然替我们去重了？那 R9 §5 的护栏就白钉"

    # 同一份清单在执行器这一层连跑三次：只有第一笔是新单，后两笔被订单日志拦住
    calls = trader.order_stock_calls
    executor, _ch = _executor(trader, tmp_path)
    run1 = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    assert len(run1.submitted) == 1, run1
    assert trader.order_stock_calls == calls + 1, run1
    for _ in range(2):
        again = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
        assert again.submitted == [] and len(again.skipped_idempotent) == 1, again
    assert trader.order_stock_calls == calls + 1, "订单日志这一层没拦住重复报单"


def test_废单推送不会被当成已受理(trader, tmp_path):
    """57（废单）是终态：柜台报错推送 + 查询回 57，本地必须落成 rejected。"""
    executor, _ch = _executor(trader, tmp_path)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1e6, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    trader.set_order_state(oid, XT_JUNK, status_msg="资金不足")
    trader.push_order_error(oid, "资金不足")
    booked = {o.client_order_id: o for o in executor.poll(tmp_path, DAY)}[cid]
    assert booked.status == "rejected" and booked.is_terminal, booked
    assert booked.filled_quantity == 0, booked


def test_已撤的单子不会被补齐成成功回执(trader, tmp_path):
    """重启后从柜台补齐时，`_ack_from_counter` 不许给一张已经不存在的单子造一个 ok 回执。"""
    first = _chan(trader, tmp_path)
    ack = first.submit(_req())
    oid = int(ack.external_id)
    assert first.cancel(ack.client_order_id).status == "pending"
    trader.set_order_state(oid, XT_CANCELED, status_msg="已撤")

    second = _chan(trader, tmp_path, session_id=46)
    status = second.query(ack.client_order_id)
    assert status.status == "cancelled", status
    assert not second._cache[ack.client_order_id].ack.ok, second._cache[ack.client_order_id].ack
    assert "补齐" in second._cache[ack.client_order_id].ack.reason
