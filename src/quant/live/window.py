"""本地时段闸门（第 7 轮评审 P1-6）。

U1 §5.2 明确写着：集合竞价与非交易时间的柜台行为**文档里没有任何说明，全部未核实**。
U1 §8 第 2、3 项给的处理建议是"非交易时段本地直接拒绝"。既然行为没人知道，就不能把
"发出去看看会怎样"当成正常路径——真实报单只在交易所确实开盘的时间里允许发出。

这个模块只做判断，不碰网络。它被 `QmtChannel.submit` / `cancel` 调用，
所以 mode=sim 的模拟通道、回测、研究都不受任何影响；`quant qmt-probe` 那样的只读探测
也不受影响（只读探测不报单）。

为什么没做成配置开关：一个"要不要守时"的开关，迟早会在某次赶时间的时候被顺手关掉，
而它拦的是真金白银。判断依据只有两个——本机时钟和交易日历，两者都不成立时一律拒绝。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta

from quant.live.channel import SubmitRefused

# 交易所的时段（北京时间）。左闭右闭都按这个表判定。
# 9:15–9:25 开盘集合竞价：调仓清单本来就是按这个窗口挂单设计的（见 docs/操作手册.md）。
# 9:30–11:30、13:00–14:57 连续竞价。
# 14:57 之后不设报单窗口：深市是收盘集合竞价、沪市尾盘不可撤单，柜台行为未核实，
# 宁可不报（要在那 3 分钟里报单，请人工在券商 App 里做）。
SUBMIT_WINDOWS: tuple[tuple[time, time], ...] = (
    (time(9, 15), time(9, 25, 59)),
    (time(9, 30), time(11, 30)),
    (time(13, 0), time(14, 57)),
)
# 撤单窗口比报单窗口两头各宽一点：开头宽是收盘对账要在 15:00 前后把没成交的单撤掉，
# 结尾宽是 9:10 起柜台就收预撤单。中间不放过午休——11:30–13:00 交易所根本不接收申报，
# 这时候发撤单指令属于"柜台行为没写清"的那一类，本地拦住更安全。
# UNVERIFIED: 14:57 之后、尤其 15:00–15:05 柜台到底还收不收撤单（深市收盘集合竞价不可撤单），
# 只有真终端能测（§6 清单第 3 项）。测出来不收，就把右边界收到 14:57。
CANCEL_WINDOWS: tuple[tuple[time, time], ...] = (
    (time(9, 10), time(11, 30)),
    (time(13, 0), time(15, 5)),
)

# 窗口是按北京时间写的。机器时区不对，判断就没有意义。
BEIJING_OFFSET = timedelta(hours=8)


class TradingWindowBlocked(SubmitRefused):
    """不在允许的交易时段内，本地拒绝把委托发给柜台。"""


def default_trading_day_checker() -> Callable[[date], bool | None]:
    """返回一个"这天是不是交易日"的判断函数。

    日历缺失或覆盖不到时返回 None（意思是"不知道"），调用方按"不敢报"处理——
    与 U1 硬约束里"查询失败不等于没有"是同一种口径。
    """
    from quant.data import calendar

    def check(day: date) -> bool | None:
        try:
            return calendar.is_trading_day(day)
        except calendar.CalendarError:
            return None

    return check


def is_beijing_clock(now: datetime) -> bool:
    """本机时钟是不是北京时间（±8 小时）。带 tzinfo 的按 tzinfo 判，不带的按本地时区判。"""
    if now.tzinfo is None:
        offset = datetime.now().astimezone().utcoffset()
    else:
        offset = now.utcoffset()
    return offset is not None and offset == BEIJING_OFFSET


def _in_window(moment: time, window: tuple[time, time]) -> bool:
    """窗口两端都含。测试直接用它钉住"含起点终点"这个口径。"""
    return window[0] <= moment <= window[1]


def check_trading_window(
    now: datetime,
    *,
    action: str = "submit",
    trading_day: Callable[[date], bool | None] | None = None,
    clock_check: Callable[[datetime], bool] = is_beijing_clock,
) -> str:
    """允许发出这笔委托吗？允许返回说明文字，不允许抛 TradingWindowBlocked。

    三道判断，任一不成立都拒绝，并把拒绝理由说清楚：

    1. 时钟必须是北京时间——否则下面两个判断全部失效；
    2. 今天必须是交易日——日历不知道就当不能报，让人先 `quant update-data`；
    3. 当前时刻必须落在窗口里——报单窗口窄（集合竞价 + 两段连续竞价，14:57 之前），
       撤单窗口两头各宽一点，但同样不含午休。
    """
    label = "报单" if action == "submit" else "撤单"
    if not clock_check(now):
        raise TradingWindowBlocked(
            f"本机时钟不是北京时间（UTC+8），时段闸门没法判断现在是几点，{label}已拒绝。"
            "请把系统时区调成 (UTC+08:00) 北京、重庆、香港、乌鲁木齐后重试。"
        )
    local = now.timetz().replace(tzinfo=None) if now.tzinfo else now.time()
    day = now.date()
    checker = default_trading_day_checker() if trading_day is None else trading_day
    known = checker(day)
    if known is None:
        raise TradingWindowBlocked(
            f"交易日历确认不了 {day} 是不是交易日（日历缺失或没覆盖到这天），"
            f"{label}已拒绝。先执行 quant update-data 把日历补上再试。"
        )
    if known is False:
        raise TradingWindowBlocked(f"{day} 不是交易日，柜台不会受理，{label}已拒绝。")
    windows = SUBMIT_WINDOWS if action == "submit" else CANCEL_WINDOWS
    if not any(_in_window(local, window) for window in windows):
        spans = "、".join(f"{a:%H:%M}–{b:%H:%M}" for a, b in windows)
        raise TradingWindowBlocked(
            f"{local:%H:%M:%S} 不在{label}允许的时段内（{spans}），本地已拒绝发出。"
            "柜台在非交易时间会怎么处理这种委托，文档没写、也没实测过（U1 §5.2），"
            "所以宁可在本地拦下。"
        )
    return f"{day} {local:%H:%M:%S} 在{label}窗口内"


def utc_now() -> datetime:
    """带 tzinfo 的当前时间——闸门用它判断时区，不依赖调用方机器的本地化设置。"""
    return datetime.now(UTC).astimezone()
