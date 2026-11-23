"""自动执行器：把「清单 → 报单 → 盯单 → 收盘对账 → 记账」串起来。

三重开关同时打开才生效：
1. `config/control.toml` 的 `master.enabled`（总闸）
2. `config/control.toml` 的 `account.<名字>.enabled`（账户开关）
3. `config/execution.toml` 的 `[auto_trade].enabled`（本轮新增的执行开关）
   + `stages.execution`（信号→执行环节开关，沿用第 1 轮的定义）

任一关闭都在通知里写明是哪一层拦住的，不静默。

幂等：client_order_id 相同的重复提交返回第一次的结果，靠 order.read_orders 兜住。

断点恢复：读当天已有的 orders/<day>.jsonl，未决订单继续 query，不重复报单。
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from quant import paths
from quant.execution.ticket import Ticket
from quant.live import order as order_module
from quant.live.channel import OrderRequest
from quant.live.sim_channel import Disconnected, SimChannel, SimChannelConfig


class ExecutionConfigError(ValueError):
    """执行配置不合法。"""


class TripleGateClosed(RuntimeError):
    """三重开关没有全部打开，不能报单。"""


@dataclass(frozen=True)
class ExecutorConfig:
    enabled: bool = False
    mode: str = "sim"  # sim | live
    poll_interval_sec: int = 5
    close_auction_time: str = "15:00"
    unresolved_policy: str = "block"  # block | cancel
    max_amount_per_order: float = 1_000_000.0
    max_orders_per_day: int = 20
    sim: SimChannelConfig = field(default_factory=SimChannelConfig)

    def __post_init__(self) -> None:
        if self.mode not in ("sim", "live"):
            raise ExecutionConfigError(f"mode 只能是 sim 或 live：{self.mode}")
        if self.mode == "live":
            raise ExecutionConfigError(
                "真实通道未在本轮实现（mode=live 属于第 7 轮）；先把 mode 改回 sim"
            )
        if self.unresolved_policy not in ("block", "cancel"):
            raise ExecutionConfigError(
                f"unresolved_policy 只能是 block 或 cancel：{self.unresolved_policy}"
            )
        if self.poll_interval_sec < 1:
            raise ExecutionConfigError(f"poll_interval_sec 至少 1 秒：{self.poll_interval_sec}")
        if self.max_amount_per_order <= 0:
            raise ExecutionConfigError(
                f"max_amount_per_order 必须大于 0：{self.max_amount_per_order}"
            )
        if not (1 <= self.max_orders_per_day <= 999):
            raise ExecutionConfigError(
                f"max_orders_per_day 应在 1 到 999：{self.max_orders_per_day}"
            )
        hh, _, mm = self.close_auction_time.partition(":")
        if not (hh.isdigit() and mm.isdigit() and 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
            raise ExecutionConfigError(
                f"close_auction_time 应写成 HH:MM：{self.close_auction_time}"
            )


def load_execution_config(path: Path | None = None) -> ExecutorConfig:
    """读取 config/execution.toml。文件不存在时返回全部默认（enabled=False）。"""
    target = path or paths.config_dir() / "execution.toml"
    if not target.exists():
        return ExecutorConfig()
    with open(target, "rb") as handle:
        raw = tomllib.load(handle)
    auto = raw.get("auto_trade", {})
    sim_raw = raw.get("sim_channel", {})
    executor_raw = raw.get("executor", {})
    limits_raw = raw.get("limits", {})
    sim = SimChannelConfig(
        fill_delay_ms=int(sim_raw.get("fill_delay_ms", 0)),
        partial_rate=float(sim_raw.get("partial_rate", 0.0)),
        disconnect_rate=float(sim_raw.get("disconnect_rate", 0.0)),
        reject_rate=float(sim_raw.get("reject_rate", 0.0)),
        random_seed=int(sim_raw.get("random_seed", 0)),
        fill_price_mode=str(sim_raw.get("fill_price_mode", "limit")),
        price_bands={
            str(symbol): (float(band[0]), float(band[1]))
            for symbol, band in (sim_raw.get("price_bands") or {}).items()
        },
    )
    return ExecutorConfig(
        enabled=bool(auto.get("enabled", False)),
        mode=str(auto.get("mode", "sim")),
        poll_interval_sec=int(executor_raw.get("poll_interval_sec", 5)),
        close_auction_time=str(executor_raw.get("close_auction_time", "15:00")),
        unresolved_policy=str(executor_raw.get("unresolved_policy", "block")),
        max_amount_per_order=float(limits_raw.get("max_amount_per_order", 1_000_000)),
        max_orders_per_day=int(limits_raw.get("max_orders_per_day", 20)),
        sim=sim,
    )


@dataclass
class ExecutionResult:
    """一次自动执行的汇总。"""

    submitted: list[order_module.Order] = field(default_factory=list)
    skipped_idempotent: list[order_module.Order] = field(default_factory=list)
    blocked_by_limits: list[str] = field(default_factory=list)
    blocked_by_gate: list[str] = field(default_factory=list)
    unresolved: list[order_module.Order] = field(default_factory=list)
    reconciled: list[order_module.Order] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and not self.unresolved


class Executor:
    """自动执行器。channel 通过构造参数注入，方便测试时替换成 SimChannel。"""

    def __init__(self, config: ExecutorConfig, channel: SimChannel | None = None) -> None:
        self.config = config
        self.channel = channel if channel is not None else SimChannel(config.sim)

    def build_requests(
        self, ticket: Ticket, nav: float, fingerprint: str
    ) -> tuple[list[tuple[order_module.Order, OrderRequest]], list[str]]:
        """把 Ticket 变成 (Order, OrderRequest) 列表；触发限制时返回拒绝原因。"""
        trade_day = date.fromisoformat(ticket.trade_date)
        requests: list[tuple[order_module.Order, OrderRequest]] = []
        limits_blocked: list[str] = []
        if len(ticket.lines) > self.config.max_orders_per_day:
            limits_blocked.append(
                f"清单有 {len(ticket.lines)} 笔，超过 max_orders_per_day={self.config.max_orders_per_day}"
            )
            return [], limits_blocked
        # seq 只对通过限制的行走一遍；blocked 行不占号，否则今天超限被跳过的那一行占掉 seq，
        # 明天同样清单里其它行的编号就整体错位，破坏幂等
        seq = 0
        for line in ticket.lines:
            if line.amount > self.config.max_amount_per_order:
                limits_blocked.append(
                    f"{line.symbol} 金额 {line.amount:.2f} 超过单笔上限 {self.config.max_amount_per_order:.2f}"
                )
                continue
            seq += 1
            oid = order_module.make_client_order_id(ticket.account, trade_day, seq, fingerprint)
            order = order_module.Order(
                client_order_id=oid,
                account=ticket.account,
                trade_date=ticket.trade_date,
                symbol=line.symbol,
                side=line.side,
                quantity=line.quantity,
                price=line.limit_price,
            )
            req = OrderRequest(
                client_order_id=oid,
                symbol=line.symbol,
                side=line.side,  # type: ignore[arg-type]
                quantity=line.quantity,
                price=line.limit_price,
            )
            requests.append((order, req))
        return requests, limits_blocked

    def submit_ticket(
        self,
        ticket: Ticket,
        account_dir: Path,
        nav: float,
        targets: dict[str, float],
        *,
        gate_open: bool = True,
        gate_reason: str = "",
    ) -> ExecutionResult:
        """报单：三重开关都通过才提交；每个 client_order_id 只报一次。"""
        result = ExecutionResult()
        if not ticket.actionable:
            result.error = "清单不可执行：" + "；".join(ticket.blocked or ["没有委托行"])
            return result
        if not gate_open:
            result.blocked_by_gate.append(gate_reason or "三重开关未全部打开")
            return result
        if not self.config.enabled:
            result.blocked_by_gate.append(
                "config/execution.toml 的 [auto_trade].enabled 是 false；自动化未开启"
            )
            return result
        path = order_module.orders_path(account_dir, date.fromisoformat(ticket.trade_date))
        existing = order_module.read_orders(path)
        fingerprint = order_module.ticket_fingerprint(
            [line.to_dict() if hasattr(line, "to_dict") else vars(line) for line in ticket.lines],
            nav,
            targets,
        )
        requests, limits_blocked = self.build_requests(ticket, nav, fingerprint)
        result.blocked_by_limits = limits_blocked
        if limits_blocked and not requests:
            result.error = "所有委托都触发了限制"
            return result
        for order, req in requests:
            known = existing.get(order.client_order_id)
            if known is not None and known.status != "pending":
                result.skipped_idempotent.append(known)
                continue
            # 先把 pending 落盘再报单。崩在报单之前 → 重启时看到 pending → 走 re-submit；
            # 崩在报单之后、更新落盘之前 → SimChannel/真实柜台都按 client_order_id 幂等，
            # 重报返回同一个 ack。规格 §6「提交前崩了不重复报单」这条要求靠这个顺序满足。
            if known is None:
                order_module.append_order(path, order)
                known = order
            try:
                ack = self.channel.submit(req)
            except Disconnected as exc:
                result.error = (
                    f"通道断线：{order.client_order_id} 已落 pending，重启或恢复后继续调用 auto-run 即可"
                    f"（原始异常：{exc}）"
                )
                return result
            ext_id = ack.external_id if ack.external_id else None
            submitted = known.transition("submitted", external_order_id=ext_id)
            order_module.append_order(path, submitted)
            if ack.ok:
                final = submitted.transition("accepted", external_order_id=ext_id)
            else:
                final = submitted.transition("rejected", reason=ack.reason or "通道拒单")
            order_module.append_order(path, final)
            result.submitted.append(final)
        return result

    def poll(self, account_dir: Path, trade_day: date) -> list[order_module.Order]:
        """轮询所有未决订单，返回状态更新后的 Order 列表。

        遇到通道断线时调用一次 heartbeat；heartbeat 内部按配置的恢复概率决定要不要 reconnect，
        这样模拟通道的自然恢复路径与真实通道的心跳检测走同一段代码。
        """
        path = order_module.orders_path(account_dir, trade_day)
        orders = order_module.read_orders(path)
        updated: list[order_module.Order] = []
        reconnect_attempted = False
        for o in orders.values():
            if o.is_terminal:
                updated.append(o)
                continue
            try:
                status = self.channel.query(o.client_order_id)
            except Disconnected:
                if not reconnect_attempted:
                    self.channel.heartbeat()
                    reconnect_attempted = True
                try:
                    status = self.channel.query(o.client_order_id)
                except Disconnected:
                    updated.append(o)
                    continue
            new_order = self._apply_status(o, status)
            if new_order != o:
                order_module.append_order(path, new_order)
                updated.append(new_order)
            else:
                updated.append(o)
        return updated

    def reconcile(
        self, account_dir: Path, trade_day: date, *, unresolved_policy: str | None = None
    ) -> ExecutionResult:
        """收盘对账。先向通道拉一次最新状态，再把剩下的未决订单按策略处理（block 或 cancel）。"""
        policy = unresolved_policy or self.config.unresolved_policy
        path = order_module.orders_path(account_dir, trade_day)
        result = ExecutionResult()
        for o in self.poll(account_dir, trade_day):
            if o.is_terminal:
                result.reconciled.append(o)
                continue
            if policy == "cancel":
                ack = self.channel.cancel(o.client_order_id)
                if ack.status == "cancelled":
                    new_order = o.transition(
                        "cancelled",
                        filled_quantity=o.filled_quantity,
                        avg_fill_price=o.avg_fill_price,
                        reason=ack.reason or "收盘自动撤单",
                    )
                    order_module.append_order(path, new_order)
                    result.reconciled.append(new_order)
                else:
                    result.unresolved.append(o)
            else:
                result.unresolved.append(o)
        return result

    def _apply_status(self, o: order_module.Order, status) -> order_module.Order:
        """把通道返回的状态映射到 Order 的转换。"""
        if status.status == "filled":
            return o.transition(
                "filled",
                filled_quantity=status.filled_quantity,
                avg_fill_price=status.avg_fill_price,
            )
        if status.status == "partial":
            return o.transition(
                "partial",
                filled_quantity=status.filled_quantity,
                avg_fill_price=status.avg_fill_price,
            )
        if status.status == "cancelled":
            return o.transition(
                "cancelled",
                filled_quantity=o.filled_quantity,
                avg_fill_price=o.avg_fill_price,
                reason=status.reason or "通道返回已撤",
            )
        if status.status == "rejected":
            return o.transition("rejected", reason=status.reason or "通道拒单")
        return o
