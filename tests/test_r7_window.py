"""第 7 轮返工：本地时段闸门 `quant.live.window`（评审发现 P1-6）。

闸门保护的是"别在柜台行为未知的时间里把真钱发出去"。所以这里的测试重点不是
"该放行的放行"，而是**任何一条判断依据缺失时它必须拒绝**：时钟不是北京时间、
日历确认不了今天是不是交易日、时刻不在窗口里——三种都拦。

全部用注入的时钟与日历，不依赖跑测试这台机器当前是几点。
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta, timezone
from datetime import time as dtime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_xtquant as fxq  # noqa: E402

from quant.data import calendar  # noqa: E402
from quant.live.channel import OrderRequest  # noqa: E402
from quant.live.qmt import (  # noqa: E402
    DEFAULT_CONFIRM_PHRASE,
    QmtChannel,
    ReadOnlyMode,
)
from quant.live.window import (  # noqa: E402
    CANCEL_WINDOWS,
    SUBMIT_WINDOWS,
    TradingWindowBlocked,
    _in_window,
    check_trading_window,
    default_trading_day_checker,
    is_beijing_clock,
    utc_now,
)

BJT = timezone(timedelta(hours=8))
# 2026-11-23 是周一；闸门只看时刻，交易日由注入的判断函数决定
DAY = date(2026, 11, 23)


def at(hour: int, minute: int, second: int = 0, *, tz=BJT) -> datetime:
    return datetime(DAY.year, DAY.month, DAY.day, hour, minute, second, tzinfo=tz)


def always_trading(_day: date) -> bool:
    return True


def never_trading(_day: date) -> bool:
    return False


def unknown_trading(_day: date) -> None:
    return None


def check(now, *, action="submit", trading_day=always_trading):
    return check_trading_window(now, action=action, trading_day=trading_day)


# ---------------------------------------------------------------- 窗口表本身


def test_报单窗口含起点与终点但不含午休():
    first_start, first_end = SUBMIT_WINDOWS[0]
    assert first_start == dtime(9, 15)
    assert first_end == dtime(9, 25, 59)
    assert _in_window(dtime(11, 30), SUBMIT_WINDOWS[1]) is True
    assert _in_window(dtime(11, 30, 1), SUBMIT_WINDOWS[1]) is False
    assert _in_window(dtime(12, 0), SUBMIT_WINDOWS[1]) is False
    assert _in_window(dtime(12, 59, 59), SUBMIT_WINDOWS[2]) is False
    assert _in_window(dtime(14, 57), SUBMIT_WINDOWS[2]) is True
    assert _in_window(dtime(14, 58), SUBMIT_WINDOWS[2]) is False


def test_撤单窗口两头比报单宽但仍不含午休():
    assert CANCEL_WINDOWS[0][0] < SUBMIT_WINDOWS[0][0]  # 9:10 早于 9:15
    assert CANCEL_WINDOWS[-1][1] > SUBMIT_WINDOWS[-1][1]  # 15:05 晚于 14:57
    for start, end in CANCEL_WINDOWS:
        assert not _in_window(dtime(12, 0), (start, end)), "午休不该在撤单窗口里"


# ---------------------------------------------------------------- 报单窗口


@pytest.mark.parametrize(
    "moment",
    [
        at(9, 15),  # 开盘集合竞价起点（含）
        at(9, 20),
        at(9, 25, 59),  # 集合竞价终点（含）
        at(9, 30),  # 连续竞价起点
        at(10, 30),
        at(11, 30),  # 上午收盘那一刻仍算窗口内
        at(13, 0),
        at(14, 0),
        at(14, 57),  # 下午窗口右端（含）
    ],
)
def test_报单允许的时刻(moment):
    note = check(moment)
    assert "报单窗口内" in note


@pytest.mark.parametrize(
    "moment",
    [
        at(8, 30),
        at(9, 14, 59),
        at(9, 26),  # 集合竞价与连续竞价之间的 4 分钟
        at(11, 30, 1),
        at(12, 0),  # 午休
        at(12, 59, 59),
        at(14, 58),  # 尾盘集合竞价：柜台行为未核实，不报
        at(15, 0),
        at(15, 30),
        at(23, 0),
    ],
)
def test_报单拒绝的时刻(moment):
    with pytest.raises(TradingWindowBlocked) as exc:
        check(moment)
    assert "不在报单允许的时段内" in str(exc.value)
    assert "U1 §5.2" in str(exc.value), "要说清这条限制来自哪里"


# ---------------------------------------------------------------- 撤单窗口


@pytest.mark.parametrize(
    "moment",
    [at(9, 10), at(9, 12), at(10, 0), at(11, 30), at(13, 0), at(14, 59), at(15, 0), at(15, 5)],
)
def test_撤单允许的时刻(moment):
    note = check(moment, action="cancel")
    assert "撤单窗口内" in note


@pytest.mark.parametrize("moment", [at(9, 9, 59), at(11, 31), at(12, 30), at(15, 5, 1)])
def test_撤单拒绝的时刻(moment):
    with pytest.raises(TradingWindowBlocked) as exc:
        check(moment, action="cancel")
    assert "不在撤单允许的时段内" in str(exc.value)


# ---------------------------------------------------------------- 三道依据


def test_非交易日即使在窗口内也拒绝():
    with pytest.raises(TradingWindowBlocked) as exc:
        check(at(10, 0), trading_day=never_trading)
    assert f"{DAY} 不是交易日" in str(exc.value)


def test_日历确认不了时按不能报处理():
    with pytest.raises(TradingWindowBlocked) as exc:
        check(at(10, 0), trading_day=unknown_trading)
    assert "确认不了" in str(exc.value)
    assert "quant update-data" in str(exc.value), "要给出可操作的下一步"


def test_交易日判断先于窗口判断():
    # 既是周末又不在窗口里：先说"不是交易日"，别让人以为改个时间就能报
    with pytest.raises(TradingWindowBlocked) as exc:
        check(at(12, 0), trading_day=never_trading)
    assert "不是交易日" in str(exc.value)


@pytest.mark.parametrize("tz", [UTC, timezone(timedelta(hours=9)), timezone(timedelta(hours=-5))])
def test_时钟不是北京时间就整体拒绝(tz):
    with pytest.raises(TradingWindowBlocked) as exc:
        check(at(10, 0, tz=tz))
    assert "本机时钟不是北京时间" in str(exc.value)


def test_时钟检查可以注入关掉以便单测其它分支():
    with pytest.raises(TradingWindowBlocked):
        check_trading_window(
            at(10, 0),
            trading_day=always_trading,
            clock_check=lambda _now: False,
        )


def test_naive时间按本机时区判断():
    """不带 tzinfo 的 datetime 按本机时区解释——这正是 `utc_now()` 必须带 tzinfo 的原因。"""
    if not is_beijing_clock(datetime(DAY.year, DAY.month, DAY.day, 10, 0)):
        pytest.skip("本机不是东八区，naive 时间在这种机器上会被判成时钟不对")
    assert is_beijing_clock(at(10, 0))


def test_utc_now带tzinfo且与本机时区一致():
    now = utc_now()
    assert now.tzinfo is not None, "闸门要靠 tzinfo 判断时区，裸时间会被本机时区左右"
    assert now.utcoffset() == datetime.now().astimezone().utcoffset()


def test_真实时钟喂给闸门时拒绝理由不该是时钟():
    """东八区的机器上，无论几点跑到这条测试，时钟这一关都该过；
    不在窗口里时给出的理由必须是时段，而不是把锅甩给时钟。"""
    now = utc_now()
    if now.utcoffset() != timedelta(hours=8):
        pytest.skip(f"本机时区偏移是 {now.utcoffset()}，不是东八区")
    assert is_beijing_clock(now)
    try:
        check(now)
    except TradingWindowBlocked as blocked:
        assert "本机时钟" not in str(blocked)
        assert "不在报单允许的时段内" in str(blocked) or "不是交易日" in str(blocked)


# ---------------------------------------------------------------- 默认日历判断


def test_默认日历判断在日历不可用时返回不知道(monkeypatch):
    def boom(_day):
        raise calendar.CalendarError("还没有交易日历")

    monkeypatch.setattr(calendar, "is_trading_day", boom)
    assert default_trading_day_checker()(DAY) is None


def test_默认日历判断透传结果(monkeypatch):
    monkeypatch.setattr(calendar, "is_trading_day", lambda _day: True)
    assert default_trading_day_checker()(DAY) is True
    monkeypatch.setattr(calendar, "is_trading_day", lambda _day: False)
    assert default_trading_day_checker()(DAY) is False


def test_默认日历判断读真实日历():
    # 2026-11-23 是周一；日历存在时应当认为是交易日（不存在则 CalendarError 转成 None）
    assert default_trading_day_checker()(DAY) in (True, None)


# ---------------------------------------------------------------- 通道接线


@pytest.fixture
def env_confirm(monkeypatch):
    monkeypatch.setenv("QMT_CONFIRM", DEFAULT_CONFIRM_PHRASE)


def _channel(tmp_path, *, clock, trading_day=always_trading, **kw):
    return QmtChannel(
        account="1000000365",
        path=str(tmp_path),
        session_id=42,
        confirm_phrase=DEFAULT_CONFIRM_PHRASE,
        trader=kw.pop("trader", fxq.XtQuantTrader(path="fake", session_id=42)),
        clock=clock,
        trading_day=trading_day,
        **kw,
    )


def _req(cid="paper1/2026-11-23/001@abcdef12", price=3.5):
    return OrderRequest(
        client_order_id=cid, symbol="510300.SH", side="buy", quantity=1000, price=price
    )


def test_闸门拦住报单时一次柜台调用都没有(env_confirm, tmp_path):
    ch = _channel(tmp_path, clock=lambda: at(12, 0))
    with pytest.raises(TradingWindowBlocked):
        ch.submit(_req())
    assert ch.trader.order_stock_calls == 0


def test_交易日未知时同样不发报单(env_confirm, tmp_path):
    ch = _channel(tmp_path, clock=lambda: at(10, 0), trading_day=unknown_trading)
    with pytest.raises(TradingWindowBlocked) as exc:
        ch.submit(_req())
    assert "确认不了" in str(exc.value)
    assert ch.trader.order_stock_calls == 0


def test_窗口内正常报单(env_confirm, tmp_path):
    ch = _channel(tmp_path, clock=lambda: at(9, 30))
    ack = ch.submit(_req())
    assert ack.status == "accepted"
    assert ch.trader.order_stock_calls == 1


def test_撤单被闸门拦住时返回拒撤而不是抛异常(env_confirm, tmp_path):
    """收盘对账靠撤单收尾；抛异常会把整条命令打崩，反而让人以为对账跑过了。"""
    ch = _channel(tmp_path, clock=lambda: at(10, 0))
    ack = ch.submit(_req())
    assert ack.status == "accepted"
    off_window = _channel(tmp_path, clock=lambda: at(12, 0), trader=ch.trader)
    result = off_window.cancel(_req().client_order_id)
    assert result.status == "rejected"
    assert "不在撤单允许的时段内" in result.reason
    # 柜台那张单状态没被动过
    order = next(iter(ch.trader.orders.values()))
    assert order.status == fxq.STATUS_REPORTED


def test_只读模式不看闸门(env_confirm, tmp_path):
    ch = _channel(tmp_path, clock=lambda: at(12, 0), read_only=True)
    with pytest.raises(ReadOnlyMode):
        ch.submit(_req())


def test_同内容重复报单在窗口外也拿回旧回执(env_confirm, tmp_path):
    """幂等缓存命中不往柜台重发，所以不该被闸门挡住——
    14:58 补跑昨天的未决单子时，这条决定了调用方看到的是"已受理"还是"时段闸门拒绝"。"""
    clock = {"now": at(9, 30)}
    ch = _channel(tmp_path, clock=lambda: clock["now"])
    first = ch.submit(_req())
    clock["now"] = at(20, 0)
    second = ch.submit(_req())
    assert second.status == "accepted"
    assert second.client_order_id == first.client_order_id
    assert ch.trader.order_stock_calls == 1
