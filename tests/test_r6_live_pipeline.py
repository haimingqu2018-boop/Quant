"""第 6 轮（自动交易链路内核）的验收测试。

覆盖：
- 订单状态机：所有合法转换 + 非法转换全部拒绝 + 终态不可逆
- 幂等的委托编号
- 模拟通道：排队、部分成交、拒单、撤单、断线
- 执行器：三重开关、断点恢复、收盘对账
"""

from __future__ import annotations

from datetime import date

import pytest

from quant.live import executor as ex
from quant.live import order as om
from quant.live.channel import OrderRequest
from quant.live.sim_channel import Disconnected, SimChannel, SimChannelConfig

# ---------------------------------------------------------------- 状态机


def _mk_order(**kw) -> om.Order:
    base = dict(
        client_order_id="A/2026-11-20/001@abcd1234",
        account="A",
        trade_date="2026-11-20",
        symbol="510300.SH",
        side="buy",
        quantity=1000,
        price=4.0,
    )
    base.update(kw)
    return om.Order(**base)


def test_transition_pending_to_submitted_ok():
    o = _mk_order()
    n = o.transition("submitted")
    assert n.status == "submitted"
    assert n.submitted_at is not None


def test_transition_pending_to_cancelled_ok():
    o = _mk_order()
    n = o.transition("cancelled", reason="手工撤")
    assert n.status == "cancelled"
    assert n.reason == "手工撤"


def test_transition_pending_to_accepted_rejected():
    """pending 不能直接跳到 accepted，必须先经过 submitted。"""
    o = _mk_order()
    with pytest.raises(om.IllegalTransition, match="不能从 pending 转到 accepted"):
        o.transition("accepted")


def test_transition_full_lifecycle():
    """pending → submitted → accepted → partial → filled。"""
    o = _mk_order()
    o = o.transition("submitted")
    o = o.transition("accepted", external_order_id="EXT1")
    o = o.transition("partial", filled_quantity=300, avg_fill_price=4.0)
    assert o.status == "partial"
    assert o.filled_quantity == 300
    o = o.transition("filled", filled_quantity=1000, avg_fill_price=4.0)
    assert o.status == "filled"
    assert o.filled_quantity == 1000
    assert o.is_terminal


def test_terminal_state_cannot_change():
    """filled 是终态，任何转换都拒绝。"""
    o = _mk_order(status="filled", filled_quantity=1000)
    for target in ("pending", "submitted", "accepted", "partial", "cancelled", "rejected"):
        with pytest.raises(om.IllegalTransition):
            o.transition(target)


def test_rejected_cannot_change():
    o = _mk_order(status="rejected", reason="测试")
    for target in om.STATUSES:
        with pytest.raises(om.IllegalTransition):
            o.transition(target)


def test_filled_quantity_cannot_regress():
    o = _mk_order(status="accepted", filled_quantity=0)
    o = o.transition("partial", filled_quantity=500, avg_fill_price=4.0)
    with pytest.raises(om.IllegalTransition, match="不能倒退"):
        o.transition("partial", filled_quantity=300, avg_fill_price=4.0)


def test_filled_status_requires_full_quantity():
    o = _mk_order(status="accepted")
    with pytest.raises(om.IllegalTransition, match="filled 要求"):
        o.transition("filled", filled_quantity=500, avg_fill_price=4.0)


def test_events_are_recorded():
    o = _mk_order()
    o = o.transition("submitted")
    o = o.transition("accepted", external_order_id="EXT")
    assert len(o.events) == 2
    assert o.events[0]["from"] == "pending"
    assert o.events[0]["to"] == "submitted"


# ---------------------------------------------------------------- 幂等 id


def test_client_order_id_is_deterministic():
    fp = om.ticket_fingerprint(
        [{"symbol": "510300.SH", "side": "buy", "quantity": 100, "price": 4.0}],
        1000000.0,
        {"510300.SH": 0.1},
    )
    a = om.make_client_order_id("A", date(2026, 11, 20), 1, fp)
    b = om.make_client_order_id("A", date(2026, 11, 20), 1, fp)
    assert a == b


def test_ticket_fingerprint_changes_when_content_changes():
    base = om.ticket_fingerprint([{"q": 1}], 100.0, {})
    changed = om.ticket_fingerprint([{"q": 2}], 100.0, {})
    assert base != changed
    changed_nav = om.ticket_fingerprint([{"q": 1}], 101.0, {})
    assert base != changed_nav


def test_client_order_id_seq_range():
    fp = "abcd1234"
    om.make_client_order_id("A", date(2026, 11, 20), 1, fp)
    om.make_client_order_id("A", date(2026, 11, 20), 999, fp)
    with pytest.raises(ValueError):
        om.make_client_order_id("A", date(2026, 11, 20), 0, fp)
    with pytest.raises(ValueError):
        om.make_client_order_id("A", date(2026, 11, 20), 1000, fp)


# ---------------------------------------------------------------- 落盘与恢复


def test_append_and_read_orders(tmp_path):
    o = _mk_order()
    o1 = o.transition("submitted")
    o2 = o1.transition("accepted", external_order_id="EXT")
    path = tmp_path / "orders.jsonl"
    om.append_order(path, o)
    om.append_order(path, o1)
    om.append_order(path, o2)
    orders = om.read_orders(path)
    assert len(orders) == 1  # 同一个 id 只留最新
    assert orders[o.client_order_id].status == "accepted"


def test_corrupted_log_reports_line(tmp_path):
    path = tmp_path / "orders.jsonl"
    path.write_text('{"broken\n', encoding="utf-8")
    with pytest.raises(om.CorruptedOrderLog, match="第 1 行"):
        om.read_orders(path)


def test_truncated_log_detected(tmp_path):
    path = tmp_path / "orders.jsonl"
    path.write_text('{"a":1}-no-newline', encoding="utf-8")
    with pytest.raises(om.CorruptedOrderLog, match="没有以换行结束"):
        om.read_orders(path)


# ---------------------------------------------------------------- 模拟通道


def test_sim_channel_idempotent_submit():
    ch = SimChannel()
    req = OrderRequest("id1", "510300.SH", "buy", 100, 4.0)
    ack1 = ch.submit(req)
    ack2 = ch.submit(req)
    assert ack1.external_id == ack2.external_id
    assert ack1.ok


def test_sim_channel_full_fill():
    ch = SimChannel()
    req = OrderRequest("id1", "510300.SH", "buy", 100, 4.0)
    ch.submit(req)
    status = ch.query("id1")
    assert status.status == "filled"
    assert status.filled_quantity == 100


def test_sim_channel_rejects_out_of_band():
    ch = SimChannel(SimChannelConfig(price_bands={"510300.SH": (3.5, 4.5)}))
    req = OrderRequest("id1", "510300.SH", "buy", 100, 5.0)
    ack = ch.submit(req)
    assert not ack.ok
    assert ack.status == "rejected"
    assert "涨跌停带" in ack.reason


def test_sim_channel_partial_rate_deterministic():
    """同一 seed 两次运行成交记录完全一致。"""

    def run():
        ch = SimChannel(SimChannelConfig(partial_rate=0.5, random_seed=42))
        reqs = [OrderRequest(f"id{i}", "510300.SH", "buy", 1000, 4.0) for i in range(5)]
        for r in reqs:
            ch.submit(r)
        return [ch.query(r.client_order_id) for r in reqs]

    a = run()
    b = run()
    for x, y in zip(a, b, strict=True):
        assert x.status == y.status
        assert x.filled_quantity == y.filled_quantity


def test_sim_channel_cancel():
    ch = SimChannel(SimChannelConfig(partial_rate=1.0, random_seed=7))
    req = OrderRequest("id1", "510300.SH", "buy", 1000, 4.0)
    ch.submit(req)
    # partial_rate=1.0 意味着一定拆；query 触发一次
    ch.query("id1")
    ack = ch.cancel("id1")
    # 无论之前是否已经 filled，cancel 要么成功要么明确说已终态
    assert ack.status in ("cancelled", "rejected")


def test_sim_channel_disconnect_and_recover():
    ch = SimChannel()
    req = OrderRequest("id1", "510300.SH", "buy", 100, 4.0)
    ch.submit(req)
    ch.force_disconnect()
    with pytest.raises(Disconnected):
        ch.query("id1")
    assert not ch.heartbeat()
    ch.force_reconnect()
    status = ch.query("id1")
    assert status.status in ("accepted", "partial", "filled")


def test_sim_channel_message_flush_on_reconnect():
    received = []
    ch = SimChannel()
    ch.on_message(lambda msg: received.append(msg))
    req = OrderRequest("id1", "510300.SH", "buy", 100, 4.0)
    ch.force_disconnect()
    # 断线期间 submit 会抛，但撮合消息在 query 触发时可能缓存
    with pytest.raises(Disconnected):
        ch.submit(req)
    ch.force_reconnect()
    ch.submit(req)
    assert len(received) >= 1


# ---------------------------------------------------------------- 执行器配置


def test_executor_config_rejects_live_mode():
    """mode=live 必须填齐 [qmt] 段——R7 起改成缺配置就拒，不再直接 blanket-reject。"""
    with pytest.raises(ex.ExecutionConfigError, match="mode=live"):
        ex.ExecutorConfig(mode="live")
    # 补齐后不再抛
    from quant.live.executor import QmtConfig

    ex.ExecutorConfig(
        mode="live",
        qmt=QmtConfig(path="C:/nonexistent", session_id=1, account="1000000365"),
    )


def test_executor_config_rejects_bad_policy():
    with pytest.raises(ex.ExecutionConfigError, match="unresolved_policy"):
        ex.ExecutorConfig(unresolved_policy="wait")


# ---------------------------------------------------------------- 执行器主流程


def test_executor_blocked_when_gate_closed(tmp_path):
    """三重开关未开时，submit_ticket 直接返回 blocked_by_gate，不报单。"""
    from quant.execution.ticket import Ticket, TicketLine

    ch = SimChannel()
    cfg = ex.ExecutorConfig(enabled=False)
    ex_ = ex.Executor(cfg, channel=ch)
    ticket = Ticket(
        account="A",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine("510300.SH", "沪深300", "buy", 100, 4.0, 4.0, 400.0)],
    )
    result = ex_.submit_ticket(ticket, tmp_path, nav=1_000_000, targets={})
    assert result.submitted == []
    assert result.blocked_by_gate
    assert "auto_trade" in result.blocked_by_gate[0] or "开关" in result.blocked_by_gate[0]


def test_executor_respects_max_amount_per_order(tmp_path):
    """单笔金额超限时，那一笔被拒；其他不受影响。"""
    from quant.execution.ticket import Ticket, TicketLine

    ch = SimChannel()
    cfg = ex.ExecutorConfig(enabled=True, max_amount_per_order=500.0)
    ex_ = ex.Executor(cfg, channel=ch)
    ticket = Ticket(
        account="A",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[
            TicketLine("510300.SH", "沪深300", "buy", 100, 4.0, 4.0, 400.0),  # ok
            TicketLine("510500.SH", "中证500", "buy", 100, 6.0, 6.0, 600.0),  # 超限
        ],
    )
    result = ex_.submit_ticket(ticket, tmp_path, nav=1_000_000, targets={}, gate_open=True)
    assert len(result.submitted) == 1
    assert len(result.blocked_by_limits) == 1
    assert "510500.SH" in result.blocked_by_limits[0]


def test_executor_respects_max_orders_per_day(tmp_path):
    """超过 max_orders_per_day 时全部拒。"""
    from quant.execution.ticket import Ticket, TicketLine

    cfg = ex.ExecutorConfig(enabled=True, max_orders_per_day=1)
    ex_ = ex.Executor(cfg, channel=SimChannel())
    ticket = Ticket(
        account="A",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine(f"51{i:04d}.SH", "x", "buy", 100, 4.0, 4.0, 400.0) for i in range(3)],
    )
    result = ex_.submit_ticket(ticket, tmp_path, nav=1e6, targets={}, gate_open=True)
    assert result.submitted == []
    assert result.blocked_by_limits


def test_executor_idempotent_resubmit(tmp_path):
    """同一份清单两次 submit，第二次全部走 skipped_idempotent。"""
    from quant.execution.ticket import Ticket, TicketLine

    ch = SimChannel()
    cfg = ex.ExecutorConfig(enabled=True)
    ex_ = ex.Executor(cfg, channel=ch)
    ticket = Ticket(
        account="A",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine("510300.SH", "沪深300", "buy", 100, 4.0, 4.0, 400.0)],
    )
    r1 = ex_.submit_ticket(ticket, tmp_path, nav=1e6, targets={}, gate_open=True)
    r2 = ex_.submit_ticket(ticket, tmp_path, nav=1e6, targets={}, gate_open=True)
    assert len(r1.submitted) == 1
    assert r2.submitted == []
    assert len(r2.skipped_idempotent) == 1


def test_executor_reconcile_blocks_unresolved(tmp_path):
    """policy=block 时未决订单进 unresolved。"""
    from quant.execution.ticket import Ticket, TicketLine

    # 让通道保持未决
    class NeverFill:
        def submit(self, r):
            from quant.live.channel import OrderAck

            return OrderAck(r.client_order_id, "accepted", external_id="X1")

        def query(self, cid):
            from quant.live.channel import OrderStatus

            return OrderStatus(cid, "accepted", filled_quantity=0)

        def cancel(self, cid):
            from quant.live.channel import CancelAck

            return CancelAck(cid, "rejected", reason="测试不撤")

    ch = NeverFill()
    cfg = ex.ExecutorConfig(enabled=True, unresolved_policy="block")
    ex_ = ex.Executor(cfg, channel=ch)  # type: ignore[arg-type]
    ticket = Ticket(
        account="A",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine("510300.SH", "沪深300", "buy", 100, 4.0, 4.0, 400.0)],
    )
    ex_.submit_ticket(ticket, tmp_path, nav=1e6, targets={}, gate_open=True)
    result = ex_.reconcile(tmp_path, date(2026, 11, 20))
    assert len(result.unresolved) == 1


def test_executor_reconcile_cancels_when_policy_cancel(tmp_path):
    """policy=cancel 时未决订单被撤。"""
    from quant.execution.ticket import Ticket, TicketLine

    ch = SimChannel()
    cfg = ex.ExecutorConfig(enabled=True, unresolved_policy="cancel")
    ex_ = ex.Executor(cfg, channel=ch)
    ticket = Ticket(
        account="A",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine("510300.SH", "沪深300", "buy", 100, 4.0, 4.0, 400.0)],
    )
    ex_.submit_ticket(ticket, tmp_path, nav=1e6, targets={}, gate_open=True)
    result = ex_.reconcile(tmp_path, date(2026, 11, 20))
    # SimChannel 默认立即全部成交 → reconcile 时已经 filled，是终态
    assert len(result.unresolved) == 0
    assert len(result.reconciled) >= 1


def test_executor_crash_recovery(tmp_path):
    """模拟中断后重启：读已有订单，不重复报单。"""
    from quant.execution.ticket import Ticket, TicketLine

    cfg = ex.ExecutorConfig(enabled=True)
    ticket = Ticket(
        account="A",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine("510300.SH", "沪深300", "buy", 100, 4.0, 4.0, 400.0)],
    )
    ex1 = ex.Executor(cfg, channel=SimChannel())
    r1 = ex1.submit_ticket(ticket, tmp_path, nav=1e6, targets={}, gate_open=True)
    assert len(r1.submitted) == 1
    # "进程"结束、"重启"
    ex2 = ex.Executor(cfg, channel=SimChannel())
    r2 = ex2.submit_ticket(ticket, tmp_path, nav=1e6, targets={}, gate_open=True)
    assert r2.submitted == []
    assert len(r2.skipped_idempotent) == 1


def test_pending_state_allows_resubmit(tmp_path):
    """崩在 pending 落盘之后、通道 submit 之前时，重启要能重报，不能被 skipped_idempotent 吞掉。"""
    from quant.execution.ticket import Ticket, TicketLine

    cfg = ex.ExecutorConfig(enabled=True)
    ticket = Ticket(
        account="A",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[TicketLine("510300.SH", "沪深300", "buy", 100, 4.0, 4.0, 400.0)],
    )

    class CrashBeforeAck:
        """模拟崩在 append(pending) 之后、返回 ack 之前。"""

        def submit(self, req):
            raise KeyboardInterrupt("模拟进程被 kill")

    ex_ = ex.Executor(cfg, channel=CrashBeforeAck())  # type: ignore[arg-type]
    with pytest.raises(KeyboardInterrupt):
        ex_.submit_ticket(ticket, tmp_path, nav=1e6, targets={}, gate_open=True)
    # pending 已经落盘
    from quant.live import order as om

    orders = om.read_orders(om.orders_path(tmp_path, date(2026, 11, 20)))
    assert len(orders) == 1
    assert next(iter(orders.values())).status == "pending"
    # 重启：SimChannel 是新的，client_order_id 走幂等重报
    ex2 = ex.Executor(cfg, channel=SimChannel())
    r = ex2.submit_ticket(ticket, tmp_path, nav=1e6, targets={}, gate_open=True)
    assert len(r.submitted) == 1, "pending 状态的委托应该被重新报出去"
    assert r.skipped_idempotent == []


def test_partial_to_partial_requires_progression():
    """评审返工：partial → partial 必须让 filled_quantity 前进，同量自环是噪声。"""
    o = _mk_order(status="partial", filled_quantity=300, avg_fill_price=4.0)
    with pytest.raises(om.IllegalTransition, match="partial → partial 必须"):
        o.transition("partial", filled_quantity=300)
    with pytest.raises(om.IllegalTransition, match="partial → partial 必须"):
        o.transition("partial")
    # 前进就好
    n = o.transition("partial", filled_quantity=500, avg_fill_price=4.0)
    assert n.filled_quantity == 500


def test_seq_skips_blocked_lines(tmp_path):
    """评审返工：blocked 行不占 seq 号，避免清单顺序微调时把可执行行的 id 也带走。"""
    from quant.execution.ticket import Ticket, TicketLine

    cfg = ex.ExecutorConfig(enabled=True, max_amount_per_order=500.0)
    ex_ = ex.Executor(cfg, channel=SimChannel())
    ticket = Ticket(
        account="A",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[
            TicketLine("510500.SH", "中证500", "buy", 100, 6.0, 6.0, 600.0),  # 超限，占位 1
            TicketLine("510300.SH", "沪深300", "buy", 100, 4.0, 4.0, 400.0),  # 通过，应拿 seq=1
        ],
    )
    result = ex_.submit_ticket(ticket, tmp_path, nav=1e6, targets={}, gate_open=True)
    assert len(result.submitted) == 1
    assert result.submitted[0].symbol == "510300.SH"
    # seq 是 001 而不是 002
    assert "/001@" in result.submitted[0].client_order_id


def test_sim_channel_small_remainder_completes():
    """评审返工：partial_rate=1.0 时剩余 ≤ _TAIL_LOT 强制全成，不会永远走不完。"""
    from quant.live.sim_channel import _TAIL_LOT

    ch = SimChannel(SimChannelConfig(partial_rate=1.0, random_seed=99))
    req = OrderRequest("id1", "510300.SH", "buy", _TAIL_LOT, 4.0)
    ch.submit(req)
    status = ch.query("id1")
    assert status.status == "filled"
    assert status.filled_quantity == _TAIL_LOT
