"""通道接口协议（Protocol）与相关数据结构。

真实券商接口（QMT）在第 7 轮适配；这一轮只定义接口并给出模拟实现。
所有实现必须满足：submit/cancel/query 幂等，on_message 只推送变化。

Protocol 用 typing.Protocol 而不是抽象基类：这样模拟通道和真实通道
不需要共同继承，任何满足方法签名的对象都能接入执行器。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

Side = Literal["buy", "sell"]


class Disconnected(RuntimeError):
    """通道当前不可用；上层应停止报单，等待人工恢复或显式重连。

    定义在这里而不是各通道实现里，是因为执行器只 `except Disconnected` 一次：
    模拟通道和真实通道各自定义一个同名类的话，mode=live 断线就会越过
    执行器的恢复分支、直接把命令打崩（第 7 轮评审 D1）。
    """


class SubmitRefused(RuntimeError):
    """通道在本地就把这笔提交拒了——没发给柜台，或者发没发出去查不清。

    与 `Disconnected` 的区别是"为什么要停"：断线是通道坏了，等恢复就能继续；
    被拒是**这条请求本身**有问题（不在交易时段、同委托号内容变了、柜台状态不明），
    重试一百次也不会变成成功。两种都要让执行器停在当前这笔，但通知的措辞和处理办法
    不一样，所以分成两个类。执行器对二者都只 `except` 基类，实现不必各自定义异常。
    """


@dataclass(frozen=True)
class OrderRequest:
    """要报出去的委托。"""

    client_order_id: str
    symbol: str
    side: Side
    quantity: int
    price: float  # 限价

    def __post_init__(self) -> None:
        if self.quantity <= 0:
            raise ValueError(f"委托数量必须是正整数：{self.quantity}")
        if self.price < 0:
            raise ValueError(f"委托价格不能为负：{self.price}")
        if self.side not in ("buy", "sell"):
            raise ValueError(f"side 只能是 buy 或 sell：{self.side}")


@dataclass(frozen=True)
class OrderAck:
    """通道对 submit 的回执。"""

    client_order_id: str
    status: str  # accepted / rejected / timeout
    external_id: str | None = None
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "accepted"


@dataclass(frozen=True)
class CancelAck:
    """通道对 cancel 的回执。"""

    client_order_id: str
    status: str  # cancelled / rejected
    reason: str = ""
    # rejected 究竟是"闸门拦的"还是"柜台拒的"，处置完全不同：前者等到点再来，后者要查单子。
    # 用布尔字段带出来，别让上层去嗅 reason 里的中文（措辞一改就静默失灵）。
    window_blocked: bool = False


@dataclass(frozen=True)
class OrderStatus:
    """query 返回的最新状态。"""

    client_order_id: str
    status: str  # pending / submitted / accepted / partial / filled / cancelled / rejected
    filled_quantity: int = 0
    avg_fill_price: float = 0.0
    external_id: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class TradeMessage:
    """成交推送。"""

    client_order_id: str
    symbol: str
    side: Side
    quantity: int
    price: float
    timestamp: str


class Channel(Protocol):
    """交易通道的最小接口。

    实现要求：
    - submit：同一 client_order_id 重复调用返回同一个 OrderAck，不重复报单。
    - cancel：只能撤未成交部分；已终态返回 rejected。
    - query：断线时抛 `Disconnected`；恢复后返回最新状态。
    - on_message：注册回调；成交推送按发生顺序到达，断线期间缓存、恢复后补齐。
    - heartbeat：健康检查。返回 False 表示通道当前不可用。
      **heartbeat 不等于重连**：模拟通道按配置的概率自行恢复（这是它的骰子语义），
      真实通道（QMT）只读状态、绝不自己 connect——官方没有自动重连，重连必须由上层显式发起，
      否则同一会话两次 connect 间隔不足 3 秒的问题会被 heartbeat 高频触发。
    - 断线一律抛本模块的 `Disconnected`，不要各实现另立同名异常。
    """

    def submit(self, request: OrderRequest) -> OrderAck: ...

    def cancel(self, client_order_id: str) -> CancelAck: ...

    def query(self, client_order_id: str) -> OrderStatus: ...

    def on_message(self, callback) -> None: ...

    def heartbeat(self) -> bool: ...
