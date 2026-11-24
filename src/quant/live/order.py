"""订单状态机。

状态：pending → submitted → accepted / rejected → partial → filled → cancelled
终态：filled、rejected、cancelled——一旦到达就不能再变。

`client_order_id` 的构造规则（幂等性保证）：
    {account}/{YYYY-MM-DD}/{seq:03d}@{ticket_hash}

同一份清单重复提交得到同一个 id。清单内容（订单列表 + 净值 + 目标权重）
变了，`ticket_hash` 也变。这是「重启后不会重复报单」的基础。

Order 是**不可变**的记录。状态转换产生新对象，`OrderLog` 负责落盘与恢复。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from pathlib import Path

STATUSES = ("pending", "submitted", "accepted", "rejected", "partial", "filled", "cancelled")
TERMINAL = frozenset({"filled", "rejected", "cancelled"})

# 合法的转换边。每一对 (from, to) 都在测试里断言一次。
TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"submitted", "cancelled"}),
    "submitted": frozenset({"accepted", "rejected", "cancelled"}),
    # accepted → rejected 是真实柜台会给的（第 9 轮 §6）：`order_stock` 返回正数只说明客户端
    # 收下了指令，随后仍可能推来 57（废单：资金不足、停牌、合约错误）。少了这条边，本地会永远
    # 停在 accepted，第二天被"有委托在等待结果"卡住，而柜台那边早就没有这张单了。
    "accepted": frozenset({"partial", "filled", "cancelled", "rejected"}),
    "partial": frozenset({"partial", "filled", "cancelled"}),
    "filled": frozenset(),
    "rejected": frozenset(),
    "cancelled": frozenset(),
}


class IllegalTransition(ValueError):
    """状态转换不合法。"""


@dataclass(frozen=True)
class Order:
    """一笔委托的完整记录。"""

    client_order_id: str
    account: str
    trade_date: str  # YYYY-MM-DD
    symbol: str
    side: str  # buy | sell
    quantity: int
    price: float
    status: str = "pending"
    filled_quantity: int = 0
    avg_fill_price: float = 0.0
    external_order_id: str | None = None
    reason: str = ""
    submitted_at: str | None = None
    updated_at: str | None = None
    events: tuple[dict, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"未知状态：{self.status}")
        if self.quantity <= 0:
            raise ValueError(f"委托数量必须是正整数：{self.quantity}")
        if self.price < 0:
            raise ValueError(f"委托价格不能为负：{self.price}")
        if not (0 <= self.filled_quantity <= self.quantity):
            raise ValueError(f"已成交数量 {self.filled_quantity} 超出范围 [0, {self.quantity}]")

    @property
    def remaining(self) -> int:
        return self.quantity - self.filled_quantity

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL

    def transition(
        self,
        new_status: str,
        *,
        filled_quantity: int | None = None,
        avg_fill_price: float | None = None,
        external_order_id: str | None = None,
        reason: str | None = None,
        at: datetime | None = None,
    ) -> Order:
        """返回转换后的新对象；不合法就抛 IllegalTransition，不静默。"""
        if new_status not in STATUSES:
            raise IllegalTransition(f"未知状态：{new_status}")
        if new_status not in TRANSITIONS[self.status]:
            raise IllegalTransition(
                f"{self.client_order_id}: 不能从 {self.status} 转到 {new_status}；"
                f"合法的下一状态：{sorted(TRANSITIONS[self.status]) or '（终态）'}"
            )
        stamp = (at or datetime.now()).isoformat(timespec="seconds")
        event = {"from": self.status, "to": new_status, "at": stamp}
        if reason:
            event["reason"] = reason
        if filled_quantity is not None:
            event["filled_quantity"] = filled_quantity
        if avg_fill_price is not None:
            event["avg_fill_price"] = avg_fill_price
        updates: dict = {
            "status": new_status,
            "updated_at": stamp,
            "events": (*self.events, event),
        }
        if new_status == "submitted" and self.submitted_at is None:
            updates["submitted_at"] = stamp
        if filled_quantity is not None:
            if filled_quantity < self.filled_quantity:
                raise IllegalTransition(
                    f"{self.client_order_id}: 已成交数量不能倒退 "
                    f"（{self.filled_quantity} → {filled_quantity}）"
                )
            if filled_quantity > self.quantity:
                raise IllegalTransition(
                    f"{self.client_order_id}: 已成交数量超过委托量 {self.quantity}"
                )
            if new_status == "filled" and filled_quantity != self.quantity:
                raise IllegalTransition(
                    f"{self.client_order_id}: filled 要求 filled_quantity == quantity，"
                    f"实际 {filled_quantity} ≠ {self.quantity}"
                )
            if new_status == "partial" and filled_quantity == self.quantity:
                raise IllegalTransition(
                    f"{self.client_order_id}: partial 时 filled_quantity 必须小于 quantity"
                )
            updates["filled_quantity"] = filled_quantity
        # partial → partial 只有在成交数量真的前进时才有意义，同量自环是噪声
        if (
            self.status == "partial"
            and new_status == "partial"
            and (filled_quantity is None or filled_quantity <= self.filled_quantity)
        ):
            raise IllegalTransition(
                f"{self.client_order_id}: partial → partial 必须让已成交数量前进"
                f"（当前 {self.filled_quantity}）"
            )
        if avg_fill_price is not None:
            if avg_fill_price < 0:
                raise IllegalTransition(f"均价不能为负：{avg_fill_price}")
            updates["avg_fill_price"] = avg_fill_price
        if external_order_id is not None:
            updates["external_order_id"] = external_order_id
        if reason is not None:
            updates["reason"] = reason
        return replace(self, **updates)

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------- client_order_id


def ticket_fingerprint(orders: list[dict], nav: float, targets: dict[str, float]) -> str:
    """清单内容的 sha256 前 8 位。订单列表、净值、目标权重任何一个变了，指纹就变。"""
    payload = json.dumps(
        {"orders": orders, "nav": round(nav, 6), "targets": {k: round(v, 6) for k, v in targets.items()}},
        ensure_ascii=False,
        sort_keys=True,
    )  # fmt: skip
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]


def make_client_order_id(account: str, trade_day: date, seq: int, fingerprint: str) -> str:
    """构造幂等的委托编号。seq 从 1 开始。"""
    if seq < 1:
        raise ValueError(f"seq 必须从 1 开始：{seq}")
    if not (1 <= seq <= 999):
        raise ValueError(f"一天不能超过 999 笔：{seq}")
    return f"{account}/{trade_day:%Y-%m-%d}/{seq:03d}@{fingerprint}"


# ------------------------------------------------------------------ 落盘与恢复


class CorruptedOrderLog(ValueError):
    """订单账本被截断或格式坏掉。"""


def orders_path(account_dir: Path, trade_day: date) -> Path:
    return account_dir / "orders" / f"{trade_day:%Y-%m-%d}.jsonl"


def append_order(path: Path, order: Order) -> None:
    """追加一条状态转换记录。append-only，不覆盖。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(order.to_dict(), ensure_ascii=False) + "\n")


def read_orders(path: Path) -> dict[str, Order]:
    """读取订单账本，返回 {client_order_id: 最新状态的 Order}。

    同一个 id 出现多次时取最后一次的状态（因为 Order.transition 返回新对象、
    每次都会 append）。文件损坏时报 CorruptedOrderLog 并指明行号，不猜。
    """
    if not path.exists():
        return {}
    orders: dict[str, Order] = {}
    text = path.read_text(encoding="utf-8")
    if text and not text.endswith("\n"):
        raise CorruptedOrderLog(f"{path} 最后一行没有以换行结束，可能中途被截断")
    for i, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            raise CorruptedOrderLog(f"{path} 第 {i} 行是空行，账本被破坏")
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CorruptedOrderLog(f"{path} 第 {i} 行 JSON 解析失败：{exc}") from None
        try:
            events = tuple(record.get("events", []))
            order = Order(
                **{k: v for k, v in record.items() if k != "events"},
                events=events,
            )
        except (TypeError, ValueError) as exc:
            raise CorruptedOrderLog(f"{path} 第 {i} 行不能还原为 Order：{exc}") from None
        orders[order.client_order_id] = order
    return orders


def order_exists(path: Path, client_order_id: str) -> Order | None:
    """幂等查询：这个委托编号已经存在吗？"""
    return read_orders(path).get(client_order_id)
