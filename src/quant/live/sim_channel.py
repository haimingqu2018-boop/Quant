"""模拟通道：行为贴近真实柜台，用来在没有券商接口时把执行链路跑通。

与真实通道的差异（第 7 轮写真实通道时要保留这些语义）：
- submit 是同步返回，但真实网络下有延迟；这里用 `fill_delay_ms` 模拟。
- 撮合：限价单在价格触及时成交；这里用 `fill_price` 决定成交价。
- 断线：`submit` / `query` / `cancel` 抛 `Disconnected`（channel.py 里那个唯一的类，
  执行器只认它）、on_message 暂停推送、heartbeat 返回 False。恢复后按消息发生顺序补齐。

给定同一份订单序列和同一随机种子，两次运行的成交完全一致（可重放）。

时段闸门（`quant.live.window`）故意**不**装在这里：闸门保护的是"别在柜台不收单的
时间把真钱发出去"，模拟通道后面没有柜台，演练、测试、CI 任何时间都得能跑。
真实通道的 `QmtChannel.submit` / `cancel` 才查闸门。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime

from quant.live.channel import (
    CancelAck,
    Disconnected,
    OrderAck,
    OrderRequest,
    OrderStatus,
    TradeMessage,
)

__all__ = ["SimChannel", "SimChannelConfig", "Disconnected"]


# 剩余数量小于这个值就不再拆单，避免 partial_rate=1.0 时永远走不到终态。
# 100 对应 A 股一手的常见规模。
_TAIL_LOT = 100


@dataclass
class _OrderState:
    request: OrderRequest
    external_id: str
    status: str = "pending"  # pending → accepted → partial → filled / cancelled / rejected
    filled_quantity: int = 0
    avg_fill_price: float = 0.0
    reason: str = ""
    messages: list[TradeMessage] = field(default_factory=list)
    submitted_at: datetime | None = None


@dataclass
class SimChannelConfig:
    """模拟通道的行为参数。"""

    fill_delay_ms: int = 0  # 从报单到第一次撮合之间的延迟（毫秒，用于日志时间戳）
    partial_rate: float = 0.0  # 部分成交的概率，0 表示全部一次成交
    disconnect_rate: float = (
        0.0  # heartbeat 时触发断线的概率；submit/query/cancel 遇到已断线时抛 Disconnected
    )
    reject_rate: float = 0.0  # 随机拒单的概率
    random_seed: int = 0
    # 触发这些价格时拒单（模拟涨跌停）：{symbol: (最低价, 最高价)}
    price_bands: dict[str, tuple[float, float]] = field(default_factory=dict)
    # 撮合价策略：如何从 request.price 得到成交价
    fill_price_mode: str = "limit"  # limit：按限价成交；mid：限价与参考价的中点

    def __post_init__(self) -> None:
        for name in ("partial_rate", "disconnect_rate", "reject_rate"):
            value = getattr(self, name)
            if not (0.0 <= value <= 1.0):
                raise ValueError(f"{name} 应在 0 到 1 之间：{value}")
        if self.fill_price_mode not in ("limit", "mid"):
            raise ValueError(f"fill_price_mode 未知：{self.fill_price_mode}")
        if self.fill_delay_ms < 0:
            raise ValueError(f"fill_delay_ms 不能为负：{self.fill_delay_ms}")


class SimChannel:
    """模拟通道，实现 Channel Protocol。"""

    def __init__(self, config: SimChannelConfig | None = None) -> None:
        self.config = config or SimChannelConfig()
        self._orders: dict[str, _OrderState] = {}
        self._callbacks: list = []
        self._rng = random.Random(self.config.random_seed)
        self._disconnected = False
        self._pending_messages: list[TradeMessage] = []
        self._external_seq = 0
        self._rejected_ids: set[str] = set()

    # ---------------------------------------------------------------- 对外接口

    def submit(self, request: OrderRequest) -> OrderAck:
        """幂等报单：同一 client_order_id 重复调用返回第一次的结果。"""
        if self._disconnected:
            raise Disconnected("模拟通道断线")
        existing = self._orders.get(request.client_order_id)
        if existing is not None:
            return self._ack_from(existing)
        # 拒单检查：价格超出涨跌停带
        band = self.config.price_bands.get(request.symbol)
        if band is not None and not (band[0] <= request.price <= band[1]):
            state = self._new_state(request, status="rejected")
            state.reason = f"价格 {request.price} 超出涨跌停带 [{band[0]}, {band[1]}]"
            self._orders[request.client_order_id] = state
            self._rejected_ids.add(request.client_order_id)
            return OrderAck(request.client_order_id, "rejected", reason=state.reason)
        if self.config.reject_rate > 0 and self._rng.random() < self.config.reject_rate:
            state = self._new_state(request, status="rejected")
            state.reason = "随机拒单（模拟通道）"
            self._orders[request.client_order_id] = state
            self._rejected_ids.add(request.client_order_id)
            return OrderAck(request.client_order_id, "rejected", reason=state.reason)
        # 正常接受
        state = self._new_state(request, status="accepted")
        self._orders[request.client_order_id] = state
        # 立即撮合一次（模拟 fill_delay 之后再成交）
        self._match(state)
        return self._ack_from(state)

    def cancel(self, client_order_id: str) -> CancelAck:
        if self._disconnected:
            raise Disconnected("模拟通道断线")
        state = self._orders.get(client_order_id)
        if state is None:
            return CancelAck(client_order_id, "rejected", reason="委托不存在")
        if state.status in ("filled", "cancelled", "rejected"):
            return CancelAck(client_order_id, "rejected", reason=f"已经是终态：{state.status}")
        state.status = "cancelled"
        if state.filled_quantity > 0:
            state.reason = f"剩余 {state.request.quantity - state.filled_quantity} 已撤"
        return CancelAck(client_order_id, "cancelled", reason=state.reason)

    def query(self, client_order_id: str) -> OrderStatus:
        if self._disconnected:
            raise Disconnected("模拟通道断线")
        state = self._orders.get(client_order_id)
        if state is None:
            return OrderStatus(client_order_id, "unknown", reason="委托不存在")
        # 查询时尝试撮合剩余量（模拟成交陆续到来）
        if state.status in ("accepted", "partial"):
            self._match(state)
        return OrderStatus(
            client_order_id=client_order_id,
            status=state.status,
            filled_quantity=state.filled_quantity,
            avg_fill_price=state.avg_fill_price,
            external_id=state.external_id,
            reason=state.reason,
        )

    def on_message(self, callback) -> None:
        self._callbacks.append(callback)

    def heartbeat(self) -> bool:
        """随机断线时 heartbeat 返回 False；恢复时返回 True。"""
        if self._disconnected:
            # 断线后每次心跳 20% 概率恢复
            if self._rng.random() < 0.2:
                self._disconnected = False
                self._flush_pending()
            return self._disconnected is False
        if self.config.disconnect_rate > 0 and self._rng.random() < self.config.disconnect_rate:
            self._disconnected = True
            return False
        return True

    # ---------------------------------------------------------------- 内部撮合

    def _new_state(self, request: OrderRequest, status: str) -> _OrderState:
        self._external_seq += 1
        now = datetime.now()
        return _OrderState(
            request=request,
            external_id=f"SIM{self._external_seq:08d}",
            status=status,
            submitted_at=now,
        )

    def _match(self, state: _OrderState) -> None:
        """撮合剩余量。partial_rate > 0 时随机拆单；剩余 ≤ _TAIL_LOT 时强制全成，
        避免 partial_rate=1.0 时"每次只吃掉一半"永远走不完。"""
        remaining = state.request.quantity - state.filled_quantity
        if remaining <= 0:
            return
        price = self._match_price(state)
        if (
            self.config.partial_rate > 0
            and remaining > _TAIL_LOT
            and self._rng.random() < self.config.partial_rate
        ):
            # 部分成交：随机取 1 到 remaining-1
            qty = self._rng.randint(1, remaining - 1)
        else:
            qty = remaining
        state.filled_quantity += qty
        total_value = state.avg_fill_price * (state.filled_quantity - qty) + price * qty
        state.avg_fill_price = total_value / state.filled_quantity
        state.status = "filled" if state.filled_quantity == state.request.quantity else "partial"
        msg = TradeMessage(
            client_order_id=state.request.client_order_id,
            symbol=state.request.symbol,
            side=state.request.side,
            quantity=qty,
            price=price,
            timestamp=datetime.now().isoformat(timespec="milliseconds"),
        )
        state.messages.append(msg)
        self._push(msg)

    def _match_price(self, state: _OrderState) -> float:
        if self.config.fill_price_mode == "limit":
            return state.request.price
        # mid：加一个小幅波动，让均价与限价不同
        return round(state.request.price * (1 + self._rng.uniform(-0.001, 0.001)), 4)

    def _push(self, msg: TradeMessage) -> None:
        if self._disconnected:
            self._pending_messages.append(msg)
            return
        for cb in self._callbacks:
            cb(msg)

    def _flush_pending(self) -> None:
        for msg in self._pending_messages:
            for cb in self._callbacks:
                cb(msg)
        self._pending_messages.clear()

    def _ack_from(self, state: _OrderState) -> OrderAck:
        if state.status == "rejected":
            return OrderAck(state.request.client_order_id, "rejected", reason=state.reason)
        return OrderAck(state.request.client_order_id, "accepted", external_id=state.external_id)

    # ---------------------------------------------------------------- 测试钩子

    def force_disconnect(self) -> None:
        """测试用：强制断线。"""
        self._disconnected = True

    def force_reconnect(self) -> None:
        """测试用：强制恢复。"""
        self._disconnected = False
        self._flush_pending()
