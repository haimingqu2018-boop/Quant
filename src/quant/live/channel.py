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
    - query：断线时抛 TimeoutError；恢复后返回最新状态。
    - on_message：注册回调；成交推送按发生顺序到达，断线期间缓存、恢复后补齐。
    - heartbeat：健康检查。返回 False 表示通道当前不可用。
    """

    def submit(self, request: OrderRequest) -> OrderAck: ...

    def cancel(self, client_order_id: str) -> CancelAck: ...

    def query(self, client_order_id: str) -> OrderStatus: ...

    def on_message(self, callback) -> None: ...

    def heartbeat(self) -> bool: ...
