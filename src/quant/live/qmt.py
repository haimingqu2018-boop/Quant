"""QMT / xtquant 真实通道适配（第 7 轮）。

**这台机器上没有 QMT 终端**——本模块只对着 `tests/fake_xtquant.py` 跑契约测试。
所有依赖真柜台行为的分支都打了 `# UNVERIFIED:` 注释；交付时给可执行清单让用户
在有终端的机器上自己走一遍（见 `review/R7_field_checklist.md`）。

规格里定的四条硬约束：

1. **不自动重连**：`heartbeat()` 只反映当前状态，不调 `connect`；重连由上层显式发起。
   断线时 `submit` / `cancel` / `query` 抛 `Disconnected`。
2. **同 session 两次 connect 间隔 >3 秒**（U1 §5.1，出处是官方 FAQ）：只在构造时连一次，心跳不重连；真要重连请新建
   `QmtChannel` 实例。新建时由 `check_connect_interval` 用一个按 session 记时间戳的小文件
   守住 3 秒下限（跨进程有效），不足就直接抛错并说明要等多久，而不是让 `connect` 回一个
   看不懂返回值。调用方自己传入 trader（测试、以及任何自行控制重连的上层）时不查这个文件——
   因为没有真实客户端，也就没有这条限制。
3. **回调只入队**：`XtQuantTraderCallback` 子类里的 `on_stock_order` / `on_stock_trade`
   只做队列 append，不调 `trader.query_*`。U1 §1.1 明确写了回调里同步查询会卡死。
4. **None 不等于空**：`query_stock_orders` 返回 `None` 是"失败或空，分不开"（U1 §2.1），
   适配器一律映射到 `OrderStatus(status="unknown")`，不猜。

幂等：`client_order_id` 与 QMT 的 `order_id` 通过 `remark = prefix + sha1(cid)[:23]` 建立
可重算映射；本地缓存 `cid → (order_id, ack, request)` 用于第二次同 cid 且同内容的 `submit`
直接返回第一次结果、`cancel` 找 `order_id`。重启后缓存丢失时 `query` 仍能靠 hash 找回订单，
并用柜台记录反推请求内容，之后重复提交会按内容比对（不一致抛 `IdempotencyConflict`）。

规格 §接口 里另外三条由代码保证的要求：

- **时段闸门**（`quant.live.window`）：报单只在北京时间的开盘集合竞价与连续竞价窗口内发出，
  撤单窗口略宽；日历确认不了今天是不是交易日就不报。柜台在非交易时间的行为未核实（U1 §5.2），
  所以本地拦住。测试用 `clock=` / `trading_day=` 注入，生产默认走真实时钟，没有关掉闸门的开关。
- **重启识别按 U1 §5.3**：先用 `strategy_name` 过滤出本系统的委托，再用 `order_remark` 定位；
  成交侧再查一次 `query_stock_trades`，与委托表自带的 `traded_volume/traded_price` 交叉核对。
- **幂等比对内容**：同一 cid 重复 submit 时，只有请求内容与缓存/柜台记录一致才复用旧回执。
"""

from __future__ import annotations

import hashlib
import os
import sys
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from quant import paths
from quant.live.channel import (
    CancelAck,
    Disconnected,
    OrderAck,
    OrderRequest,
    OrderStatus,
    SubmitRefused,
    TradeMessage,
)
from quant.live.window import TradingWindowBlocked, check_trading_window, utc_now

DEFAULT_CONFIRM_PHRASE = "我已知风险并自担合规"
DEFAULT_STRATEGY_NAME = "quant"
DEFAULT_REMARK_PREFIX = "Q"
# U1 §5.1（官方 FAQ）：同一 session 两次 connect 之间必须留出 3 秒以上，否则客户端不受理。
CONNECT_MIN_INTERVAL = 3.0
# U1 §8 第 8 项：strategy_name 的长度任何来源都没有记载，本地按保守上限处理（实测后再放宽）。
MAX_STRATEGY_NAME_BYTES = 16
# 柜台推送状态的缓存条数上限。记账以 poll 的同步查询为准，这个队列只是"柜台主动说过什么"
# 的留痕；盯盘进程可能连续跑很多天，无上限就是无上限的内存，所以满了丢最旧的并记一条疑点。
PUSH_QUEUE_MAX = 2000

# "这个对象根本没有这个属性"的哨兵，与"属性值为 None"区分开（U1 §2.2：字段会随版本增删）。
_MISSING = object()

# U1 §4 xtconstant 值。写死是为了在没有 xtquant 的机器上也能装 mock；
# UNVERIFIED: 真终端上的 xtconstant 值可能随版本变，实测时对齐 §8 清单第 1 项。
XT_STOCK_BUY = 23
XT_STOCK_SELL = 24
XT_FIX_PRICE = 11

# U1 §3.1 委托状态码（一手）
XT_UNREPORTED = 48
XT_WAIT_REPORTING = 49
XT_REPORTED = 50
XT_REPORTED_CANCEL = 51
XT_PARTSUCC_CANCEL = 52
XT_PART_CANCEL = 53
XT_CANCELED = 54
XT_PART_SUCC = 55
XT_SUCCEEDED = 56
XT_JUNK = 57
XT_UNKNOWN = 255

# xtquant → Channel OrderStatus 的映射表。语义与 order.py 的状态机对齐。
STATUS_MAP: dict[int, str] = {
    XT_UNREPORTED: "pending",  # 未报：还在我们手上
    XT_WAIT_REPORTING: "submitted",  # 待报：已交给柜台
    XT_REPORTED: "accepted",  # 已报：柜台受理，未成交
    XT_REPORTED_CANCEL: "accepted",  # 已报待撤：撤单在途，尚未终态
    XT_PARTSUCC_CANCEL: "partial",  # 部成待撤：已成交一部分
    XT_PART_CANCEL: "cancelled",  # 部撤：终态，保留已成交
    XT_CANCELED: "cancelled",  # 已撤：终态
    XT_PART_SUCC: "partial",  # 部成：还能续
    XT_SUCCEEDED: "filled",  # 已成：终态
    XT_JUNK: "rejected",  # 废单：终态
    255: "unknown",  # 未列值：不猜（XT_UNKNOWN 就是 255，写成字面量以免看起来像笔误）
}

# 委托状态码里的终态那几个（部撤/已撤/已成/废单）。第 9 轮 §6 用它认"推送比已经收过的旧"：
# 柜台推过终态之后再推一个非终态码，只会是排队的旧消息（U1 §1.4）。
TERMINAL_PUSH_CODES = frozenset({XT_PART_CANCEL, XT_CANCELED, XT_SUCCEEDED, XT_JUNK})


class QmtConfigError(ValueError):
    """[qmt] 段配置不合法。"""


class QmtConfirmMismatch(RuntimeError):
    """`QMT_CONFIRM` 环境变量与 confirm_phrase 不一致，实盘未确认。"""


class QmtImportError(RuntimeError):
    """xtquant 未安装或版本过老，无法 import。"""


class QmtConnectError(RuntimeError):
    """`connect()` 返回非 0。"""


class QmtSubscribeError(RuntimeError):
    """`subscribe()` 返回非 0。"""


class ReadOnlyMode(RuntimeError):
    """read_only 通道禁止 submit / cancel。"""


class UnknownClientOrder(ValueError):
    """本地既没有该 cid 的 order_id 缓存，QMT 当日订单表里也没有对应 remark。"""


class IdempotencyConflict(SubmitRefused):
    """同一 client_order_id 被要求以不同的品种/方向/数量/价格重复报单。

    幂等键只认 cid：如果同 cid 的内容变了而照旧返回第一次的回执，调用方会以为新价
    已经报出去了，而柜台里挂着的其实还是旧价那张单——这是会直接亏钱的错。
    """


class OrderStateUnknown(SubmitRefused):
    """重复提交时柜台状态查不清：既不能确认已受理，也不能确认没报出去。"""


def _attr(obj, name: str, default):
    """读字段，但把"这个对象根本没有这个属性"和"属性值为 None"分开。

    U1 §2.2 说不同版本 xtquant 的字段会增删；缺字段时不能默认成 0/""，那会把
    "不知道"伪装成"没有成交"。缺字段返回 default（调用方传哨兵或明确的默认值）。
    """
    sentinel = object()
    value = getattr(obj, name, sentinel)
    return default if value is sentinel else value


def _validate_prefix(prefix: str) -> str:
    """前缀必须能编码成 ASCII 且不超过 1 字节。

    在构造阶段就查：中文前缀会让 remark 带非 ASCII 字节，柜台按字节截断（U1 §5.1），
    幂等键就此被破坏；而它到 submit 才炸的话，前面挂着的单子已经报出去了。
    """
    try:
        raw = prefix.encode("ascii")
    except UnicodeEncodeError as exc:
        raise QmtConfigError(
            f"order_remark_prefix 必须是 ASCII（柜台按字节截断，中文前缀会毁掉幂等键）：{prefix!r}"
        ) from exc
    if len(raw) > 1:
        raise QmtConfigError(f"order_remark_prefix 最长 1 个 ASCII 字符：{prefix!r}")
    return raw.decode("ascii")


def _validate_strategy_name(strategy_name: str) -> None:
    """strategy_name 参与"这是不是本系统的单子"的过滤（U1 §5.3），必须稳定且 ASCII。"""
    try:
        raw = strategy_name.encode("ascii")
    except UnicodeEncodeError as exc:
        raise QmtConfigError(f"strategy_name 必须是 ASCII：{strategy_name!r}") from exc
    if len(raw) > MAX_STRATEGY_NAME_BYTES:
        raise QmtConfigError(
            f"strategy_name 最长 {MAX_STRATEGY_NAME_BYTES} 个 ASCII 字符"
            f"（U1 §8 第 8 项：官方没有记载上限，本地保守处理）：{strategy_name!r}"
        )


def make_remark(client_order_id: str, prefix: str = DEFAULT_REMARK_PREFIX) -> str:
    """cid → 24 字节 ASCII remark（幂等键）。

    U1 §5.1 明确 24 英文字符上限、超出静默截断；sha1 hex 前 23 位 + 1 字符前缀正好 24。
    为什么这里用 sha1 而 `order.ticket_fingerprint` 用 sha256：两者用途不同——
    后者是给清单做版本指纹、要抗碰撞，前者只是把长 cid 压进柜台 24 字节备注位、
    不参与任何安全判断。规格 §幂等 明确写了 sha1，就不在这里另起一套。
    UNVERIFIED: 中文前缀会占 3 字节，本函数强制用 ASCII；超长的实际行为（截断还是拒单）
    两份文档打架，见 §6 清单第 8 项。
    """
    head = _validate_prefix(prefix)
    digest = hashlib.sha1(client_order_id.encode("utf-8")).hexdigest()
    remark = head + digest[: 24 - len(head)]
    if len(remark.encode("ascii")) != 24:  # 保底：拼装结果必须正好占满 24 字节
        raise QmtConfigError(f"remark 长度必须是 24 字节 ASCII，实际 {remark!r}")
    return remark


@dataclass
class _CachedOrder:
    """本地缓存：cid → 首次 submit 的 order_id、回执与请求内容。

    `request` 为 None 表示这条记录是重启后从当日订单表补齐的、本地并没有报过单；
    这时不能把它的 `ack` 当成"我报的单被受理了"直接复用，必须先向柜台核对（见 submit）。
    """

    order_id: int
    ack: OrderAck
    request: OrderRequest | None = None


def _resolve_stock_account_class(trader) -> type:
    """找到与 trader 同一模块族的 StockAccount 类。

    真 xtquant：`xtquant.xttype.StockAccount`。
    测试：`tests.fake_xtquant.StockAccount`。
    """
    mod = sys.modules.get(type(trader).__module__)
    if mod is not None and hasattr(mod, "StockAccount"):
        return mod.StockAccount
    from xtquant.xttype import StockAccount  # type: ignore

    return StockAccount


def connect_stamp_path(session_id: int) -> Path:
    """记录某个 session 上一次发起 connect 的时刻，用来跨进程守住 3 秒间隔。"""
    return paths.runs_dir() / "live" / f"qmt_session_{session_id}.connect"


def check_connect_interval(
    session_id: int,
    *,
    clock: Callable[[], float] = time.time,
    stamp_path: Path | None = None,
    min_interval: float = CONNECT_MIN_INTERVAL,
) -> None:
    """距该 session 上次 connect 不足 min_interval 秒时抛 QmtConnectError，并登记本次时刻。

    官方只说同一 session 两次 connect 要隔 3 秒以上，没说违反时 `connect` 返回什么
    （UNVERIFIED，见 §6 实测清单第 12 项）。与其猜那个返回值，不如在本地就拦住。
    时间戳在调用 connect **之前**写入：进程若在 connect 里卡死，下一次仍会等够 3 秒。
    写入走「临时文件 + os.replace」，两个进程同时重连时不会互相写出半个数字；
    写不下去（只读盘、权限）就拒绝连接——没有时间戳保护的重连正是这条限制要防的。

    用墙钟而不是 `time.monotonic()`：这条限制要跨进程生效，而单调时钟各进程起点不同、
    拿来做跨进程比较没有意义。墙钟会被调时，所以把 `now < previous`（时钟回拨）
    单独当作可疑拦下来，不猜哪个时间是真的。
    """
    stamp = connect_stamp_path(session_id) if stamp_path is None else stamp_path
    now = float(clock())
    previous: float | None
    try:
        previous = float(stamp.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        # 文件不存在、写了半个数字、是二进制垃圾（UnicodeDecodeError 也是 ValueError 的子类）——
        # 一律当作"不知道上次是什么时候"：放行并把本次写进去。坏文件不该永久卡住重连，
        # 而临时文件名带 pid，两个进程同时写也不会互相踩出半个数字。
        previous = None
    if previous is not None and now < previous:
        raise QmtConnectError(
            f"系统时钟比 {stamp} 里记的时刻还早 {previous - now:.2f} 秒，多半是刚被调过"
            "（改时区、NTP 回拨、手动改日期）。猜不出哪个时间是真的，本次 connect 已拒绝；"
            f"等真实时间走过记录里的时刻再加 {min_interval:.0f} 秒，"
            f"或确认时钟无误后删掉它：{stamp}"
        )
    if previous is not None and now - previous < min_interval:
        raise QmtConnectError(
            f"session {session_id} 距上次 connect 只有 {now - previous:.2f} 秒，"
            f"官方要求同一会话两次 connect 间隔大于 {min_interval:.0f} 秒（U1 §5.1 FAQ）。"
            f"等 {min_interval - (now - previous):.2f} 秒再试，或换一个 session_id"
            f"（只读探测 quant qmt-probe 本来就每次换号，不会撞这里）。"
            f"确认这台机器上没有别的 quant 进程在用同一个号（比如上一次 connect 的进程已经死了、"
            f"时间戳是它留的），删掉 {stamp} 即可立即放行。"
        )
    stamp.parent.mkdir(parents=True, exist_ok=True)
    tmp = stamp.parent / f"{stamp.name}.{os.getpid()}.tmp"
    try:
        tmp.write_text(f"{now:.6f}", encoding="ascii")
        os.replace(tmp, stamp)
    except OSError as exc:
        raise QmtConnectError(
            f"无法记录 session {session_id} 的 connect 时刻（{exc}）——"
            "没有时间戳就没法保证 3 秒间隔，宁可不连。"
            f"检查这个路径是否可写：{stamp}"
        ) from exc
    finally:
        tmp.unlink(missing_ok=True)


class _MessageBridge:
    """喂给 XtQuantTraderCallback 的桥：只入队，不做同步查询。

    真正的 xtquant 会在单线程池里串行调用这些方法，因此这里必须：
      1. 只 append 到 deque；
      2. 不外抛异常（U1 §3.2 说回调里抛的异常不会打印，自己吞掉记日志）；
      3. 不调 trader.query_*（U1 §1.1 硬约束）。

    方法名按 U1 §3.2 的官网全集实现。`on_connected` 官网源码基类里有但没有绑定推送，
    收不到也不影响判断——连接状态由 `QmtChannel._sync_flag` 在每次进出通道前核对。
    """

    def __init__(self, channel: QmtChannel) -> None:
        self._channel = channel

    def on_stock_order(self, order) -> None:
        try:
            self._channel._enqueue_status(order)
        except Exception as exc:  # noqa: BLE001 - 见类 docstring
            self._channel._swallow("on_stock_order", exc)

    def on_stock_trade(self, trade) -> None:
        try:
            self._channel._enqueue_trade(trade)
        except Exception as exc:  # noqa: BLE001
            self._channel._swallow("on_stock_trade", exc)

    def on_order_error(self, err) -> None:
        try:
            self._channel._enqueue_error(err, source="on_order_error")
        except Exception as exc:  # noqa: BLE001
            self._channel._swallow("on_order_error", exc)

    def on_cancel_error(self, err) -> None:
        try:
            self._channel._enqueue_error(err, source="on_cancel_error")
        except Exception as exc:  # noqa: BLE001
            self._channel._swallow("on_cancel_error", exc)

    def on_order_stock_async_response(self, response) -> None:
        """异步报单回执（本轮用的是同步 order_stock，正常不会收到）。

        留着是因为 §6 清单第 12 项若实测出"同步调用会永久阻塞"，就要换成
        order_stock_async + 这条回执配对（response.seq ↔ 返回值、response.order_id）。
        换的时候本方法把 remark → cid → order_id 一次性登记好，队列语义不变。
        """
        try:
            self._channel._enqueue_async_response(response)
        except Exception as exc:  # noqa: BLE001
            self._channel._swallow("on_order_stock_async_response", exc)

    def on_stock_position(self, position) -> None:
        """持仓变化推送。

        权威持仓仍以本地 ledger + 收盘对账为准（查询只有当日，U1 §1.1），
        这里只入队供观测与告警使用，不直接改账本。
        """
        try:
            self._channel._enqueue_info("position", position)
        except Exception as exc:  # noqa: BLE001
            self._channel._swallow("on_stock_position", exc)

    def on_account_status(self, status) -> None:
        try:
            self._channel._enqueue_info("account_status", status)
        except Exception as exc:  # noqa: BLE001
            self._channel._swallow("on_account_status", exc)

    def on_disconnected(self) -> None:
        """客户端推送断线。只置旗标，不重连——重连由上层显式发起（硬约束 1）。

        UNVERIFIED: 官方只说"失去连接时推送信息"，没写断线期间未完成的委托会不会补发
        后续回报（§6 清单第 13 项）。所以收不到这条推送也不能当作没断线：
        `_sync_flag` 在每次进出通道前还会核对 trader 自己的旗标。
        """
        self._channel._note_disconnect_push()

    def on_connected(self) -> None:
        self._channel._enqueue_info("connected", None)


class QmtChannel:
    """满足 Channel Protocol 的 xtquant 实现。

    参数含义见 `docs/升级计划_第7轮规格.md` §接口。`clock` 与 `trading_day` 是时段闸门的注入点，
    只给测试用：生产装配（`Executor` mode=live、`quant qmt-probe`）都不传，走真实时钟和本地日历。
    """

    def __init__(
        self,
        account: str,
        path: str,
        session_id: int,
        confirm_phrase: str = DEFAULT_CONFIRM_PHRASE,
        read_only: bool = False,
        trader=None,
        callback=None,
        account_type: str = "STOCK",
        strategy_name: str = DEFAULT_STRATEGY_NAME,
        order_remark_prefix: str = DEFAULT_REMARK_PREFIX,
        require_path_exists: bool = True,
        clock: Callable[[], datetime] = utc_now,
        trading_day: Callable[[date], bool | None] | None = None,
    ) -> None:
        if not account:
            raise QmtConfigError("[qmt].account 不能为空")
        if not path:
            raise QmtConfigError("[qmt].path 不能为空")
        if not isinstance(session_id, int) or session_id == 0:
            raise QmtConfigError(f"[qmt].session_id 必须是非 0 整数：{session_id!r}")
        # 身份字段在连终端之前先校验：remark 是幂等键、strategy_name 是"这单是不是我下的"
        # 的过滤键（U1 §5.3）。拼错了却等到 submit 才炸，前面的单子已经带着错的键进柜台了。
        _validate_strategy_name(strategy_name)
        self.order_remark_prefix = _validate_prefix(order_remark_prefix)
        if require_path_exists and not Path(path).exists():
            raise QmtConfigError(f"[qmt].path 指向不存在的目录：{path}")
        env_confirm = os.environ.get("QMT_CONFIRM", "")
        if env_confirm != confirm_phrase:
            raise QmtConfirmMismatch(
                f"mode=live 需要环境变量 QMT_CONFIRM 与 [auto_trade].confirm_phrase 一致："
                f"当前 QMT_CONFIRM={env_confirm!r}，confirm_phrase={confirm_phrase!r}"
            )

        self.account_id = account
        self.account_type = account_type
        self.path = path
        self.session_id = session_id
        self.read_only = read_only
        self.strategy_name = strategy_name
        self._clock = clock
        self._trading_day = trading_day

        if trader is None:
            trader = self._import_real_trader(path, session_id)

        self.trader = trader
        self.account = _resolve_stock_account_class(trader)(account, account_type)
        self._bridge = callback if callback is not None else _MessageBridge(self)
        self._cache: dict[str, _CachedOrder] = {}
        self._order_id_to_cid: dict[int, str] = {}
        self._status_queue: deque = deque(maxlen=PUSH_QUEUE_MAX)
        self._trade_queue: deque = deque(maxlen=PUSH_QUEUE_MAX)
        self._info_queue: deque = deque(maxlen=PUSH_QUEUE_MAX)
        # 队列满过一次就记一条疑点，drain 之后重新允许记——盯盘进程跑久了，
        # 无界队列等于无界内存，而"积压"这件事本身必须让人看见，不能悄悄丢。
        self._overflow_noted: dict[str, bool] = {}
        # 每条委托已经收过的推送（键 → (状态码, 见过的最大成交量)），只用来认旧消息（§6 推送乱序）
        self._push_state: dict[str, tuple[int, int]] = {}
        self._anomalies: deque = deque()
        self._message_listeners: list = []
        self.connected = False

        # 连接七步（U1 §1.1）：register_callback → start → connect → subscribe
        try:
            self.trader.register_callback(self._bridge)
        except Exception as exc:  # noqa: BLE001 - 有些实现没有 register_callback
            raise QmtConnectError(f"register_callback 失败：{exc}") from exc
        self.trader.start()
        rc = self.trader.connect()
        if rc != 0:
            # U1 §1.1 原话是"连接成功返回 0，失败返回非 0"；只有 subscribe 那行写了 0/-1。
            hint = (
                "按 U1 §5.1 优先检查客户端是否勾选极简模式、path 是否指向 userdata_mini"
                if rc == -1
                else "非 -1 的返回值官方没有逐个解释，请把原始值记进 §6 清单第 12 项"
            )
            raise QmtConnectError(f"connect 返回 {rc}（官方口径：0 是成功，非 0 是失败）。{hint}")
        sc = self.trader.subscribe(self.account)
        if sc != 0:
            raise QmtSubscribeError(
                f"subscribe 返回 {sc}（订阅资金账号、委托、成交、持仓失败；"
                "官方口径只有 0 与 -1，出现别的值请记进 §6 清单第 12 项）"
            )
        self.connected = True

    @staticmethod
    def _import_real_trader(path: str, session_id: int):
        try:
            from xtquant.xttrader import XtQuantTrader  # type: ignore
        except ImportError as exc:
            raise QmtImportError(
                f"未安装 xtquant 或 Python 版本不在 3.11/3.12：{exc}。"
                "mode=live 只在装有 MiniQMT 客户端并 pip install xtquant 的机器上可用。"
            ) from exc
        check_connect_interval(session_id)
        return XtQuantTrader(path, session_id)

    # ---------------------------------------------------------------- Channel 协议

    def submit(self, request: OrderRequest) -> OrderAck:
        """幂等：同 cid 且同内容的第二次 submit 直接返回第一次的 ack，不再调 order_stock。

        顺序是有意的：先做只读检查（read_only、缓存命中），再查闸门，最后才写柜台。
        同内容重复提交不会往柜台多发一张单，所以哪怕已经收盘也允许拿回旧回执；
        内容变了、或这条缓存是重启后补的，就必须先向柜台核对，见 `_reconcile_duplicate`。
        """
        if self.read_only:
            raise ReadOnlyMode("read_only 通道不允许 submit")
        entry = self._cache.get(request.client_order_id)
        if entry is not None and entry.request is not None and entry.request == request:
            return entry.ack
        if entry is not None:
            self._reconcile_duplicate(entry, request)
            return self._cache[request.client_order_id].ack
        self._window_ok("submit")
        self._sync_flag()
        if not self.connected:
            raise Disconnected("QMT 通道未连接；请先 quant qmt-probe 排查")

        order_type = XT_STOCK_BUY if request.side == "buy" else XT_STOCK_SELL
        remark = make_remark(request.client_order_id, self.order_remark_prefix)
        # UNVERIFIED: 真柜台在非交易时段/集合竞价会怎么处理委托，U1 §5.2 明确"必须实测"。
        # 上面的时段闸门已经把那种情形挡在本地，实测只是确认闸门划的窗口对不对，
        # 不是拿它当放行条件（§6 清单第 2、3 项）。
        # UNVERIFIED: 这里按规格用**同步** order_stock。U1 §8 第 12 项建议改用
        # order_stock_async + 本地超时，因为文档没有说客户端无响应时同步调用会不会永久阻塞
        # （§6 清单第 12 项就是测这个）。测出来确会永久阻塞，就换 async。
        try:
            order_id = self.trader.order_stock(
                self.account,
                request.symbol,
                order_type,
                int(request.quantity),
                XT_FIX_PRICE,
                float(request.price),
                self.strategy_name,
                remark,
            )
        except Exception as exc:  # noqa: BLE001 - 网络异常一律视为断线
            self.connected = False
            raise Disconnected(f"order_stock 抛出异常：{exc}") from exc

        if order_id is None or int(order_id) <= 0:
            oid = 0
            ack = OrderAck(
                client_order_id=request.client_order_id,
                status="rejected",
                external_id=None,
                reason=f"order_stock 返回 {order_id!r}（U1 §1.2：>0 才是成功，-1 是失败）",
            )
        else:
            oid = int(order_id)
            ack = OrderAck(
                client_order_id=request.client_order_id,
                status="accepted",
                external_id=str(oid),
                reason="",
            )
        self._cache[request.client_order_id] = _CachedOrder(order_id=oid, ack=ack, request=request)
        if oid > 0:
            self._order_id_to_cid[oid] = request.client_order_id
        return ack

    def cancel(self, client_order_id: str) -> CancelAck:
        if self.read_only:
            raise ReadOnlyMode("read_only 通道不允许 cancel")
        self._sync_flag()
        if not self.connected:
            raise Disconnected("QMT 通道未连接")
        # 先把委托号解析出来：委托不存在是"这笔单子本身有问题"，与时段无关，
        # 放在闸门之前抛，免得收盘时看到的理由是"不在撤单窗口"而漏掉真正的问题。
        order_id = self._resolve_order_id(client_order_id)
        try:
            self._window_ok("cancel")
        except TradingWindowBlocked as exc:
            # 撤单这里不抛异常：收盘对账正是靠它收尾，抛出去会把整条命令打崩，
            # 反而让人以为对账跑过了。返回"指令未发出"的拒撤，这笔留成未决、明天再处理。
            return CancelAck(
                client_order_id=client_order_id, status="rejected", reason=str(exc), window_blocked=True
            )  # fmt: skip
        try:
            rc = self.trader.cancel_order_stock(self.account, order_id)
        except Exception as exc:  # noqa: BLE001
            self.connected = False
            raise Disconnected(f"cancel_order_stock 抛出异常：{exc}") from exc
        if rc != 0:
            # U1 §1.3：0 只代表"成功发出撤单指令"，非 0 是"发出失败"，撤成没撤成看后续状态
            return CancelAck(
                client_order_id=client_order_id,
                status="rejected",
                reason=f"cancel_order_stock 返回 {rc}（未成功发出撤单指令）",
            )
        return CancelAck(
            client_order_id=client_order_id,
            status="pending",
            reason="撤单指令已发出，实际是否撤成看 order_status 是否变 54/53",
        )

    def query(self, client_order_id: str) -> OrderStatus:
        self._sync_flag()
        if not self.connected:
            raise Disconnected("QMT 通道未连接")
        remark = make_remark(client_order_id, self.order_remark_prefix)
        orders = self.trader.query_stock_orders(self.account)
        if orders is None:
            # U1 §2.1：None 既可能是"当日没委托"也可能是"查询失败"，无法区分
            return OrderStatus(
                client_order_id=client_order_id,
                status="unknown",
                reason="query_stock_orders 返回 None：查询失败或当日无委托，无法区分",
            )
        hit, note = self._find_by_remark(orders, remark)
        if hit is None:
            return OrderStatus(
                client_order_id=client_order_id,
                status="unknown",
                reason=note or f"QMT 当日订单表未匹配到 remark={remark}",
            )
        # UNVERIFIED: 下面这几个字段名（order_status / order_id / traded_volume /
        # traded_price / status_msg）按 U1 §2.2 的 XtOrder 一手表取，官网没有承诺跨版本
        # 不增删（§6 清单第 14 项实测就是核对这个）。字段缺失时 `_attr` 给默认值，
        # 于是 order_status 退成 255 → "unknown"：宁可报"不知道"，也不会当成成功。
        code = int(_attr(hit, "order_status", XT_UNKNOWN) or XT_UNKNOWN)
        status = STATUS_MAP.get(code, "unknown")
        order_id = int(_attr(hit, "order_id", 0) or 0)
        filled = int(_attr(hit, "traded_volume", 0) or 0)
        avg = float(_attr(hit, "traded_price", 0.0) or 0.0)
        reason = str(_attr(hit, "status_msg", "") or "")
        if note:
            reason = f"{reason}；{note}" if reason else note
        # 成交侧交叉核对：规格 §接口 要求 query 同时看当日成交，
        # U1 §2.2 说 XtOrder.traded_price 是"成交均价"，与逐笔成交的加权均价口径是否一致
        # 只能实测（§6 清单第 6 项）。
        filled, avg, extra = self._cross_check_trades(order_id, remark, filled, avg)
        if extra:
            reason = f"{reason}；{extra}" if reason else extra
        if order_id > 0:
            self._order_id_to_cid.setdefault(order_id, client_order_id)
        entry = self._cache.get(client_order_id)
        if entry is None and order_id > 0:
            # 重启后从当日订单表补齐。本地并没有报过这张单，所以：
            # ack 用查到的真实状态（不是凭空 "accepted"），request 用柜台记录反推。
            self._cache[client_order_id] = _CachedOrder(
                order_id=order_id,
                ack=self._ack_from_counter(client_order_id, status, order_id, reason),
                request=self._request_from_order(hit, client_order_id),
            )
        return OrderStatus(
            client_order_id=client_order_id,
            status=status,
            filled_quantity=filled,
            avg_fill_price=avg,
            external_id=str(order_id) if order_id else None,
            reason=reason,
        )

    def on_message(self, callback) -> None:
        self._message_listeners.append(callback)

    def heartbeat(self) -> bool:
        """只反映当前状态，**不**调 connect。断线后要重连请新建 QmtChannel。

        规格 §接口 那张表写的是"heartbeat = trader.connect() 的返回值"，这与同一份规格
        的硬约束「不自动重连」以及官方 FAQ 的 3 秒间隔直接冲突：盯单每 5 秒心跳一次，
        等于每 5 秒撞一次 connect 间隔限制。这里按硬约束办，读 trader 对象自己的旗标
        （U1 §1.4：源码里 connect 成功时才置位）。
        UNVERIFIED: `connected` 是 xttrader.py 的内部属性，官网没有承诺它存在，
        版本换了可能改名（§6 清单第 13 项）。属性缺失时按"已断线"处理——
        宁可报单被拒，也不能把断线误读成"查无此单"。
        """
        self._sync_flag()
        return self.connected

    def _sync_flag(self) -> None:
        """把本地旗标与 trader 对象的连接状态对齐；只做与运算，绝不 connect。

        `on_disconnected` 推送不一定收得到（U1 §1.1 明确"不会自动重连"，也没保证断线推送，
        UNVERIFIED，见 §6 清单第 13 项），所以每次进出通道操作前先看一眼 trader 自己的状态，
        免得 `self.connected` 停留在 True 而把断线读成"查无此单"。
        """
        flag = _attr(self.trader, "connected", None)
        self.connected = bool(self.connected and flag)

    def _window_ok(self, action: str) -> None:
        """时段闸门：不通过就抛 TradingWindowBlocked，理由由 window 模块用中文写清楚。"""
        check_trading_window(self._clock(), action=action, trading_day=self._trading_day)

    # ---------------------------------------------------------------- 定位与核对

    def _find_by_remark(self, orders, remark: str) -> tuple[object | None, str]:
        """当日委托里找出这张单，并说明凭什么认出它。

        按 U1 §5.3：先用 `strategy_name` 过滤出本系统的委托，再用 `order_remark` 精确匹配。
        remark 是 sha1 前 23 位，碰撞概率极低但不是零；同机多策略共用一套 remark 规则时，
        只比 remark 会把别人的单子当自己的接管——补齐 order_id 之后 `cancel` 就会去撤它。
        """
        matches = [o for o in orders if _attr(o, "order_remark", None) == remark]
        if not matches:
            return None, ""
        scoped = []
        for order in matches:
            name = _attr(order, "strategy_name", _MISSING)
            if name is _MISSING or name == self.strategy_name:
                scoped.append(order)
        if not scoped:
            seen = "、".join(
                sorted({str(_attr(o, "strategy_name", "")) for o in matches}) or ["（空）"]
            )
            return None, (
                f"remark={remark} 命中 {len(matches)} 笔，但 strategy_name 是 {seen}，"
                f"不是本系统的 {self.strategy_name!r}——不当作自己的单子（U1 §5.3）"
            )
        if len(scoped) > 1:
            self._anomaly(
                f"remark={remark} 按 strategy_name 过滤后仍命中 {len(scoped)} 笔，取第一笔"
            )
        if all(_attr(o, "strategy_name", _MISSING) is _MISSING for o in matches):
            self._anomaly(
                "这一版 XtOrder 没有 strategy_name 字段，未能按策略过滤（§6 清单第 7 项）"
            )
        return scoped[0], ""

    def _cross_check_trades(
        self, order_id: int, remark: str, filled: int, avg: float
    ) -> tuple[int, float, str]:
        """用当日成交表核对委托表自带的成交量/均价（规格 §接口 要求）。

        两边对不上时不猜更大的那个：仍以委托表为准，把差额记成 anomaly 供日报/告警使用。
        只有一个例外——委托表自带成交量为 0 而成交表有逐笔记录，那是 XtOrder 的汇总字段
        滞后（UNVERIFIED，§6 清单第 6 项），这时用成交表的汇总，并在 reason 里写明来源。
        """
        query_trades = getattr(self.trader, "query_stock_trades", None)
        if query_trades is None:
            self._anomaly("这一版 trader 没有 query_stock_trades，成交侧无法交叉核对")
            return filled, avg, "成交表不可用，成交量与均价只有委托表一个来源"
        trades = query_trades(self.account)
        if trades is None:
            self._anomaly(f"query_stock_trades 返回 None（{remark}）：空与失败分不开")
            return filled, avg, "query_stock_trades 返回 None，成交侧未能核对"
        mine = [
            t
            for t in trades
            if (order_id and int(_attr(t, "order_id", 0) or 0) == order_id)
            or _attr(t, "order_remark", None) == remark
        ]
        if not mine:
            return filled, avg, ""
        volume = sum(int(_attr(t, "traded_volume", 0) or 0) for t in mine)
        prices = [float(_attr(t, "traded_price", 0.0) or 0.0) for t in mine]
        volumes = [int(_attr(t, "traded_volume", 0) or 0) for t in mine]
        amounts = [_attr(t, "traded_amount", None) for t in mine]
        if not volume:
            avg_from_trades = 0.0
        elif all(a is not None for a in amounts):
            avg_from_trades = float(sum(amounts)) / volume  # type: ignore[arg-type]
        else:
            # 没有金额字段时按逐笔数量加权均价，而不是简单平均（U1 §2.2 没写 traded_price
            # 是这一笔的均价还是累计均价，UNVERIFIED，§6 清单第 6 项一并测）
            avg_from_trades = sum(p * v for p, v in zip(prices, volumes, strict=True)) / volume
        if volume == filled:
            return filled, avg, ""
        if filled == 0 and volume > 0:
            self._anomaly(f"{remark}：委托表 traded_volume=0 而成交表有 {volume} 份，按成交表计")
            return volume, avg_from_trades, f"成交量按当日成交表 {volume} 份计（委托表滞后）"
        self._anomaly(
            f"{remark}：委托表成交 {filled} 份、成交表合计 {volume} 份，对不上，按委托表计"
        )
        return (
            filled,
            avg,
            f"委托表成交 {filled} 份与成交表 {volume} 份不一致（§6 清单第 6 项），按委托表计",
        )

    def _request_from_order(self, order, client_order_id: str) -> OrderRequest | None:
        """用柜台记录反推本地请求；字段不全或方向不认识就返回 None（当不知道）。

        委托号一律用调用方传进来的本地 cid，不从 remark 反造一个——remark 是散列，
        拿它当 cid 会把一条不存在的编号写进缓存。
        """
        code = int(_attr(order, "order_type", 0) or 0)
        side = {XT_STOCK_BUY: "buy", XT_STOCK_SELL: "sell"}.get(code)
        symbol = _attr(order, "stock_code", None)
        volume = int(_attr(order, "order_volume", 0) or 0)
        price = float(_attr(order, "price", 0.0) or 0.0)
        if side is None or not symbol or volume <= 0:
            return None
        return OrderRequest(
            client_order_id=client_order_id,
            symbol=str(symbol),
            side=side,  # type: ignore[arg-type]
            quantity=volume,
            price=price,
        )

    def _ack_from_counter(
        self, client_order_id: str, status: str, order_id: int, reason: str
    ) -> OrderAck:
        """把柜台查到的状态翻译成"如果现在重报这笔，柜台会怎么回应"。

        关键点是不再凭空造 accepted：废单/已撤的单子如果直接给一个 ok 的回执，
        记账会把一张已经不存在的委托当成受理中的委托继续挂着。
        """
        prefix = "柜台补齐的回执（不是本地报单的成功确认）："
        if status == "rejected":
            return OrderAck(
                client_order_id=client_order_id,
                status="rejected",
                external_id=str(order_id),
                reason=f"{prefix}委托表状态=废单：{reason}",
            )
        if status == "cancelled":
            return OrderAck(
                client_order_id=client_order_id,
                status="rejected",
                external_id=str(order_id),
                reason=f"{prefix}委托表状态=已撤/部撤，柜台已不再挂单：{reason}",
            )
        return OrderAck(
            client_order_id=client_order_id,
            status="accepted",
            external_id=str(order_id),
            reason=f"{prefix}order_id 由当日委托表补齐，状态={status}",
        )

    def _reconcile_duplicate(self, entry: _CachedOrder, request: OrderRequest) -> None:
        """同 cid 但内容不同（或本地不知道内容）——先向柜台确认现状，再决定复用还是报错。

        绝不在没核对的情况下把旧 ack 返回：那会把"新价没报出去"说成"已受理"。
        """
        cid = request.client_order_id
        current = self.query(cid)
        if current.status == "unknown":
            gap = "重启后补齐，本地没记原请求" if entry.request is None else "内容与本次要求不同"
            raise OrderStateUnknown(
                f"{cid}：本地缓存对不上（{gap}），而柜台也查不清（{current.reason}）。"
                "既不能复用旧回执，也不能确认没报出去——请人工用 quant order-status 核对再处理。"
            )
        cached = entry.request
        if cached is not None and cached != request:
            raise IdempotencyConflict(
                f"{cid} 已经报出去过，内容是 {cached.symbol} {cached.side} "
                f"{cached.quantity} 股 @ {cached.price}；这次要求 "
                f"{request.symbol} {request.side} {request.quantity} 股 @ {request.price}。"
                "幂等键只认委托号，内容变了不会重报，请换新委托号。"
            )
        rebuilt = self._request_from_counter_for(cid)
        if rebuilt is not None and rebuilt != request:
            raise IdempotencyConflict(
                f"{cid} 在柜台挂着的单子与本次要求不一致：柜台 {rebuilt.symbol} "
                f"{rebuilt.side} {rebuilt.quantity} 股 @ {rebuilt.price}，"
                f"本地要求 {request.symbol} {request.side} {request.quantity} 股 @ {request.price}。"
                "没有重复报单，旧单仍在柜台，请按现状处理。"
            )
        entry.ack = self._ack_from_counter(cid, current.status, entry.order_id, current.reason)
        if rebuilt is not None:
            entry.request = rebuilt
        elif entry.request is None:
            entry.request = request
        self._cache[cid] = entry

    def _request_from_counter_for(self, client_order_id: str) -> OrderRequest | None:
        """把当日委托表里这一笔的柜台记录变成 OrderRequest（本地没记内容时才知道报的是什么）。"""
        remark = make_remark(client_order_id, self.order_remark_prefix)
        orders = self.trader.query_stock_orders(self.account)
        if orders is None:
            return None
        hit, _ = self._find_by_remark(orders, remark)
        return None if hit is None else self._request_from_order(hit, client_order_id)

    def _note_disconnect_push(self) -> None:
        self.connected = False
        self._enqueue_info("disconnected", None)

    def _enqueue_info(self, kind: str, payload) -> None:
        """连接、断线、持仓、账号状态这类推送先攒着，由上层按需 drain；不自动重连。"""
        self._push_bounded(self._info_queue, "连接与持仓推送", (kind, payload))

    def drain_info(self) -> list[tuple[str, object]]:
        out = []
        while self._info_queue:
            out.append(self._info_queue.popleft())
        self._overflow_noted.pop("连接与持仓推送", None)
        return out

    def drain_anomalies(self) -> list[str]:
        """上层取走交叉核对发现的疑点（成交表与委托表对不上、字段缺失等）。

        这些都不足以让记账停下来，但也不能烂在肚子里：日报和告警要用（第 8 轮接线）。
        """
        out: list[str] = []
        while self._anomalies:
            out.append(self._anomalies.popleft())
        return out

    def _anomaly(self, note: str) -> None:
        self._anomalies.append(note)

    # ---------------------------------------------------------------- 推送队列

    def drain_messages(self) -> list[TradeMessage]:
        """上层主动取推送；每次 poll 之后清空。"""
        out: list[TradeMessage] = []
        while self._trade_queue:
            msg = self._trade_queue.popleft()
            out.append(msg)
            for cb in self._message_listeners:
                cb(msg)
        self._overflow_noted.pop("成交推送", None)
        return out

    def drain_status(self) -> list[dict]:
        """柜台推送过的委托状态原始记录（含废单/撤单失败主推）。

        记账**不**依赖它：U1 §1.4 说所有推送排在同一个单线程池里，顺序并不保证比同步查询新，
        所以 poll/reconcile 以查询为准。这里的用途是给日报和排查留一条"柜台主动说过什么"的
        痕迹（第 8 轮可观测接线时消费），以及让异常回调的现场不被丢掉。
        """
        out: list[dict] = []
        while self._status_queue:
            out.append(self._status_queue.popleft())
        self._overflow_noted.pop("柜台状态推送", None)
        return out

    def _push_bounded(self, queue: deque, label: str, item) -> None:
        """满则丢最旧的，并且丢第一次一定要留话。

        三条推送队列都是观测用途：记账以 poll 的同步查询为准，所以丢掉旧的比无上限地攒着
        （盯盘进程连跑几十天就是无上限内存）更可接受。但"积压到丢东西"必须让人看见——
        悄悄丢等于把柜台送上门的坏消息又弄丢一次。
        """
        maxlen = queue.maxlen or 0
        if maxlen and len(queue) >= maxlen and not self._overflow_noted.get(label):
            self._overflow_noted[label] = True
            self._anomaly(
                f"{label}积压到 {maxlen} 条，最旧的已被丢弃——上层一直没取（drain_*），"
                "日报与对账请以同步查询结果为准"
            )
        queue.append(item)

    def _push_status(self, row: dict) -> None:
        self._push_bounded(self._status_queue, "柜台状态推送", row)

    def _enqueue_status(self, order) -> None:
        remark = str(_attr(order, "order_remark", "") or "")
        order_id = int(_attr(order, "order_id", 0) or 0)
        cid = self._resolve_cid(remark, order_id)
        if order_id > 0 and cid and order_id not in self._order_id_to_cid:
            self._order_id_to_cid[order_id] = cid
        entry = self._cache.get(cid) if cid else None
        if entry is not None and entry.order_id <= 0 and order_id > 0:
            entry.order_id = order_id
            self._order_id_to_cid[order_id] = cid
        code = int(_attr(order, "order_status", XT_UNKNOWN) or 0)
        volume = int(_attr(order, "traded_volume", 0) or 0)
        self._note_stale_push(cid or f"order:{order_id}", code, volume)
        self._push_status(
            {
                "remark": remark,
                "client_order_id": cid or "",
                "status": STATUS_MAP.get(code, "unknown"),
                "traded_volume": volume,
                "traded_price": float(_attr(order, "traded_price", 0.0) or 0.0),
                "order_id": order_id,
                "status_msg": str(_attr(order, "status_msg", "") or ""),
            }
        )

    def _note_stale_push(self, key: str, code: int, volume: int) -> None:
        """认出"这条推送比已经收过的那条旧"（第 9 轮 §6：推送乱序 / 推送先于查询）。

        U1 §1.4：所有推送排在同一个单线程池里，顺序并不保证比同步查询新；柜台重发、断线补发
        也会送来过去的时刻。这里只记疑点，**不改任何状态**——记账与盯单以 `query` 的同步查询
        为准（`executor._map_status` 里 unknown 与倒退都进不来），疑点经 `drain_anomalies`
        浮到执行结果与日报，让人知道柜台刚才说了一句旧话。

        认两种形状：① 已经收过终态码，又收来非终态码；② 成交量比见过的最大值还小。
        两种都只在"同一笔委托"内部比较，跨笔不比较（撤单在途的正常序列 52→55 不在这里判）。
        """
        seen = self._push_state.get(key)
        if seen is not None:
            last_code, max_volume = seen
            if last_code in TERMINAL_PUSH_CODES and code not in TERMINAL_PUSH_CODES:
                self._anomaly(
                    f"{key}：推送顺序异常——先收到 {last_code}（终态），又收到 {code}；"
                    "后一条是旧消息，状态以同步查询为准"
                )
            elif volume < max_volume:
                self._anomaly(
                    f"{key}：推送顺序异常——成交量从 {max_volume} 倒退到 {volume}；"
                    "后一条是旧消息，成交以同步查询为准"
                )
            self._push_state[key] = (code, max(max_volume, volume))
        else:
            if len(self._push_state) > PUSH_QUEUE_MAX:
                # 盯盘进程连着跑很多天时这条缓存也不能无上限：按插入顺序丢最旧的
                self._push_state.pop(next(iter(self._push_state)), None)
            self._push_state[key] = (code, volume)

    def _enqueue_trade(self, trade) -> None:
        # UNVERIFIED: XtTrade 的字段名按 U1 §2.2 一手表取；traded_time 的格式（epoch 秒
        # 还是 HHMMSS）文档没写（§6 清单第 4 项），这里原样存字符串，不做任何时间解析。
        # 成交编号 traded_id 只用于观测，等 R9 回放对账实现后再决定是否参与去重。
        remark = str(_attr(trade, "order_remark", "") or "")
        order_id = int(_attr(trade, "order_id", 0) or 0)
        cid = self._resolve_cid(remark, order_id)
        msg = TradeMessage(
            client_order_id=cid or f"unknown@{remark}",
            symbol=str(_attr(trade, "stock_code", "") or ""),
            side="sell"
            if int(_attr(trade, "order_type", XT_STOCK_BUY) or 0) == XT_STOCK_SELL
            else "buy",
            quantity=int(_attr(trade, "traded_volume", 0) or 0),
            price=float(_attr(trade, "traded_price", 0.0) or 0.0),
            timestamp=str(_attr(trade, "traded_time", "") or ""),
        )
        self._push_bounded(self._trade_queue, "成交推送", msg)

    def _enqueue_error(self, err, *, source: str = "on_order_error") -> None:
        """柜台报错（废单/撤单失败）的推送。

        remark 在某些柜台/某些错误上是空的（U1 §2.2 只保证字段存在，不保证填值，
        UNVERIFIED，§6 清单第 11 项），所以先按 order_id 反查——只按 remark 反查的话，
        remark 为空的拒单回报会永远关联不回本地委托号，那笔单就被静默丢掉了。
        """
        remark = str(_attr(err, "order_remark", "") or "")
        order_id = int(_attr(err, "order_id", 0) or 0)
        err_msg = str(_attr(err, "error_msg", "") or "柜台报错")
        cid = self._resolve_cid(remark, order_id) or ""
        if not cid:
            self._anomaly(
                f"{source} 收到柜台报错（order_id={order_id}、remark={remark!r}），"
                "关联不到本地委托号；收盘对账会重新查一遍"
            )
        # 柜台明确说"这单废了/撤没掉"是一件必须浮到日报的事：poll 的同步查询迟早也会查到，
        # 但如果只把它塞进没人读的队列，就等于把柜台主动送上门的坏消息静默丢掉（U1 §3.2 的坑）。
        self._anomaly(
            f"{source}：{cid or '关联不上本地委托号'} 柜台报错 order_id={order_id}：{err_msg}"
        )
        self._push_status(
            {
                "remark": remark,
                "client_order_id": cid,
                "status": "rejected",
                "traded_volume": 0,
                "traded_price": 0.0,
                "order_id": order_id,
                "status_msg": err_msg,
                "source": source,
            }
        )

    def _enqueue_async_response(self, response) -> None:
        """异步报单回执：把 order_id 与 remark 对上（换 async 时这就是登记入口）。"""
        remark = str(_attr(response, "order_remark", "") or "")
        order_id = int(_attr(response, "order_id", 0) or 0)
        cid = self._resolve_cid(remark, order_id)
        if order_id > 0 and cid:
            self._order_id_to_cid.setdefault(order_id, cid)
            entry = self._cache.get(cid)
            if entry is not None and entry.order_id <= 0:
                entry.order_id = order_id
        self._push_bounded(
            self._info_queue,
            "连接与持仓推送",
            (
                "async_response",
                {
                    "remark": remark,
                    "client_order_id": cid or "",
                    "order_id": order_id,
                    "seq": _attr(response, "seq", None),
                    "error_msg": str(_attr(response, "error_msg", "") or ""),
                },
            ),
        )

    def _resolve_cid(self, remark: str, order_id: int = 0) -> str | None:
        """remark / order_id → 本地委托号。先看本地登记，再按 hash 反算 remark。"""
        if order_id and order_id in self._order_id_to_cid:
            return self._order_id_to_cid[order_id]
        cid = self._lookup_cid_by_remark(remark)
        if cid is not None:
            if order_id:
                self._order_id_to_cid.setdefault(order_id, cid)
            return cid
        return None

    def _lookup_cid_by_remark(self, remark: str) -> str | None:
        if not remark:
            return None
        for cid in self._cache:
            if make_remark(cid, self.order_remark_prefix) == remark:
                return cid
        return None

    def _swallow(self, name: str, exc: Exception) -> None:
        # U1 §3.2：xtquant 用线程池 submit 回调且不取 Future 结果，异常会静默。
        # 适配器把它记下来，方便上层用 quant order-status 排查。
        self._push_status({"remark": "", "status": "unknown", "callback": name, "error": repr(exc)})

    def _resolve_order_id(self, client_order_id: str) -> int:
        cached = self._cache.get(client_order_id)
        if cached is not None and cached.order_id > 0:
            return cached.order_id
        # 缓存丢了（重启后）——先查一次当日订单表补齐
        self.query(client_order_id)
        cached = self._cache.get(client_order_id)
        if cached is None or cached.order_id <= 0:
            raise UnknownClientOrder(
                f"{client_order_id}：本地无 order_id 缓存且当日订单表未匹配到 remark"
            )
        return cached.order_id
