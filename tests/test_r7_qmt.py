"""第 7 轮：QMT 适配器契约测试。

这台机器上没有 QMT 终端；所有测试对着 `tests/fake_xtquant.py` 跑，验证适配器**只按
U1_broker_api_facts.md 一手记录到的接口与状态码工作**，不做未文档化的假设。

覆盖规格文档 docs/升级计划_第7轮规格.md §契约测试 列的 9 项，逐项对应：

1. 连接七步：connect / subscribe 的返回值检查
2. confirm_phrase：环境变量缺失或值不一致时拒绝启动
3. 只读模式：submit/cancel 抛 ReadOnlyMode，query/heartbeat 正常
4. 报单幂等：同 cid 二次 submit 不再调 order_stock
5. order_remark 反查：重启后靠 hash(cid) 定位当日订单
6. 断线不自动重连：heartbeat 返 False 后不再调 connect；下一次 submit 抛 Disconnected
7. 状态映射：48–57 + 255 全表覆盖
8. 回调只入队：xtquant 单线程池里触发 on_stock_order 时不调同步查询
9. mode=live 缺配置：path/account/session_id 分别拒绝
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

BJT = timezone(timedelta(hours=8))

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_xtquant as fxq  # noqa: E402

from quant.live.channel import OrderRequest  # noqa: E402
from quant.live.qmt import (  # noqa: E402
    CONNECT_MIN_INTERVAL,
    DEFAULT_CONFIRM_PHRASE,
    STATUS_MAP,
    XT_CANCELED,
    XT_JUNK,
    XT_PART_CANCEL,
    XT_PART_SUCC,
    XT_PARTSUCC_CANCEL,
    XT_REPORTED,
    XT_REPORTED_CANCEL,
    XT_SUCCEEDED,
    XT_UNKNOWN,
    XT_UNREPORTED,
    XT_WAIT_REPORTING,
    Disconnected,
    QmtChannel,
    QmtConfigError,
    QmtConfirmMismatch,
    QmtConnectError,
    QmtImportError,
    QmtSubscribeError,
    ReadOnlyMode,
    UnknownClientOrder,
    check_connect_interval,
    connect_stamp_path,
    make_remark,
)

PHRASE = DEFAULT_CONFIRM_PHRASE


@pytest.fixture(autouse=True)
def _留痕写进临时目录(quant_home):
    """第 8 轮起执行器会把柜台推送落盘到 `QUANT_HOME/runs/live/<资金账号>/<日>/`。

    本文件的契约测试直接驱动执行器（submit/poll），不指临时目录的话，假柜台推的"成交"
    就写进了仓库的 runs/ 里——测试自己看不见，但污染了真实留痕，也没法按用例隔离。
    `quant_home` 顺带把 connect 时间戳、日历、告警都圈进同一个临时目录。
    """
    return quant_home


@pytest.fixture
def tmp_qmt_path(tmp_path):
    """模拟 userdata_mini 目录（QmtChannel 会 assert Path(path).exists()）。"""
    p = tmp_path / "userdata_mini"
    p.mkdir()
    return str(p)


@pytest.fixture
def env_confirm_ok(monkeypatch):
    monkeypatch.setenv("QMT_CONFIRM", PHRASE)


@pytest.fixture
def trader():
    return fxq.XtQuantTrader(path="fake", session_id=42)


def _always_trading(_day: date) -> bool:
    return True


def _clock_in_session() -> datetime:
    """时段闸门用注入的时钟/日历固定成"交易时间内的北京时间"。

    本文件关心的是适配器与 xtquant 的接口口径；闸门自己怎么拦、拦得对不对，
    在 tests/test_r7_window.py 里单独钉。真时钟会让这些测试随一天里的时间飘移。
    """
    return datetime(2026, 11, 20, 10, 0, tzinfo=BJT)


def _chan(trader, tmp_qmt_path, *, read_only=False, **kw):
    return QmtChannel(
        account=kw.pop("account", "1000000365"),
        path=tmp_qmt_path,
        session_id=42,
        confirm_phrase=PHRASE,
        read_only=read_only,
        trader=trader,
        require_path_exists=True,
        clock=kw.pop("clock", _clock_in_session),
        trading_day=kw.pop("trading_day", _always_trading),
        **kw,
    )


def _req(cid="paper1/2026-11-20/001@abcdef12", symbol="510300.SH", side="buy", qty=1000, price=3.5):
    return OrderRequest(client_order_id=cid, symbol=symbol, side=side, quantity=qty, price=price)


# ------------------------------------------------------------------ 1 连接七步


def test_1a_connect_returns_nonzero_raises(env_confirm_ok, tmp_qmt_path, trader):
    trader.fail_connect = True
    with pytest.raises(QmtConnectError) as exc:
        _chan(trader, tmp_qmt_path)
    assert "connect 返回" in str(exc.value)


def test_1b_subscribe_returns_nonzero_raises(env_confirm_ok, tmp_qmt_path, trader):
    trader.fail_subscribe = True
    with pytest.raises(QmtSubscribeError):
        _chan(trader, tmp_qmt_path)


def test_1c_happy_path_calls_register_start_connect_subscribe_in_order(
    env_confirm_ok, tmp_qmt_path, trader
):
    calls: list[str] = []
    orig_register = trader.register_callback
    orig_start = trader.start
    orig_connect = trader.connect
    orig_subscribe = trader.subscribe

    def _wrap(name, fn):
        def inner(*a, **kw):
            calls.append(name)
            return fn(*a, **kw)

        return inner

    trader.register_callback = _wrap("register_callback", orig_register)
    trader.start = _wrap("start", orig_start)
    trader.connect = _wrap("connect", orig_connect)
    trader.subscribe = _wrap("subscribe", orig_subscribe)

    _chan(trader, tmp_qmt_path)
    assert calls == ["register_callback", "start", "connect", "subscribe"]


# ---------------------------------------------------------------- 2 confirm_phrase


def test_2a_missing_env_rejects(monkeypatch, tmp_qmt_path, trader):
    monkeypatch.delenv("QMT_CONFIRM", raising=False)
    with pytest.raises(QmtConfirmMismatch):
        _chan(trader, tmp_qmt_path)


def test_2b_env_mismatch_rejects(monkeypatch, tmp_qmt_path, trader):
    monkeypatch.setenv("QMT_CONFIRM", "我不小心按下了")
    with pytest.raises(QmtConfirmMismatch):
        _chan(trader, tmp_qmt_path)


def test_2c_nondefault_phrase_needs_matching_env(monkeypatch, tmp_qmt_path, trader):
    monkeypatch.setenv("QMT_CONFIRM", "第二把锁")
    ch = QmtChannel(
        account="1000000365",
        path=tmp_qmt_path,
        session_id=42,
        confirm_phrase="第二把锁",
        trader=trader,
    )
    assert ch.connected


# -------------------------------------------------------------------- 3 只读模式


def test_3a_read_only_blocks_submit_and_cancel(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path, read_only=True)
    with pytest.raises(ReadOnlyMode):
        ch.submit(_req())
    with pytest.raises(ReadOnlyMode):
        ch.cancel("whatever")
    # query / heartbeat 允许
    status = ch.query("paper1/2026-11-20/001@abcdef12")
    assert status.status in ("unknown", "pending", "submitted", "accepted")
    assert ch.heartbeat() is True
    # 关键：一次 order_stock 都不该发生
    assert trader.order_stock_calls == 0


def test_3b_read_only_rejects_even_if_cache_has_the_cid(env_confirm_ok, tmp_qmt_path, trader):
    """即使之前 submit 过、缓存里有 cid，read_only=True 也不允许 cancel。"""
    ch = _chan(trader, tmp_qmt_path, read_only=True)
    with pytest.raises(ReadOnlyMode):
        ch.cancel("paper1/2026-11-20/001@abcdef12")


# ------------------------------------------------------------------ 4 报单幂等


def test_4_repeat_submit_returns_same_ack_without_second_call(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    first = ch.submit(_req())
    calls_after_first = trader.order_stock_calls
    second = ch.submit(_req())
    assert first is second, "同 cid 必须返回同一个 ack 对象"
    assert trader.order_stock_calls == calls_after_first, "第二次不再调 order_stock"
    assert first.status == "accepted"
    assert first.external_id is not None


def test_4b_distinct_cid_triggers_distinct_calls(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    ch.submit(_req(cid="paper1/2026-11-20/001@abcdef12"))
    ch.submit(_req(cid="paper1/2026-11-20/002@abcdef12"))
    assert trader.order_stock_calls == 2


# ----------------------------------------------------------- 5 order_remark 反查


def test_5_restart_still_finds_order_by_hash(env_confirm_ok, tmp_qmt_path, trader):
    """模拟进程重启：新 channel 实例（缓存全空），仍然能通过 remark 找回订单。"""
    ch_a = _chan(trader, tmp_qmt_path)
    ack = ch_a.submit(_req())
    assert ack.external_id is not None
    # 新 channel 相当于重启后
    ch_b = _chan(trader, tmp_qmt_path)
    assert ch_b._cache == {}, "新实例本地缓存必须是空的"
    status = ch_b.query(ack.client_order_id)
    # 状态应该从当日订单表回来（fake 默认 STATUS_REPORTED = 50 = accepted）
    assert status.status == "accepted"
    # order_id 应该被补齐，cancel 从此可用
    assert ch_b._cache[ack.client_order_id].order_id > 0
    cancel_ack = ch_b.cancel(ack.client_order_id)
    assert cancel_ack.status == "pending"


def test_5b_unknown_remark_returns_unknown_not_crash(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    status = ch.query("paper1/2026-11-20/999@nope9999")
    assert status.status == "unknown"
    assert "未匹配到 remark" in status.reason


def test_5c_query_none_ambiguous_maps_to_unknown(env_confirm_ok, tmp_qmt_path, trader):
    """U1 §2.1：query_stock_orders 返 None 是失败/空，无法区分——适配器不猜。"""
    ch = _chan(trader, tmp_qmt_path)
    trader.fail_query_none = True
    status = ch.query("paper1/2026-11-20/001@abcdef12")
    assert status.status == "unknown"
    assert "None" in status.reason


# ---------------------------------------------------------- 6 断线不自动重连


def test_6a_heartbeat_does_not_call_connect(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    before = trader.connect_calls
    assert ch.heartbeat() is True
    assert trader.connect_calls == before, "heartbeat 不应触发 connect"


def test_6b_after_disconnect_submit_raises_without_reconnect(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    ch.connected = False  # 模拟推送 on_disconnected
    trader.connected = False
    assert ch.heartbeat() is False
    with pytest.raises(Disconnected):
        ch.submit(_req(cid="paper1/2026-11-20/003@abcdef12"))
    assert trader.connect_calls == 1, "重连必须由上层显式发起，适配器不擅自 connect"


def test_6c_query_also_refuses_when_disconnected(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    ch.connected = False
    with pytest.raises(Disconnected):
        ch.query("whatever")


# ------------------------------------------------------------------ 7 状态映射


@pytest.mark.parametrize(
    "code,expected",
    [
        (XT_UNREPORTED, "pending"),
        (XT_WAIT_REPORTING, "submitted"),
        (XT_REPORTED, "accepted"),
        (XT_REPORTED_CANCEL, "accepted"),
        (XT_PARTSUCC_CANCEL, "partial"),
        (XT_PART_CANCEL, "cancelled"),
        (XT_CANCELED, "cancelled"),
        (XT_PART_SUCC, "partial"),
        (XT_SUCCEEDED, "filled"),
        (XT_JUNK, "rejected"),
        (XT_UNKNOWN, "unknown"),
    ],
)
def test_7_status_map_covers_full_table(env_confirm_ok, tmp_qmt_path, trader, code, expected):
    ch = _chan(trader, tmp_qmt_path)
    ack = ch.submit(_req())
    order_id = int(ack.external_id)
    trader.set_order_state(order_id, code, traded_volume=200, traded_price=3.5)
    status = ch.query(ack.client_order_id)
    assert status.status == expected


def test_7b_status_map_has_no_missing_code():
    """48–57 + 255 全部要在 STATUS_MAP 里，未来加值要显式处理。"""
    for code in list(range(48, 58)) + [255]:
        assert code in STATUS_MAP, f"缺少 order_status={code} 的映射"


def test_7c_partial_maps_filled_quantity_and_price(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    ack = ch.submit(_req(qty=1000))
    order_id = int(ack.external_id)
    trader.set_order_state(order_id, XT_PART_SUCC, traded_volume=400, traded_price=3.51)
    st = ch.query(ack.client_order_id)
    assert st.status == "partial"
    assert st.filled_quantity == 400
    assert st.avg_fill_price == pytest.approx(3.51)


def test_7d_junk_carries_status_msg_as_reason(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    ack = ch.submit(_req())
    order_id = int(ack.external_id)
    trader.set_order_state(order_id, XT_JUNK, status_msg="资金不足")
    st = ch.query(ack.client_order_id)
    assert st.status == "rejected"
    assert "资金不足" in st.reason


# ------------------------------------------------------------ 8 回调只入队


def test_8_callback_does_not_issue_sync_query(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    baseline = trader.sync_query_total
    # submit 会触发一次 fake 里的 on_stock_order 推送
    ch.submit(_req())
    assert trader.sync_query_in_callback == 0, "回调里绝对不允许调 query_stock_orders"
    assert trader.sync_query_total == baseline, "submit 期间不应触发同步查询"


def test_8b_pushed_status_lands_in_queue(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    ack = ch.submit(_req())
    order_id = int(ack.external_id)
    trader.set_order_state(order_id, XT_PART_SUCC, traded_volume=300, traded_price=3.48)
    # 从队列里应能读到刚推的状态，且没做过同步查询
    assert trader.sync_query_in_callback == 0
    entries = list(ch._status_queue)
    hit = [e for e in entries if e.get("status") == "partial"]
    assert hit, f"partial 推送应进队列：{entries}"
    assert hit[0]["traded_volume"] == 300


# ------------------------------------------------------- 9 mode=live 缺配置


def test_9a_missing_account_rejected(env_confirm_ok, tmp_qmt_path, trader):
    with pytest.raises(QmtConfigError):
        QmtChannel(
            account="",
            path=tmp_qmt_path,
            session_id=42,
            confirm_phrase=PHRASE,
            trader=trader,
        )


def test_9b_missing_path_rejected(env_confirm_ok, trader):
    with pytest.raises(QmtConfigError):
        QmtChannel(
            account="1000000365",
            path="",
            session_id=42,
            confirm_phrase=PHRASE,
            trader=trader,
        )


def test_9c_nonexistent_path_rejected(env_confirm_ok, trader, tmp_path):
    with pytest.raises(QmtConfigError):
        QmtChannel(
            account="1000000365",
            path=str(tmp_path / "does_not_exist"),
            session_id=42,
            confirm_phrase=PHRASE,
            trader=trader,
        )


def test_9d_zero_session_id_rejected(env_confirm_ok, tmp_qmt_path, trader):
    with pytest.raises(QmtConfigError):
        QmtChannel(
            account="1000000365",
            path=tmp_qmt_path,
            session_id=0,
            confirm_phrase=PHRASE,
            trader=trader,
        )


# --------------------------------------------------- remark 生成规则与 ASCII 限制


def test_remark_is_24_ascii_bytes(env_confirm_ok):
    for cid in [
        "paper1/2026-11-20/001@abcdef12",
        "a" * 60,
        "账户/2026-11-20/001@abcdef12",  # 中文也不进 remark，只进 hash
    ]:
        r = make_remark(cid)
        assert len(r) == 24
        r.encode("ascii")  # 抛异常就是失败
        assert r.startswith("Q")


def test_remark_is_deterministic(env_confirm_ok):
    """同 cid 无论何时算都得到同 remark——重启对账的基础。"""
    cid = "paper1/2026-11-20/007@abcdef12"
    assert make_remark(cid) == make_remark(cid)


def test_remark_prefix_over_one_char_rejected():
    with pytest.raises(QmtConfigError):
        make_remark("whatever", prefix="QQ")


# ------------------------------------------------------------ cancel 边界


def test_cancel_unknown_cid_raises(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    with pytest.raises(UnknownClientOrder):
        ch.cancel("paper1/2026-11-20/999@nothere")


def test_cancel_after_submit_uses_cached_order_id(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    ack = ch.submit(_req())
    result = ch.cancel(ack.client_order_id)
    assert result.status == "pending"
    order_id = int(ack.external_id)
    # U1 §1.3：cancel_order_stock 返 0 只等于"撤单指令发出去了"，柜台先把状态推到
    # 51 已报待撤。适配器不许把这一步当已撤——否则对账会提前把单子记成 cancelled。
    assert trader.orders[order_id].status == XT_REPORTED_CANCEL
    assert ch.query(ack.client_order_id).status == "accepted"
    # 真正的终态要靠后续推送/查询确认（51 → 54）
    trader.set_order_state(order_id, XT_CANCELED)
    assert ch.query(ack.client_order_id).status == "cancelled"


# ------------------------------------------------- 拒单：order_stock 返回 -1


def test_order_stock_minus_one_maps_to_rejected_ack(env_confirm_ok, tmp_qmt_path, trader):
    ch = _chan(trader, tmp_qmt_path)
    trader.reject_submit = True
    ack = ch.submit(_req(cid="paper1/2026-11-20/004@abcdef12"))
    assert ack.status == "rejected"
    assert ack.external_id is None
    assert "-1" in ack.reason


# ------------------------------------------------------- 10 与执行器的接线（R7 §接线）


def test_10a_executor_config_rejects_incomplete_qmt():
    """mode=live 缺 [qmt] 段任一字段都在 ExecutorConfig.__post_init__ 抛，不静默降级。"""
    from quant.live.executor import ExecutionConfigError, ExecutorConfig, QmtConfig

    with pytest.raises(ExecutionConfigError, match="mode=live"):
        ExecutorConfig(mode="live")
    with pytest.raises(ExecutionConfigError, match="session_id"):
        ExecutorConfig(
            mode="live",
            qmt=QmtConfig(path="C:/x", account="1000000365", session_id=0),
        )
    # 补齐后不抛
    ExecutorConfig(
        mode="live",
        qmt=QmtConfig(path="C:/x", account="1000000365", session_id=42),
    )


def test_10b_load_execution_config_reads_qmt_section(tmp_path):
    import tomllib

    from quant.live import executor as ex

    content = """
[auto_trade]
enabled = true
mode = "live"
confirm_phrase = "测试口令"

[qmt]
path = "D:/迅投_QMT/userdata_mini"
session_id = 4242
account = "1000000365"
account_type = "STOCK"
strategy_name = "quant-r7"
order_remark_prefix = "Z"
"""
    toml_path = tmp_path / "execution.toml"
    toml_path.write_text(content, encoding="utf-8")
    cfg = ex.load_execution_config(toml_path)
    assert cfg.mode == "live"
    assert cfg.confirm_phrase == "测试口令"
    assert cfg.qmt.session_id == 4242
    assert cfg.qmt.order_remark_prefix == "Z"
    # 校验 tomllib 能原样读回
    raw = tomllib.loads(content)
    assert raw["qmt"]["account"] == "1000000365"


def test_10c_triple_gate_blocks_live_without_qmt_confirm(monkeypatch, tmp_path):
    """mode=live 但环境变量 QMT_CONFIRM 不匹配 → gate 拦下，不进入 QmtChannel 构造。"""
    from quant.live import executor as ex
    from quant.ops import commands_live

    content = """
[auto_trade]
enabled = true
mode = "live"
confirm_phrase = "测试口令"

[qmt]
path = "D:/fake/userdata_mini"
session_id = 4242
account = "1000000365"
"""
    toml_path = tmp_path / "execution.toml"
    toml_path.write_text(content, encoding="utf-8")
    original = ex.load_execution_config
    monkeypatch.setattr(ex, "load_execution_config", lambda path=None: original(toml_path))
    monkeypatch.delenv("QMT_CONFIRM", raising=False)
    # 用 monkeypatch 把 control.load() 也换成全开
    from quant import control

    class _Switches:
        frozen = False
        execution = True

    class _Controls:
        master = True

        def for_account(self, name):
            return _Switches()

    monkeypatch.setattr(control, "load", lambda: _Controls())
    open_, reason = commands_live._triple_gate("paper1")
    assert open_ is False
    assert "QMT_CONFIRM" in reason


def test_10d_executor_builds_qmt_channel_when_channel_injected(
    env_confirm_ok, tmp_qmt_path, trader
):
    """Executor 允许注入 channel；用 fake 走完 submit → poll → reconcile 全流程。"""
    from datetime import date

    from quant.execution.ticket import Ticket, TicketLine
    from quant.live import executor as ex

    qmt = _chan(trader, tmp_qmt_path)
    cfg = ex.ExecutorConfig(
        enabled=True,
        mode="live",
        qmt=ex.QmtConfig(path=tmp_qmt_path, session_id=42, account="1000000365"),
    )
    executor = ex.Executor(cfg, channel=qmt)
    ticket = Ticket(
        account="paper1",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[
            TicketLine(
                symbol="510300.SH",
                name="沪深300ETF",
                side="buy",
                quantity=1000,
                reference_price=3.5,
                limit_price=3.5,
                amount=3500.0,
            )
        ],
        blocked=[],
        warnings=[],
    )
    account_dir = Path(tmp_qmt_path).parent / "accounts" / "paper1"
    account_dir.mkdir(parents=True, exist_ok=True)
    result = executor.submit_ticket(
        ticket, account_dir, nav=100000.0, targets={"510300.SH": 0.5}, gate_open=True
    )
    assert result.error == ""
    assert len(result.submitted) == 1
    assert result.submitted[0].status == "accepted"
    # fake 里 order_stock 应被调用 1 次
    assert trader.order_stock_calls == 1
    # fake 默认状态是 50=REPORTED，query 应映射到 accepted
    trade_day = date.fromisoformat(ticket.trade_date)
    orders = executor.poll(account_dir, trade_day)
    assert orders and orders[0].status == "accepted"


def test_10e_sim_mode_still_works_after_r7():
    """回归护栏：mode=sim 不受 R7 改动影响。"""
    from quant.live import executor as ex
    from quant.live.sim_channel import SimChannel

    cfg = ex.ExecutorConfig(enabled=True, mode="sim")
    e = ex.Executor(cfg)
    assert isinstance(e.channel, SimChannel)


# -------------------------------------------------- 11 同 session connect 间隔（规格 §硬约束）


class Clock:
    """可控时钟，替代 time.time 验证 3 秒下限。"""

    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_11_connect_interval_first_attempt_passes(tmp_path):
    stamp = tmp_path / "qmt_session_42.connect"
    check_connect_interval(42, clock=Clock(1_000.0), stamp_path=stamp)
    assert float(stamp.read_text()) == pytest.approx(1_000.0)


def test_11b_connect_interval_blocks_rerapid_reconnect(tmp_path):
    """不足 3 秒的第二次 connect 直接拦住，并把要等多久说清楚。"""
    stamp = tmp_path / "qmt_session_42.connect"
    check_connect_interval(42, clock=Clock(1_000.0), stamp_path=stamp)
    clock = Clock(1_002.5)
    with pytest.raises(QmtConnectError, match="只有 2.50 秒") as exc:
        check_connect_interval(42, clock=clock, stamp_path=stamp)
    assert "等 0.50 秒再试" in str(exc.value)


def test_11c_connect_interval_allows_after_the_gap(tmp_path):
    stamp = tmp_path / "qmt_session_42.connect"
    check_connect_interval(42, clock=Clock(1_000.0), stamp_path=stamp)
    check_connect_interval(42, clock=Clock(1_003.001), stamp_path=stamp)
    assert float(stamp.read_text()) == pytest.approx(1_003.001)


def test_11d_blocked_attempt_does_not_push_the_stamp_forward(tmp_path):
    """被拦下时不刷新时间戳，否则连着重试会把等待时间越推越长。"""
    stamp = tmp_path / "qmt_session_42.connect"
    check_connect_interval(42, clock=Clock(1_000.0), stamp_path=stamp)
    for now in (1_001.0, 1_002.0, 1_002.9):
        with pytest.raises(QmtConnectError):
            check_connect_interval(42, clock=Clock(now), stamp_path=stamp)
    assert float(stamp.read_text()) == pytest.approx(1_000.0)
    check_connect_interval(42, clock=Clock(1_003.0), stamp_path=stamp)


def test_11e_corrupt_stamp_file_is_tolerated(tmp_path):
    """文件被写坏或第一次运行时不存在，都当作「没有历史」而不是失败。"""
    stamp = tmp_path / "qmt_session_42.connect"
    stamp.write_bytes(b"\x00\xff garbage")
    check_connect_interval(42, clock=Clock(1_000.0), stamp_path=stamp)
    assert float(stamp.read_text()) == pytest.approx(1_000.0)


def test_11f_different_sessions_do_not_block_each_other(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "quant.live.qmt.connect_stamp_path",
        lambda sid: tmp_path / f"qmt_session_{sid}.connect",
    )
    clock = Clock(1_000.0)
    check_connect_interval(42, clock=clock)
    clock.advance(0.1)
    check_connect_interval(43, clock=clock)  # 换 session 不受 42 的限制


def test_11g_import_real_trader_checks_interval(monkeypatch, tmp_path):
    """真正要连客户端的那条路上，先过 3 秒检查再构造 XtQuantTrader。"""
    calls: list[int] = []
    monkeypatch.setitem(sys.modules, "xtquant", type(sys)("xtquant"))
    module = type(sys)("xtquant.xttrader")
    module.XtQuantTrader = fxq.XtQuantTrader
    monkeypatch.setitem(sys.modules, "xtquant.xttrader", module)
    monkeypatch.setattr(
        "quant.live.qmt.check_connect_interval",
        lambda sid, **kw: calls.append(sid),
    )
    trader = QmtChannel._import_real_trader(str(tmp_path), 42)
    assert isinstance(trader, fxq.XtQuantTrader)
    assert calls == [42]


def test_11h_import_real_trader_without_xtquant(monkeypatch):
    """没装 xtquant 的机器上给可读的 QmtImportError，不是裸 traceback（完成标准 3）。"""
    monkeypatch.setitem(sys.modules, "xtquant", None)
    monkeypatch.setitem(sys.modules, "xtquant.xttrader", None)
    with pytest.raises(QmtImportError, match="未安装 xtquant"):
        QmtChannel._import_real_trader("C:/nonexistent", 42)


def test_11i_injected_trader_skips_the_stamp_file(env_confirm_ok, tmp_qmt_path, trader, tmp_path):
    """注入 trader（测试、或自行控制重连的上层）不该碰 runs/live 里的时间戳文件。"""
    before = set(tmp_path.rglob("qmt_session_*.connect"))
    _chan(trader, tmp_qmt_path)
    assert set(tmp_path.rglob("qmt_session_*.connect")) == before
    assert connect_stamp_path(42).name == "qmt_session_42.connect"
    assert CONNECT_MIN_INTERVAL == 3.0


# ================================================ 12 独立评审返工项（review/R7_review_findings）


def test_12a_disconnected_is_one_class_across_channels():
    """评审 D1：执行器只 catch 一个 Disconnected；两个通道各定义同名类会让 mode=live 断线崩掉命令。"""
    from quant.live import channel as ch_module
    from quant.live import executor as ex
    from quant.live import qmt as qmt_module
    from quant.live import sim_channel as sim

    assert qmt_module.Disconnected is ch_module.Disconnected
    assert sim.Disconnected is ch_module.Disconnected
    assert ex.Disconnected is ch_module.Disconnected


def test_12b_live_channel_disconnect_does_not_crash_poll(env_confirm_ok, tmp_qmt_path, trader):
    """评审 D1 的行为面：真通道断线后 poll 必须走「留未决」分支，而不是抛到命令层。"""
    from datetime import date

    from quant.execution.ticket import Ticket, TicketLine
    from quant.live import executor as ex

    qmt_channel = _chan(trader, tmp_qmt_path)
    cfg = ex.ExecutorConfig(
        enabled=True,
        mode="live",
        qmt=ex.QmtConfig(path=tmp_qmt_path, session_id=42, account="1000000365"),
    )
    executor = ex.Executor(cfg, channel=qmt_channel)
    ticket = Ticket(
        account="paper1",
        signal_date="2026-11-19",
        trade_date="2026-11-20",
        lines=[
            TicketLine(
                symbol="510300.SH",
                name="沪深300ETF",
                side="buy",
                quantity=1000,
                reference_price=3.5,
                limit_price=3.5,
                amount=3500.0,
            )
        ],
    )
    account_dir = Path(tmp_qmt_path).parent / "accounts" / "live1"
    account_dir.mkdir(parents=True, exist_ok=True)
    result = executor.submit_ticket(
        ticket, account_dir, nav=100000.0, targets={"510300.SH": 0.5}, gate_open=True
    )
    assert result.submitted, result.error
    # 客户端掉线：trader 自己说没连着，但 on_disconnected 推送不一定收得到
    trader.connected = False
    orders = executor.poll(account_dir, date.fromisoformat(ticket.trade_date))
    assert orders and orders[0].status in {"pending", "submitted", "accepted"}, orders
    # 断线后 submit 必须被拒，且仍然不重连
    with pytest.raises(Disconnected):
        qmt_channel.submit(_req(cid="paper1/2026-11-20/009@abcdef12"))
    assert trader.connect_calls == 1


def test_12c_position_push_is_queued_not_queried(env_confirm_ok, tmp_qmt_path, trader):
    """评审 D3：持仓/账号状态推送要有地方收，且依旧只做入队，不在回调里查询。"""
    chan = _chan(trader, tmp_qmt_path)

    class _Pos:
        stock_code = "510300.SH"
        volume = 1000

    trader._dispatch(chan._bridge.on_stock_position, _Pos())
    trader._dispatch(chan._bridge.on_account_status, object())
    info = chan.drain_info()
    assert [kind for kind, _ in info] == ["position", "account_status"]
    assert trader.sync_query_total == 0, "回调里绝不能出现同步查询"
    assert trader.sync_query_in_callback == 0


def test_12d_disconnect_push_clears_flag_without_connect(env_confirm_ok, tmp_qmt_path, trader):
    """评审 D1 的另一半：收到 on_disconnected 推送时置旗标，但绝不自己 connect。"""
    chan = _chan(trader, tmp_qmt_path)
    before = trader.connect_calls
    trader._dispatch(chan._bridge.on_disconnected)
    assert chan.connected is False
    assert chan.heartbeat() is False
    assert trader.connect_calls == before
    assert [kind for kind, _ in chan.drain_info()] == ["disconnected"]


def test_12e_remark_digest_matches_the_specified_sha1_rule(env_confirm_ok):
    """评审 D4（不改代码，改成把理由钉在测试里）：规格 §幂等 明确写 sha1。

    remark 只是把长 cid 压进柜台 24 字节备注位，不参与安全判断；
    `order.ticket_fingerprint` 用 sha256 是另一回事（清单版本指纹，要抗碰撞）。
    这条测试的作用是让两处散列**不一致**这件事必须是被知道、被写下来的，而不是无意跑偏。
    """
    import hashlib

    cid = "paper1/2026-11-20/001@abcdef12"
    expect = "Q" + hashlib.sha1(cid.encode("utf-8")).hexdigest()[:23]
    assert make_remark(cid) == expect
    assert len(make_remark(cid).encode("ascii")) == 24


def test_12f_stamp_write_is_atomic_and_leaves_no_temp(tmp_path):
    """评审 D5：时间戳走临时文件 + os.replace；成功后目录里只剩正式文件。

    时间戳单独放一个子目录：本文件有 autouse 的 QUANT_HOME（留痕、日历都写进 tmp_path），
    直接在 tmp_path 上断言"目录里只剩这一个文件"会把那些无关的目录也算进来。
    """
    home = tmp_path / "live"
    home.mkdir()
    stamp = home / "qmt_session_42.connect"
    check_connect_interval(42, clock=Clock(1_000.0), stamp_path=stamp)
    check_connect_interval(42, clock=Clock(2_000.0), stamp_path=stamp)
    assert sorted(p.name for p in home.iterdir()) == [stamp.name]
    assert float(stamp.read_text()) == pytest.approx(2_000.0)


def test_12g_stamp_write_failure_refuses_to_connect(tmp_path, monkeypatch):
    """写不下时间戳就拒绝连接：没有时间戳保护的重连正是 3 秒限制要防的事。"""
    stamp = tmp_path / "qmt_session_42.connect"
    check_connect_interval(42, clock=Clock(1_000.0), stamp_path=stamp)

    def boom(self, *a, **kw):
        raise OSError("只读文件系统")

    monkeypatch.setattr(Path, "write_text", boom)
    with pytest.raises(QmtConnectError, match="无法记录"):
        check_connect_interval(42, clock=Clock(2_000.0), stamp_path=stamp)
    monkeypatch.undo()
    assert float(stamp.read_text()) == pytest.approx(1_000.0), "失败时不能破坏旧时间戳"
