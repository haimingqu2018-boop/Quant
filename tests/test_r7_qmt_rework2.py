"""第 7 轮第二次返工：柜台语义与"柜台说的话有没有人听"。

第一次返工把幂等键、状态映射、只读模式接对了；独立评审仍然给出"不可直接交付"，
剩下的问题集中在两类，本文件逐条钉住：

1. **假柜台太配合**（评审 P2-13）。原来的 fake 把 `cancel_order_stock` 直接写成终态 54、
   `query_stock_trades` 恒返空表、connect 失败返 1。这三处一改，适配器里"撤单在途"
   "成交表与委托表对不上""connect 返回非 0 的其它值"三条分支从来没有被走到过——
   测试绿着，但绿灯是 fake 让出来的。本文件用按 U1 一手口径改过的 fake 走这三条分支。
2. **柜台主动推回来的东西没有出口**（本轮自查发现）。`_status_queue` 只写不读：
   盯盘进程跑久了是无上限内存，而废单/撤单失败这类坏消息会静静躺在队列里，
   日报和终端都看不到。现在它是有界队列，`drain_status()` 是出口（第 8 轮接线消费），
   柜台报错同时转成 anomaly 浮到执行结果。

时段闸门自己的判断在 `tests/test_r7_window.py`，xtquant 接口口径的基础契约在
`tests/test_r7_qmt.py`；本文件只补这两者覆盖不到的第二版行为。
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_xtquant as fxq  # noqa: E402

from quant.live import executor as ex  # noqa: E402
from quant.live import order as om  # noqa: E402
from quant.live import qmt as qmt_module  # noqa: E402
from quant.live.channel import OrderRequest  # noqa: E402
from quant.live.qmt import (  # noqa: E402
    DEFAULT_CONFIRM_PHRASE,
    DEFAULT_STRATEGY_NAME,
    PUSH_QUEUE_MAX,
    XT_CANCELED,
    XT_PART_CANCEL,
    XT_PARTSUCC_CANCEL,
    XT_REPORTED,
    XT_REPORTED_CANCEL,
    XT_SUCCEEDED,
    Disconnected,
    IdempotencyConflict,
    OrderStateUnknown,
    QmtChannel,
    QmtConfigError,
    QmtConnectError,
    UnknownClientOrder,
    make_remark,
)

BJT = timezone(timedelta(hours=8))
PHRASE = DEFAULT_CONFIRM_PHRASE
DAY = date(2026, 11, 20)


@pytest.fixture(autouse=True)
def _留痕写进临时目录(quant_home):
    """第 8 轮起执行器会把柜台推送落盘到 `QUANT_HOME/runs/live/<资金账号>/<日>/`。

    本文件直接驱动执行器（submit/poll/reconcile），不指临时目录就会把假柜台的推送
    写进仓库的 runs/ 里：污染真实留痕，用例之间还互相看得见。
    """
    return quant_home


def _at(hour: int, minute: int) -> datetime:
    return datetime(DAY.year, DAY.month, DAY.day, hour, minute, tzinfo=BJT)


def _clock_ok() -> datetime:
    return _at(10, 0)


def _trading(_day: date) -> bool:
    return True


def _chan(trader, tmp_path, *, clock=_clock_ok, read_only=False, **kw):
    path = tmp_path / "userdata_mini"
    path.mkdir(exist_ok=True)
    return QmtChannel(
        account=kw.pop("account", "1000000365"),
        path=str(path),
        session_id=42,
        confirm_phrase=PHRASE,
        read_only=read_only,
        trader=trader,
        clock=clock,
        trading_day=kw.pop("trading_day", _trading),
        **kw,
    )


def _req(cid="paper1/2026-11-20/001@abcdef12", price=4.0, qty=1000, symbol="510300.SH"):
    return OrderRequest(client_order_id=cid, symbol=symbol, side="buy", quantity=qty, price=price)


@pytest.fixture
def env_confirm(monkeypatch):
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)


@pytest.fixture
def trader():
    return fxq.XtQuantTrader(path="fake", session_id=42)


# ------------------------------------------------------- connect 返回值的其它非 0


@pytest.mark.parametrize("code", [-1, 1, 2, -2])
def test_connect任意非0都拒绝启动(code, env_confirm, tmp_path, trader):
    """U1 §1.1 只写了"失败返回非 0"，没给返回值表——所以适配器不许认识某个具体错误码。

    第一次返工前 fake 固定返 1，正好掩盖了这一类：如果实现写成 `if rc == -1: raise`，
    测试照样绿，真终端返 2 时就直接把没连上的通道当成功用了。
    """
    trader.fail_connect = True
    trader.connect_code = code
    with pytest.raises(QmtConnectError) as blocked:
        _chan(trader, tmp_path)
    message = str(blocked.value)
    assert f"connect 返回 {code}" in message
    # -1 有官方 FAQ 可对上（极简模式/path），别的值只能要求记录原始值
    assert ("极简模式" in message) if code == -1 else ("非 -1" in message)


def test_connect调用次数只有一次(env_confirm, tmp_path, trader):
    """构造阶段 connect 一次；之后任何操作都不许再 connect（U1 硬约束：不自动重连）。"""
    ch = _chan(trader, tmp_path)
    assert trader.connect_calls == 1
    ch.submit(_req())
    ch.query("paper1/2026-11-20/001@abcdef12")
    ch.cancel("paper1/2026-11-20/001@abcdef12")
    ch.heartbeat()
    assert trader.connect_calls == 1


# ------------------------------------------------------- 身份校验必须先于 connect


def test_strategy_name非法时一次connect都没发生(env_confirm, tmp_path, trader):
    with pytest.raises(QmtConfigError):
        _chan(trader, tmp_path, strategy_name="量化轮动")
    assert trader.connect_calls == 0


def test_strategy_name超长同样在构造阶段挡下(env_confirm, tmp_path, trader):
    with pytest.raises(QmtConfigError):
        _chan(trader, tmp_path, strategy_name="x" * (qmt_module.MAX_STRATEGY_NAME_BYTES + 1))
    assert trader.connect_calls == 0


def test_remark前缀多字符在构造阶段挡下(env_confirm, tmp_path, trader):
    with pytest.raises(QmtConfigError):
        _chan(trader, tmp_path, order_remark_prefix="QQ")
    assert trader.connect_calls == 0


# ------------------------------------------------------- 幂等：内容变了怎么办


def test_同委托号改价重报抛冲突且柜台只有一张单(env_confirm, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    ch.submit(_req(price=4.0))
    with pytest.raises(IdempotencyConflict) as blocked:
        ch.submit(_req(price=4.1))
    assert "换新委托号" in str(blocked.value)
    assert trader.order_stock_calls == 1
    assert len(trader.orders) == 1


def test_柜台查不清时宁可不复用旧回执(env_confirm, tmp_path, trader):
    """query 拿不到结论时，既不能说"已经报过了"，也不能说"没报过、再报一次"。"""
    ch = _chan(trader, tmp_path)
    req = _req()
    ch.submit(req)
    trader.fail_query_none = True
    with pytest.raises(OrderStateUnknown) as blocked:
        ch.submit(_req(price=4.1))
    text = str(blocked.value)
    assert "quant order-status" in text and "请人工" in text
    assert trader.order_stock_calls == 1


def test_重启后内容对得上就直接复用柜台补齐的回执(env_confirm, tmp_path, trader):
    cid = "paper1/2026-11-20/007@abcdef12"
    first = _chan(trader, tmp_path)
    first.submit(_req(cid=cid))
    before = trader.order_stock_calls
    second = _chan(trader, tmp_path)  # 新进程：本地缓存是空的
    status = second.query(cid)
    assert status.status == "accepted"
    ack = second.submit(_req(cid=cid))
    assert ack.status == "accepted"
    assert "柜台补齐的回执（不是本地报单的成功确认）" in ack.reason
    assert trader.order_stock_calls == before == 1


def test_补齐的回执对废单不说成功(env_confirm, tmp_path, trader):
    """重启后如果柜台里那张已经是废单，补齐的 ack 必须是 rejected——
    否则记账会把一张不存在的委托当受理中继续挂着。"""
    cid = "paper1/2026-11-20/008@abcdef12"
    first = _chan(trader, tmp_path)
    ack = first.submit(_req(cid=cid))
    trader.set_order_state(int(ack.external_id), XT_CANCELED, status_msg="已撤")
    second = _chan(trader, tmp_path)
    second.query(cid)
    rebuilt = second.submit(_req(cid=cid))
    assert rebuilt.status == "rejected"
    assert "已撤/部撤" in rebuilt.reason
    assert trader.order_stock_calls == 1


# ------------------------------------------------------- 委托归属（U1 §5.3）


def test_同remark但别人的单子不当自己的(env_confirm, tmp_path, trader):
    """remark 是 sha1 前 23 位，碰撞极低但不是零；只比 remark 就会去撤别人的单。"""
    cid = "paper1/2026-11-20/009@abcdef12"
    ch = _chan(trader, tmp_path)
    trader.add_order(order_remark=make_remark(cid), strategy_name="隔壁策略")
    status = ch.query(cid)
    assert status.status == "unknown"
    assert "不是本系统的" in status.reason and "隔壁策略" in status.reason
    # 关键：没有把别人的 order_id 认成自己的，撤单因此拿不到委托号
    with pytest.raises(UnknownClientOrder):
        ch.cancel(cid)
    assert trader.cancel_calls == 0


def test_同remark命中两笔时取第一笔并留疑点(env_confirm, tmp_path, trader):
    cid = "paper1/2026-11-20/010@abcdef12"
    ch = _chan(trader, tmp_path)
    remark = make_remark(cid)
    trader.add_order(order_remark=remark, strategy_name=DEFAULT_STRATEGY_NAME, order_volume=100)
    trader.add_order(order_remark=remark, strategy_name=DEFAULT_STRATEGY_NAME, order_volume=200)
    ch.query(cid)
    notes = ch.drain_anomalies()
    assert any("命中 2 笔" in n and "取第一笔" in n for n in notes)


def test_这一版没有strategy_name字段时降级但留话(env_confirm, tmp_path, trader):
    """字段随版本增删（U1 §2.2）。没有过滤键时仍可工作，但必须让人知道归属判断退化了。"""
    trader.drop_fields = frozenset({"strategy_name"})
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req())
    assert trader.orders[int(ack.external_id)].strategy_name == DEFAULT_STRATEGY_NAME
    status = ch.query("paper1/2026-11-20/001@abcdef12")
    assert status.status == "accepted"
    assert any("没有 strategy_name 字段" in n for n in ch.drain_anomalies())


# ------------------------------------------------------- 成交表交叉核对


def test_委托表汇总滞后时按成交表计并写明来源(env_confirm, tmp_path, trader):
    cid = "paper1/2026-11-20/011@abcdef12"
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid))
    trader.fill(int(ack.external_id), 400, 4.0, settle=False)
    status = ch.query(cid)
    assert status.filled_quantity == 400
    assert status.avg_fill_price == pytest.approx(4.0)
    assert "委托表滞后" in status.reason
    assert any("按成交表计" in n for n in ch.drain_anomalies())


def test_两表对不上时以委托表为准(env_confirm, tmp_path, trader):
    """成交表比委托表多——到底是哪边错，文档没写（§6 清单第 6 项）。
    宁可少算成交量并留一条疑点，也不能凭成交表把单子记成已成交。"""
    cid = "paper1/2026-11-20/012@abcdef12"
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid))
    oid = int(ack.external_id)
    trader.fill(oid, 300, 4.0)
    trader.fill(oid, 500, 4.0, settle=False)
    status = ch.query(cid)
    assert status.status == "partial"
    assert status.filled_quantity == 300
    assert "按委托表计" in status.reason
    assert any("对不上" in n for n in ch.drain_anomalies())


def test_两表一致时reason里不带核对碎话(env_confirm, tmp_path, trader):
    cid = "paper1/2026-11-20/013@abcdef12"
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid))
    trader.fill(int(ack.external_id), 1000, 4.0)
    status = ch.query(cid)
    assert status.status == "filled"
    assert "成交表" not in status.reason
    assert ch.drain_anomalies() == []


def test_均价按逐笔数量加权而不是简单平均(env_confirm, tmp_path, trader):
    """老版本 XtTrade 没有 traded_amount。两笔 600@3.5 与 400@3.6：
    简单平均给 3.55，加权给 3.54。ETF 一份几分钱，一天几十笔就把成本算歪了。"""
    cid = "paper1/2026-11-20/014@abcdef12"
    trader.drop_fields = frozenset({"traded_amount"})
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid, price=3.5))
    oid = int(ack.external_id)
    trader.fill(oid, 600, 3.5, settle=False)
    trader.fill(oid, 400, 3.6, settle=False)
    status = ch.query(cid)
    assert status.filled_quantity == 1000
    assert status.avg_fill_price == pytest.approx(3.54, abs=1e-9)
    assert status.avg_fill_price != pytest.approx(3.55)


def test_没有成交查询接口时说明只有一个来源(env_confirm, tmp_path, trader):
    cid = "paper1/2026-11-20/015@abcdef12"
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid))
    trader.fill(int(ack.external_id), 1000, 4.0)
    trader.query_stock_trades = None  # 演这一版 trader 没这个方法（getattr 取，不崩）
    status = ch.query(cid)
    assert status.filled_quantity == 1000
    assert "成交表不可用" in status.reason
    assert any("交叉核对" in n for n in ch.drain_anomalies())


def test_成交表返None时不当成没有成交(env_confirm, tmp_path, trader):
    """U1 §2.1：None 是"空"与"失败"分不开。委托表说部成就按部成记，但把核对失败讲出来。"""
    cid = "paper1/2026-11-20/016@abcdef12"
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid))
    trader.fill(int(ack.external_id), 300, 4.0)
    # 只让成交表返 None（fail_query_none 会把两张表一起打掉，那样先撞的是委托表）
    trader.query_stock_trades = lambda _account: None
    status = ch.query(cid)
    assert status.filled_quantity == 300
    assert "返回 None" in status.reason
    assert any("分不开" in n or "None" in n for n in ch.drain_anomalies())


# ------------------------------------------------------- 撤单语义（U1 §1.3）


def test_撤单指令发出后是已报待撤而不是已撤(env_confirm, tmp_path, trader):
    cid = "paper1/2026-11-20/017@abcdef12"
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid))
    oid = int(ack.external_id)
    result = ch.cancel(cid)
    assert result.status == "pending"
    assert trader.orders[oid].status == XT_REPORTED_CANCEL
    assert ch.query(cid).status == "accepted"
    trader.set_order_state(oid, XT_CANCELED)
    assert ch.query(cid).status == "cancelled"


def test_部成后撤单先走部成待撤(env_confirm, tmp_path, trader):
    """有成交时柜台给 52 而不是 51；适配器把 52 读成 partial，成交数量不能丢。"""
    cid = "paper1/2026-11-20/018@abcdef12"
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid))
    oid = int(ack.external_id)
    trader.fill(oid, 400, 4.0)
    ch.cancel(cid)
    assert trader.orders[oid].status == XT_PARTSUCC_CANCEL
    status = ch.query(cid)
    assert status.status == "partial"
    assert status.filled_quantity == 400
    trader.set_order_state(oid, XT_PART_CANCEL, traded_volume=400)  # 部撤：终态，保留已成交
    final = ch.query(cid)
    assert final.status == "cancelled"
    assert final.filled_quantity == 400


def test_终态单子撤不掉返回拒撤不抛异常(env_confirm, tmp_path, trader):
    cid = "paper1/2026-11-20/019@abcdef12"
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid))
    trader.set_order_state(int(ack.external_id), XT_SUCCEEDED, traded_volume=1000)
    result = ch.cancel(cid)
    assert result.status == "rejected"
    assert "返回 -1" in result.reason


def test_闸门拦住撤单时柜台一次都没被叫(env_confirm, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req())
    oid = int(ack.external_id)
    before = trader.cancel_calls
    noon = _chan(trader, tmp_path, clock=lambda: _at(12, 0))
    result = noon.cancel("paper1/2026-11-20/001@abcdef12")
    assert result.status == "rejected"
    assert "不在撤单允许的时段内" in result.reason
    assert trader.cancel_calls == before
    assert trader.orders[oid].status == XT_REPORTED


# ------------------------------------------------------- 主推的去向


def test_撤单失败主推关联回本地委托号(env_confirm, tmp_path, trader):
    cid = "paper1/2026-11-20/020@abcdef12"
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid))
    trader.push_cancel_error(int(ack.external_id), error_msg="已成交不可撤")
    rows = ch.drain_status()
    hit = [r for r in rows if r.get("source") == "on_cancel_error"]
    assert hit and hit[0]["client_order_id"] == cid
    assert "已成交不可撤" in hit[0]["status_msg"]
    assert any("on_cancel_error" in n for n in ch.drain_anomalies())


def test_remark为空时报错按order_id关联(env_confirm, tmp_path, trader):
    """有些柜台在拒单主推里不填 remark。只按 remark 反查的话，这笔就永远关联不回本地编号。"""
    cid = "paper1/2026-11-20/021@abcdef12"
    ch = _chan(trader, tmp_path)
    ack = ch.submit(_req(cid=cid))
    oid = int(ack.external_id)
    ch.trader.callback.on_order_error(
        fxq.FakeRecord(order_id=oid, order_remark="", error_msg="资金不足", error_id=200)
    )
    rows = [r for r in ch.drain_status() if r.get("source") == "on_order_error"]
    assert rows and rows[0]["client_order_id"] == cid
    assert not any("关联不到本地委托号" in n for n in ch.drain_anomalies())


def test_完全关联不上的报错留疑点而不是静默(env_confirm, tmp_path, trader):
    ch = _chan(trader, tmp_path)
    ch.trader.callback.on_order_error(
        fxq.FakeRecord(order_id=99999, order_remark="", error_msg="未知委托", error_id=1)
    )
    assert any("关联不到本地委托号" in n for n in ch.drain_anomalies())


def test_异步回报补齐order_id后委托号仍可撤(env_confirm, tmp_path, trader):
    """换 async 时 order_stock 先给 seq、order_id 从推报送过来；
    这条路径决定本地缓存里 order_id=0 的单子能不能在收到回报后立刻可撤。"""
    cid = "paper1/2026-11-20/022@abcdef12"
    ch = _chan(trader, tmp_path)
    trader.reject_submit = True
    ack = ch.submit(_req(cid=cid))
    assert ack.status == "rejected"
    trader.reject_submit = False
    ch.trader.callback.on_order_stock_async_response(
        fxq.FakeRecord(
            order_id=7, order_remark=make_remark(cid), strategy_name=DEFAULT_STRATEGY_NAME, seq=1
        )
    )
    infos = dict(ch.drain_info())
    assert infos["async_response"]["order_id"] == 7
    result = ch.cancel(cid)  # 认得出委托号，才不会抛 UnknownClientOrder
    assert result.status == "rejected" and "返回 -1" in result.reason


def test_推送队列有界且溢出时留话(env_confirm, tmp_path, trader):
    """盯盘进程可能连着跑很多天：队列无上限就是内存无上限，而推送又只是观测用。
    所以满了丢最旧的，并且必须留下一条"有人在积压"的话。"""
    ch = _chan(trader, tmp_path)
    for i in range(PUSH_QUEUE_MAX + 5):
        ch._push_status({"remark": f"r{i}", "status": "accepted"})
    notes = ch.drain_anomalies()
    assert any(f"{PUSH_QUEUE_MAX} 条" in n for n in notes)
    rows = ch.drain_status()
    assert len(rows) == PUSH_QUEUE_MAX
    assert rows[0]["remark"] == "r5"  # 最旧的 5 条已被丢弃


def test_断线推送落旗标且不重连(env_confirm, tmp_path, trader):
    cid = "paper1/2026-11-20/023@abcdef12"
    ch = _chan(trader, tmp_path)
    ch.submit(_req(cid=cid))
    trader.push_disconnected()
    assert ch.heartbeat() is False
    assert trader.connect_calls == 1
    with pytest.raises(Disconnected):
        ch.submit(_req(cid="paper1/2026-11-20/024@abcdef12"))
    assert ("disconnected", None) in ch.drain_info()


# ------------------------------------------------------- 与执行器的接线


def _ticket(line_price=4.0, qty=1000):
    from quant.execution.ticket import Ticket, TicketLine

    return Ticket(
        account="paper1",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine("510300.SH", "沪深300", "buy", qty, line_price, line_price, qty * line_price)],
    )  # fmt: skip


def _executor(trader, tmp_path, *, clock=_clock_ok, **cfgkw):
    ch = _chan(trader, tmp_path, clock=clock)
    cfg = ex.ExecutorConfig(enabled=True, **cfgkw)
    return ex.Executor(cfg, channel=ch), ch


def test_闸门拦住时执行器给错误而不是崩(env_confirm, tmp_path, trader):
    """闸门抛的是 SubmitRefused 子类，执行器必须收进 error 并把 pending 留在盘上；
    漏出去会让 auto-run 整条命令 traceback，看上去像"没跑过对账"。"""
    executor, _ = _executor(trader, tmp_path, clock=lambda: _at(12, 0))
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1_000_000, targets={}, gate_open=True)
    assert result.error and "未提交" in result.error
    assert "不在报单允许的时段内" in result.error
    assert result.submitted == []
    assert trader.order_stock_calls == 0
    orders = om.read_orders(om.orders_path(tmp_path, DAY))
    assert all(o.status == "pending" for o in orders.values())


def test_柜台拒单落成rejected而不是accepted(env_confirm, tmp_path, trader):
    executor, _ = _executor(trader, tmp_path)
    trader.reject_submit = True
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1_000_000, targets={}, gate_open=True)
    assert len(result.submitted) == 1
    assert result.submitted[0].status == "rejected"
    assert "-1" in result.submitted[0].reason


def test_执行器把成交推送到已成终态(env_confirm, tmp_path, trader):
    executor, _ = _executor(trader, tmp_path)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1_000_000, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 1000, 4.0)
    orders = executor.poll(tmp_path, DAY)
    assert {o.client_order_id: o.status for o in orders}[cid] == "filled"
    assert orders[0].filled_quantity == 1000


def test_撤单在途收盘对账记未决并留下回执说明(env_confirm, tmp_path, trader):
    """这是 U1 §1.3 那段措辞的实际后果：0 = 指令发出去了，不是撤成了。
    对账不能因为 cancel 返回 0 就把单子划成已撤——那会漏掉一张还挂在柜台的单。"""
    executor, _ = _executor(trader, tmp_path, unresolved_policy="cancel")
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1_000_000, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    first = executor.reconcile(tmp_path, DAY)
    assert [o.client_order_id for o in first.unresolved] == [cid]
    assert any("撤单回执 pending" in n for n in first.anomalies)
    assert trader.orders[oid].status == XT_REPORTED_CANCEL
    # 柜台把撤单落实之后再对一次，才收敛成已撤
    trader.set_order_state(oid, XT_CANCELED)
    second = executor.reconcile(tmp_path, DAY)
    assert [o.client_order_id for o in second.reconciled] == [cid]
    assert second.unresolved == []


def test_部撤落地时保住柜台报回的已成交量(env_confirm, tmp_path, trader):
    """52/53 会把已成交数量一起带回来。执行器若只写本地累计值，
    而本地恰好没 poll 到过中间那笔成交，这 300 股就从账面上消失了——
    STATUS_MAP 那句"部撤：终态，保留已成交"也就成了空话。"""
    executor, _ = _executor(trader, tmp_path)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1_000_000, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 300, 3.9)  # 成交只进柜台，本地一次 poll 都没跑过
    trader.set_order_state(oid, XT_PART_CANCEL)
    done = {o.client_order_id: o for o in executor.poll(tmp_path, DAY)}[cid]
    assert done.status == "cancelled"
    assert done.filled_quantity == 300
    assert done.avg_fill_price == pytest.approx(3.9)
    assert done.remaining == 700


def test_部撤没有新成交时不把本地数量冲掉(env_confirm, tmp_path, trader):
    """反方向：本地已经记到 300，柜台这次回的是滞后快照（0）。取较大值，
    倒退由 order.transition 的 IllegalTransition 兜住，执行器只是不该主动把数字抹平。"""
    executor, _ = _executor(trader, tmp_path)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1_000_000, targets={}, gate_open=True)
    cid = result.submitted[0].client_order_id
    oid = int(result.submitted[0].external_order_id)
    trader.fill(oid, 300, 3.9)
    executor.poll(tmp_path, DAY)
    trader.trades.clear()
    trader.orders[oid].traded_volume = 0
    trader.orders[oid].traded_price = 0.0
    trader.set_order_state(oid, XT_PART_CANCEL, traded_volume=0, traded_price=0.0)
    done = {o.client_order_id: o for o in executor.poll(tmp_path, DAY)}[cid]
    assert done.status == "cancelled"
    assert done.filled_quantity == 300


def test_柜台报错的疑点会浮到执行结果(env_confirm, tmp_path, trader):
    """废单主推如果只躺在通道队列里，日报就永远看不到；执行器要把 anomaly 带走。"""
    executor, _ = _executor(trader, tmp_path)
    result = executor.submit_ticket(_ticket(), tmp_path, nav=1_000_000, targets={}, gate_open=True)
    oid = int(result.submitted[0].external_order_id)
    trader.push_order_error(oid, error_msg="资金不足")
    after = executor.poll(tmp_path, DAY)
    assert any("资金不足" in n for n in executor.anomalies)
    assert after  # 轮询本身不报错：推送只是留痕，记账仍以同步查询为准


# ------------------------------------------------------- CLI 层


def _flat(text: str) -> str:
    """去掉空白和 rich 画表的框线字符——CliRunner 的宽度约 80，长句一定在中间折行，
    按整句断言会因为折行而假失败（折行位置还随路径长度变）。"""
    import re

    return re.sub(r"[\s│┌┐└┘─…]", "", text)


def _captured(fn, *args, **kwargs) -> str:
    """把 commands_live 的输出改接到内存里，只为了断言"人真正看到了什么"。

    typer.Exit 在这里吞掉：退出码由 CLI 那几个用例断，本函数只管印出来的字。
    """
    import io

    import typer
    from rich.console import Console

    from quant.ops import commands_live

    buffer = io.StringIO()
    original = commands_live.console
    commands_live.console = Console(file=buffer, force_terminal=False, width=200)
    try:
        try:
            fn(*args, **kwargs)
        except typer.Exit:
            pass
    finally:
        commands_live.console = original
    return buffer.getvalue()


def test_疑点行会打印出来():
    """收盘对账的疑点如果只存在 result 里，命令行上没人看得到，就等于没有。"""
    from quant.ops import commands_live

    printed = _captured(
        commands_live._print_result,
        "paper1 收盘对账",
        ex.ExecutionResult(
            anomalies=["510300.SH：委托表成交 300 份与成交表 800 份不一致（按委托表计）"]
        ),
    )
    assert "疑点：" in printed
    assert "按委托表计" in printed


def test_配置段名不会被rich当样式吃掉():
    """这些消息里的 `[auto_trade]`、`[qmt]` 会被 rich 当样式标记吞掉——
    吞掉的正好是"该改哪一行配置"那半句，人看到的是".enabled 是 false"。"""
    from quant.ops import commands_live

    printed = _captured(
        commands_live._fail,
        "自动执行未开启（config/execution.toml 的 [auto_trade].enabled）",
    )
    assert "[auto_trade].enabled" in printed
    printed = _captured(commands_live._fail, "mode=live 但 [qmt] 段缺 path、account")
    assert "[qmt] 段缺 path、account" in printed


def test_探测提示里的段名也不会被吃掉(quant_home, tmp_path):
    from quant.ops.cli import app

    out = CliRunner().invoke(
        app, ["qmt-probe", "--account", "1000000365", "--path", str(tmp_path / "没有这个目录")]
    )
    assert out.exit_code == 0
    # 只断段名本身：路径很长，rich 会在中间换行，断整句会因折行而假失败
    assert "[qmt].path" in out.output


def test_只读探测每次换新session_id不占正式连接的间隔(quant_home, tmp_path, monkeypatch):
    """同一 session 两次 connect 要隔 3 秒（U1 §5.1）。探测若沿用配置里的号，
    就会白占一次时间戳，让 9:15 真正要报单的那次 connect 被本地拦住。

    断的是"那份属于 mode=live 的时间戳文件没被探测碰过"，不是"探测不写任何时间戳"：
    真装了 xtquant 的机器上，探测也会给它自己那个新号写一份戳，只是与 mode=live 无关。
    这台机器没装 xtquant，`_import_real_trader` 在 import 阶段就抛 QmtImportError，
    连探测自己的那份都写不出来——所以这条断言在这里成立得比真机更强，特此写明。

    探测本身只读，但代码层仍要求 QMT_CONFIRM 匹配——这一条是刻意保留的：
    初始化 trader 就是往终端发连接，只读与否由通道的 read_only 决定，不由环境变量的缺失决定。
    """
    import importlib.util

    from quant.ops.cli import app

    if importlib.util.find_spec("xtquant") is not None:
        pytest.skip("这台机器装了 xtquant，探测会真的连终端")
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)
    before = ex.load_execution_config().qmt.session_id
    monkeypatch.setattr("time.time", lambda: 1700000000.0)
    out = CliRunner().invoke(app, ["qmt-probe", "--account", "1000000365", "--path", str(tmp_path)])
    assert out.exit_code == 0, out.output
    assert "session_id = 1700000000" in out.output
    assert "现取的" in out.output
    assert "不改动[qmt].session_id" in _flat(out.output)
    assert not qmt_module.connect_stamp_path(before).exists()
    assert ex.load_execution_config().qmt.session_id == before


def test_help文本里的段名也不会被吃掉():
    """typer 用 rich 渲染 help，`--path` 的说明里原样写着 [qmt].path，
    渲染出来是"缺省时读 .path"——最该看的段名丢了。改写成不带方括号的口径后钉住。
    rich 会在中间折行，所以先把空白去掉再比。"""
    from quant.ops.cli import app

    out = CliRunner().invoke(app, ["qmt-probe", "--help"])
    assert out.exit_code == 0
    flat = _flat(out.output)
    assert "缺省时读execution.toml里qmt段的path" in flat
    assert "缺省时读.path" not in flat


def test_auto_reconcile在门未开时退出码1(quant_home):
    """对账在 unresolved_policy=cancel 时会向通道发撤单指令，所以它和 submit 一样过三重开关。"""
    from quant.ops.cli import app

    out = CliRunner().invoke(app, ["auto-reconcile", "paper1"])
    assert out.exit_code == 1
    assert "开关" in out.output


def test_auto_reconcile带force只跳过开关不跳过配置(quant_home):
    """--force 是给演练用的：它跳过三重开关，但通道装配失败仍然要停下并说清缺什么。"""
    from quant.ops.cli import app

    out = CliRunner().invoke(app, ["auto-reconcile", "paper1", "--force"])
    assert "跳过了三重开关" in out.output
    assert "撤单指令" in out.output


def test_装配路径_mode为live且qmt段齐时Executor自己造出QmtChannel(
    quant_home, tmp_path, monkeypatch, env_confirm
):
    """规格 §完成标准 4 的最后一条分支：不注入 channel，Executor 按 cfg.mode 自动装配出 QmtChannel。

    之前正向只走到"把 fake trader 注进去"那一层（`tests/test_r7_qmt.py::test_10d_*`）。
    `Executor.__init__` 里 mode=live 那条分支会 `from quant.live.qmt import QmtChannel`，
    构造时没有 trader 就走 `_import_real_trader` 里的 `from xtquant.xttrader import XtQuantTrader`——
    本机没装 xtquant，所以这条 import 只以 QmtImportError 的形态被测过，正向一次没跑过。
    这里把 fake 挂到 sys.modules 的 xtquant 名字上，让装配连 import 都走真路径。
    """
    import types

    pkg = types.ModuleType("xtquant")
    xttrader = types.ModuleType("xtquant.xttrader")
    xttrader.XtQuantTrader = fxq.XtQuantTrader
    pkg.xttrader = xttrader
    monkeypatch.setitem(sys.modules, "xtquant", pkg)
    monkeypatch.setitem(sys.modules, "xtquant.xttrader", xttrader)

    cfg = ex.ExecutorConfig(
        enabled=True,
        mode="live",
        qmt=ex.QmtConfig(path=str(tmp_path), session_id=4242, account="1000000365"),
    )
    executor = ex.Executor(cfg)  # 不注入 channel
    assert isinstance(executor.channel, QmtChannel)
    assert isinstance(executor.channel.trader, fxq.XtQuantTrader)
    assert executor.channel.connected is True  # 构造即按 U1 §1.1 那几步连好了
