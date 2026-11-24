"""自动执行器：把「清单 → 报单 → 盯单 → 收盘对账 → 记账」串起来。

三重开关同时打开才生效：
1. `config/control.toml` 的 `master.enabled`（总闸）
2. `config/control.toml` 的 `account.<名字>.enabled`（账户开关）
3. `config/execution.toml` 的 `[auto_trade].enabled`（本轮新增的执行开关）
   + `stages.execution`（信号→执行环节开关，沿用第 1 轮的定义）

任一关闭都在通知里写明是哪一层拦住的，不静默。

mode 参数（第 7 轮起）：
- `sim`：走 `SimChannel`，与本地模拟柜台对接；
- `live`：走 `QmtChannel`，对接 xtquant。构造时 `[qmt]` 段必须齐、环境变量
  `QMT_CONFIRM` 必须等于 `[auto_trade].confirm_phrase`——两道不过就在 gate 层拦住，
  到不了 QmtChannel.__init__。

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
from quant.live.channel import Channel, Disconnected, OrderRequest, SubmitRefused
from quant.live.channel_trace import ChannelTrace
from quant.live.sim_channel import SimChannel, SimChannelConfig


class ExecutionConfigError(ValueError):
    """执行配置不合法。"""


class TripleGateClosed(RuntimeError):
    """三重开关没有全部打开，不能报单。"""


@dataclass(frozen=True)
class QmtConfig:
    """`[qmt]` 段。mode=live 时按 QmtChannel 参数原样传给适配器。"""

    path: str = ""
    session_id: int = 0
    account: str = ""
    account_type: str = "STOCK"
    strategy_name: str = "quant"
    order_remark_prefix: str = "Q"

    def missing(self) -> list[str]:
        out: list[str] = []
        if not self.path:
            out.append("path")
        if not self.account:
            out.append("account")
        if not isinstance(self.session_id, int) or self.session_id == 0:
            out.append("session_id")
        return out


@dataclass(frozen=True)
class ExecutorConfig:
    enabled: bool = False
    mode: str = "sim"  # sim | live
    confirm_phrase: str = "我已知风险并自担合规"
    poll_interval_sec: int = 5
    close_auction_time: str = "15:00"
    unresolved_policy: str = "block"  # block | cancel
    max_amount_per_order: float = 1_000_000.0
    max_orders_per_day: int = 20
    sim: SimChannelConfig = field(default_factory=SimChannelConfig)
    qmt: QmtConfig = field(default_factory=QmtConfig)

    def __post_init__(self) -> None:
        if self.mode not in ("sim", "live"):
            raise ExecutionConfigError(f"mode 只能是 sim 或 live：{self.mode}")
        if self.mode == "live":
            missing = self.qmt.missing()
            if missing:
                raise ExecutionConfigError(
                    "mode=live 需要 config/execution.toml 的 [qmt] 段填齐，缺少："
                    + "、".join(missing)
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
    qmt_raw = raw.get("qmt", {})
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
    qmt = QmtConfig(
        path=str(qmt_raw.get("path", "") or ""),
        session_id=int(qmt_raw.get("session_id", 0) or 0),
        account=str(qmt_raw.get("account", "") or ""),
        account_type=str(qmt_raw.get("account_type", "STOCK")),
        strategy_name=str(qmt_raw.get("strategy_name", "quant")),
        order_remark_prefix=str(qmt_raw.get("order_remark_prefix", "Q")),
    )
    return ExecutorConfig(
        enabled=bool(auto.get("enabled", False)),
        mode=str(auto.get("mode", "sim")),
        confirm_phrase=str(auto.get("confirm_phrase", "我已知风险并自担合规")),
        poll_interval_sec=int(executor_raw.get("poll_interval_sec", 5)),
        close_auction_time=str(executor_raw.get("close_auction_time", "15:00")),
        unresolved_policy=str(executor_raw.get("unresolved_policy", "block")),
        max_amount_per_order=float(limits_raw.get("max_amount_per_order", 1_000_000)),
        max_orders_per_day=int(limits_raw.get("max_orders_per_day", 20)),
        sim=sim,
        qmt=qmt,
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
    anomalies: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and not self.unresolved


class Executor:
    """自动执行器。channel 通过构造参数注入，方便测试时替换成 SimChannel 或 fake QmtChannel。

    不注入时按 cfg.mode 自动装配：sim → SimChannel；live → QmtChannel（xtquant）。
    """

    def __init__(
        self,
        config: ExecutorConfig,
        channel: Channel | None = None,
        *,
        trace_base: Path | None = None,
        alert_path: Path | None = None,
    ) -> None:
        """`trace_base` / `alert_path` 只给测试用：把通道留痕与告警指到临时目录，
        不注入时按规格写 `runs/live/<账户>/<日>/` 与 `alerts/alerts.jsonl`。"""
        self.config = config
        self.anomalies: list[str] = []
        self._trace_base = trace_base
        self._alert_path = alert_path
        # 通道留痕（第 8 轮 §5.1）：submit_ticket / poll / reconcile 各自设好当次上下文，
        # _drain_channel_notes 取走三个推送队列写进 runs/live/<账户>/<日>/channel_messages.jsonl。
        self._trace_trade_day: date | None = None
        self._trace: ChannelTrace | None = None
        self._trace_key: tuple[str, str] | None = None
        if channel is not None:
            self.channel: Channel = channel
        elif config.mode == "live":
            # 延迟 import：只有真要用 QMT 时才需要 xtquant 依赖，
            # 免得所有 quant 命令在没有装 xtquant 的机器上直接崩
            from quant.live.qmt import QmtChannel

            q = config.qmt
            self.channel = QmtChannel(
                account=q.account,
                path=q.path,
                session_id=q.session_id,
                confirm_phrase=config.confirm_phrase,
                account_type=q.account_type,
                strategy_name=q.strategy_name,
                order_remark_prefix=q.order_remark_prefix,
            )
        else:
            self.channel = SimChannel(config.sim)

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
        self._trace_trade_day = date.fromisoformat(ticket.trade_date)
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
                # 断线时柜台已经推过来的东西也要留痕——停在这里不取，队列里的就再没人看见了
                self._drain_channel_notes(existing)
                # 疑点要跟着结果回去：断线恰恰是"留痕写不下去/队列积压"最容易发生的一刻。
                # 只留在 self.anomalies 里，调用方（auto-run、日报）看到的结果是空的
                result.anomalies = list(self.anomalies)
                return result
            except SubmitRefused as exc:
                # 时段闸门、同委托号内容冲突、柜台状态不明——三种都没有把新单报出去
                # （或无法确认有没有报出去）。pending 已经落盘，停在这里等人工处置；
                # 继续往下走只会把后面的单子也带进不确定的状态。
                result.error = f"{order.client_order_id} 未提交：{exc}"
                self._drain_channel_notes(existing)
                self._alert_gate("submit", exc, name=order.account)
                result.anomalies = list(self.anomalies)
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
        self._drain_channel_notes(existing)
        result.anomalies = list(self.anomalies)
        return result

    def poll(self, account_dir: Path, trade_day: date) -> list[order_module.Order]:
        """轮询所有未决订单，返回状态更新后的 Order 列表。

        遇到通道断线时调用一次 heartbeat；heartbeat 内部按配置的恢复概率决定要不要 reconnect，
        这样模拟通道的自然恢复路径与真实通道的心跳检测走同一段代码。
        """
        path = order_module.orders_path(account_dir, trade_day)
        self._trace_trade_day = trade_day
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
            self._drain_channel_notes(orders)
            new_order = self._map_status(path, o, status)
            if new_order is not None and new_order != o:
                updated.append(new_order)
            else:
                updated.append(o if new_order is None else new_order)
        return updated

    def _drain_channel_notes(self, orders=None) -> None:
        """把通道积累的观察疑点（成交表与委托表对不上等）收进本次执行结果。

        通道自己不抛异常也不改账，但那些疑点必须浮到日报里，否则就烂在队列里了。
        这一段原有行为一个字不改：`drain_anomalies()` 取到的每一条仍然原样进 `self.anomalies`。

        第 8 轮 §5.1 在它后面多做两件事：
        1. 把另外三个只生产的队列（`drain_status` / `drain_info` / `drain_messages`）取走，
           写进 `runs/live/<账户>/<交易日>/channel_messages.jsonl`；
        2. 从疑点里认出"推送队列积压溢出"和断线，转成告警（key 稳定、可去重）。
        这两件都是留痕/告警，出错只补一句疑点，绝不改变记账与执行结果。

        `orders` 只用来给告警挑一个给人看的账户名（订单里的 quant 账户名），不参与任何判断。
        """
        drain = getattr(self.channel, "drain_anomalies", None)
        notes = list(drain()) if drain is not None else []
        trace = self._channel_trace(orders)
        if trace is not None:
            for note in trace.drain(self.channel):
                self._anomaly(note)
            notes = trace.report(notes)
        for note in notes:
            self._anomaly(note)

    def _channel_trace(self, orders=None) -> ChannelTrace | None:
        """当前这次调用的留痕上下文。

        落盘位置按规格 §5.1：`runs/live/<账户>/<交易日>/channel_messages.jsonl`，
        目录口径与 `live/order.py::orders_path`（`<账户目录>/orders/<日>.jsonl`）一致，
        只是根从 `data/accounts` 换到 `runs/live`——留痕不是账面，不进账户目录、不参与重放核对。
        `<账户>` 用通道的资金账号（`QmtChannel.account_id`，柜台侧对得上号的那个），
        通道没有这个属性时退回执行器自己的 `[qmt].account`；告警上给人看的账户名用订单里的
        quant 账户名，两个都对得上才对得上人。
        """
        day = self._trace_trade_day
        if day is None:
            return None
        qmt_account = str(getattr(self.channel, "account_id", "") or self.config.qmt.account or "")
        key = (qmt_account, str(day))
        if self._trace is None or self._trace_key != key:
            self._trace = ChannelTrace(
                qmt_account, trade_day=day, base_dir=self._trace_base, alert_path=self._alert_path
            )
            self._trace_key = key
        # 每次调用都按当前订单刷新一次展示用账户名（一个执行器只服务一个 quant 账户）
        self._trace.alert_account = self._ledger_account_name(orders or {})
        return self._trace

    def _gate_blocked(self, action: str, detail: str, name: str = "") -> None:
        """闸门/门控拦下了这个动作 → 一条告警（规格 §2 产生点 7）。

        留痕上下文通常已经由 drain 建好（同一个交易日、同一个资金账号），
        别在这里为了一条告警把它重建一遍——重建会把给人看的账户名刷成空。
        没建立（这个进程还没确定交易日）时什么都不做：宁可少一条告警，也不凭空造一个 key。

        `name` 是 quant 侧的账户名（委托对象自己带着）：命令行那一层用的是同一个名字
        （`ops/commands_live._gate_alert`），两边同一个 key，人去 `quant alerts` 看到的账户
        才对得上 `config/control.toml`。
        """
        trace = self._trace if self._trace is not None else self._channel_trace()
        if trace is None:
            return
        if name:
            trace.alert_account = name
        trace.gate_blocked(action, detail)

    def _alert_gate(self, action: str, exc: BaseException, name: str = "") -> None:
        """异常版的 `_gate_blocked`，只认真实通道的那几类拒绝。

        时段闸门 `TradingWindowBlocked`、确认与装配门控 `QmtConfirmMismatch` 都是"我们自己的
        安全装置把动作拦下来了"。模拟通道的拒单是演练里故意造出来的噪声，柜台拒单另有回执路径，
        把它们也报成 error 等于每跑一次对抗测试就攒一批假警报。
        """
        from quant.live import qmt as qmt_module
        from quant.live.window import TradingWindowBlocked

        if not isinstance(exc, (TradingWindowBlocked, qmt_module.QmtConfirmMismatch)):
            return
        self._gate_blocked(action, f"{type(exc).__name__}: {exc}", name=name)

    @staticmethod
    def _ledger_account_name(orders) -> str:
        """订单里的 quant 账户名；一笔都没有就空串（不猜）。"""
        for order in orders.values():
            name = getattr(order, "account", "") or ""
            if name:
                return str(name)
        return ""

    def _anomaly(self, note: str) -> None:
        if note not in self.anomalies:
            self.anomalies.append(note)

    @staticmethod
    def _bridge(frm: str, to: str) -> list[str]:
        """状态机允许的推进路径；柜台跨级返回时补上中间态。

        真实柜台会一次跳两级：`query` 在报单后第一次轮询就可能返回"已成"，
        而本地只记到 submitted。submitted → filled 在状态机里是非法的，
        但 submitted → accepted → filled 完全成立（柜台确实受理过）。
        不补这一级，poll 就会抛 IllegalTransition 把当天剩下的单子扔在半路。
        """
        if to in order_module.TRANSITIONS[frm]:
            return [to]
        if frm in ("pending", "submitted") and to in order_module.TRANSITIONS["accepted"]:
            return ["accepted", to]
        return [to]

    def _advance(
        self, path: Path, o: order_module.Order, to: str, **kw
    ) -> order_module.Order | None:
        """按状态机推进（必要时补中间态），每步都落盘；状态机不接受就返回 None 并记疑点。"""
        current = o
        steps = self._bridge(o.status, to)
        for i, step in enumerate(steps):
            last = i == len(steps) - 1
            try:
                current = current.transition(step, **kw) if last else current.transition(step)
            except order_module.IllegalTransition as exc:
                self._anomaly(
                    f"{o.client_order_id}：通道返回 {to}，但本地状态 {o.status} 转不过去（{exc}）——"
                    "这笔保持原状，收盘对账再看"
                )
                return None
            order_module.append_order(path, current)
        return current

    def _map_status(self, path: Path, o: order_module.Order, status) -> order_module.Order | None:
        """把通道返回的状态映射到 Order 的转换。"""
        if status.status == "filled":
            return self._advance(
                path,
                o,
                "filled",
                filled_quantity=status.filled_quantity,
                avg_fill_price=status.avg_fill_price,
            )
        if status.status == "partial":
            if status.filled_quantity == o.quantity:
                # 部成却已成交量等于委托量：按已成处理（柜台口径未实测，§6 清单第 6 项）
                self._anomaly(
                    f"{o.client_order_id}：通道返回 partial 但成交量 {status.filled_quantity} "
                    "已等于委托量，按 filled 记"
                )
                return self._advance(
                    path, o, "filled", filled_quantity=o.quantity, avg_fill_price=status.avg_fill_price
                )  # fmt: skip
            if o.status == "partial" and status.filled_quantity <= o.filled_quantity:
                # 同一份部分成交被重复读到：不是前进，不需要新记录
                return o
            return self._advance(
                path,
                o,
                "partial",
                filled_quantity=status.filled_quantity,
                avg_fill_price=status.avg_fill_price,
            )
        if status.status == "cancelled":
            # 部撤（柜台 53）与成交后撤（52→53）都带着已成交数量。只写本地值的话，
            # 柜台说"成了 300 股"而本地还没 poll 到过，这 300 股就在账面上消失了，
            # 而 STATUS_MAP 那句"部撤：终态，保留已成交"成了空话。取两边较大的那个：
            # 数量倒退 order.transition 本来就会拦（IllegalTransition），均价同理为 0 时不覆盖。
            filled = max(o.filled_quantity, int(status.filled_quantity or 0))
            avg = status.avg_fill_price or o.avg_fill_price
            return self._advance(
                path,
                o,
                "cancelled",
                filled_quantity=filled,
                avg_fill_price=avg,
                reason=status.reason or "通道返回已撤",
            )  # fmt: skip
        if status.status == "rejected":
            return self._advance(path, o, "rejected", reason=status.reason or "通道拒单")
        return o

    def reconcile(
        self, account_dir: Path, trade_day: date, *, unresolved_policy: str | None = None
    ) -> ExecutionResult:
        """收盘对账。先向通道拉一次最新状态，再把剩下的未决订单按策略处理（block 或 cancel）。

        撤单是异步的：U1 §1.3 明确 `cancel_order_stock` 返回 0 只代表"指令成功发出"，
        撤没撤成要看后续状态。所以发出撤单指令后再轮询一遍，一次调用尽量收敛；
        第二遍之后仍未决的就是真未决，交给下一天或人工。
        """
        policy = unresolved_policy or self.config.unresolved_policy
        path = order_module.orders_path(account_dir, trade_day)
        result = ExecutionResult()
        pending_cancel = False
        for o in self.poll(account_dir, trade_day):
            if o.is_terminal:
                result.reconciled.append(o)
                continue
            if policy != "cancel":
                result.unresolved.append(o)
                continue
            try:
                ack = self.channel.cancel(o.client_order_id)
            except (Disconnected, SubmitRefused) as exc:
                # 撤不出去也要继续看别的单子：这里抛出去会把整条对账命令打崩，
                # 而人看到的反而是"对账没跑完"。
                self._anomaly(f"{o.client_order_id} 撤单未发出：{exc}")
                self._alert_gate("cancel", exc, name=o.account)
                result.unresolved.append(o)
                continue
            if ack.status == "cancelled":
                new_order = self._advance(
                    path,
                    o,
                    "cancelled",
                    filled_quantity=o.filled_quantity,
                    avg_fill_price=o.avg_fill_price,
                    reason=ack.reason or "收盘自动撤单",
                )
                if new_order is not None:
                    result.reconciled.append(new_order)
                else:
                    result.unresolved.append(o)
            else:
                self._anomaly(f"{o.client_order_id}：撤单回执 {ack.status}（{ack.reason}）")
                # 真实通道的撤单被时段闸门拦下时不抛异常（QmtChannel.cancel 返回拒撤，见 qmt.py），
                # 所以这条路径也要报一次：柜台窗口一过，撤单就是一句话不说地没发出去。
                # 柜台自己拒的撤单不算闸门拒绝，走回执文案就够（那是单子的状态问题，另有出口）。
                if getattr(ack, "window_blocked", False):
                    self._gate_blocked("cancel", ack.reason, name=o.account)
                pending_cancel = True
                result.unresolved.append(o)
        if pending_cancel:
            after = self.poll(account_dir, trade_day)
            result.reconciled = [o for o in after if o.is_terminal]
            result.unresolved = [o for o in after if not o.is_terminal]
        result.anomalies = list(self.anomalies)
        return result

    def reconnect(
        self, account_dir: Path, trade_day: date, *, unresolved_policy: str | None = None
    ) -> ExecutionResult:
        """显式重连之后的一次全量对账（规格 §5.2）。

        与 `reconcile` 的区别只在开头这一步：先 `heartbeat()` 问一次通道现在的状态。
        - 真实通道（QMT）的 heartbeat **绝不 connect**（U1 §1.1 硬约束，重连由调用方
          `quant channel-reconnect` 新建通道实例完成），这里只是确认"新通道确实连着"；
        - 模拟通道的 heartbeat 本来就带恢复骰子，走同一段代码不需要分支。

        之后按 policy 把当日未决委托问清楚。**本方法不报单、不新增委托**；
        policy=cancel 时会不会撤单与 `reconcile` 完全同口径（时段闸门在通道内部照样生效）。
        断线没恢复时不硬撑：直接给 error，让人知道这次什么都没核对成。
        """
        result = ExecutionResult()
        self._trace_trade_day = trade_day
        path = order_module.orders_path(account_dir, trade_day)
        orders = order_module.read_orders(path)
        alive = False
        try:
            alive = bool(self.channel.heartbeat())
        except Exception as exc:  # noqa: BLE001 - 心跳本身出错也只当"没连着"，不打崩命令
            self._anomaly(f"重连后心跳出错：{type(exc).__name__}: {exc}")
        trace = self._channel_trace(orders)
        if trace is not None:
            for note in trace.drain(self.channel):
                self._anomaly(note)
        if not alive:
            result.error = (
                "重连后通道仍不可用（heartbeat 返回 False）——没有做任何对账，"
                "请先确认客户端在跑、path/session_id 有效，再重跑本命令"
            )
            result.anomalies = list(self.anomalies)
            return result
        merged = self.reconcile(account_dir, trade_day, unresolved_policy=unresolved_policy)
        result.submitted = merged.submitted
        result.skipped_idempotent = merged.skipped_idempotent
        result.blocked_by_limits = merged.blocked_by_limits
        result.blocked_by_gate = merged.blocked_by_gate
        result.unresolved = merged.unresolved
        result.reconciled = merged.reconciled
        result.anomalies = list(self.anomalies)
        if merged.error:
            result.error = merged.error
        return result
