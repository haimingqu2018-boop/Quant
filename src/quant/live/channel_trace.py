"""通道留痕：把柜台主动推送过的话接住、落盘，并把"没人取"变成告警（第 8 轮 §5.1）。

第 7 轮的 `QmtChannel` 留了四个 `drain_*` 出口，只有 `drain_anomalies` 被执行器取走
（`executor.py::_drain_channel_notes`）。另外三个——成交推送 `drain_messages()`、
委托状态主推 `drain_status()`、连接与持仓推送 `drain_info()`——只生产不消费：
队列是有界的，满了丢最旧的，于是"柜台说过什么"这件事就静静躺在内存里。

本模块做四件事：

1. **落盘**：每次 drain 到的推送按行追加进 `runs/live/<账户>/<YYYY-MM-DD>/channel_messages.jsonl`。
   目录与命名口径跟 `live/order.py::orders_path` 一致（同一层再开一个 `live/` 子目录，
   避免和 `runs/live/qmt_session_<id>.connect` 那份会话时间戳混在一起），
   一行 = 一条推送，字段固定为 `time / account / trade_day / kind / payload`，
   `kind` 只有 `message | info | status` 三种。append-only，不改写历史。
2. **溢出转告警**：`qmt.py` 在队列满时会吐一句"……积压到 N 条，最旧的已被丢弃"的 anomaly。
   这句话落到日志里等于没有——本模块把它认出来，转成 `ops/alerts` 的一条告警
   （key：`channel_overflow/<账户>/<队列名>`，级别 warn）。
3. **断线转告警**：`drain_info()` 里的 `disconnected` 条目转成 `channel_disconnected/<账户>`
   （error）。官方没有自动重连（U1 §1.1），断线必须浮到人的眼前，而不是等下一次报单撞出来。
4. **闸门拒绝转告警**（`gate_blocked`，规格 §2 产生点 7）：时段闸门或确认门控把报单/撤单拦下来时，
   执行器与命令行都会调它一次，转成 `gate_blocked/<账户>/submit|cancel`（error）。
   拦下来是对的，"为什么拦"不能只活在一次命令行输出里。

取向与项目里到处一样：**留痕与告警都不参与执行结果**。写盘失败、告警写不下去，
只在内存里记一句话，绝不抛出去把记账拖成失败（规格 §2 最后一条）。
真实外发不在这里管：`raise_alert` 用默认参数，是否发网络由 `config/notify.toml` 决定（默认关闭）。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from pathlib import Path

from quant import paths
from quant.ops import alerts

KINDS = ("message", "info", "status")
FILE_NAME = "channel_messages.jsonl"
# 队列名（qmt.py `_push_bounded` 的 label）→ 落盘 kind 的对应关系。
# 只用来在告警正文里说清"是哪条队列积压"，不参与任何判断。
QUEUE_KINDS = {
    "成交推送": "message",
    "柜台状态推送": "status",
    "连接与持仓推送": "info",
}
# qmt.py:_push_bounded 的原文是
#   "<队列名>积压到 <N> 条，最旧的已被丢弃——上层一直没取（drain_*），日报与对账请以同步查询结果为准"
OVERFLOW_RE = re.compile(r"^(?P<queue>.+?)积压到 (?P<max>\d+) 条，最旧的已被丢弃")

SOURCE = "execution"  # 阶段名（ops/stages.py 的 STAGES 里有 execution），驾驶舱按阶段归类


def live_runs_dir() -> Path:
    """`runs/live`：真实通道的留痕根目录（会话时间戳也在这儿）。"""
    return paths.runs_dir() / "live"


def channel_messages_path(account: str, trade_day: date | str) -> Path:
    """`runs/live/<账户>/<YYYY-MM-DD>/channel_messages.jsonl`。"""
    day = trade_day if isinstance(trade_day, str) else f"{trade_day:%Y-%m-%d}"
    return live_runs_dir() / account / day / FILE_NAME


def _payload_of(item) -> object:
    """把推送对象变成可 JSON 化的载荷。

    数据类（TradeMessage）转字典；字典原样；其余（假 xtquant 的 FakeRecord、裸 object）
    先试公开属性，实在拿不到就退化成字符串——留痕要的是"柜台说过什么"，
    序列化不了也不能把它整个丢掉。
    UNVERIFIED: 真 XtOrder/XtTrade 的字段集随版本增删（U1 §2.2），这里不做白名单，
    实测时如果发现漏了关键字段，再在这里补。
    """
    if is_dataclass(item) and not isinstance(item, type):
        return asdict(item)
    if isinstance(item, dict):
        return item
    if isinstance(item, (str, int, float, bool)) or item is None:
        return item
    out = {}
    for name in dir(item):
        if name.startswith("_") or callable(getattr(item, name, None)):
            continue
        try:
            value = getattr(item, name)
        except Exception:  # noqa: BLE001 - 探测字段失败不该毁掉整条留痕
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[name] = value
    return out or repr(item)


def _row_payload(kind: str, item) -> object:
    """按 kind 把推送整成能读、能筛的形状。

    - `message`：`TradeMessage` 的字段本来就是我们自己定的口径（client_order_id / symbol /
      side / quantity / price / timestamp），原样转字典；
    - `status`：`qmt._enqueue_status` 已经把状态码翻成状态机的名字放进 `status`，这里不重复加工；
    - `info`：队列里是 `(种类, 对象)` 二元组（`_enqueue_info`）。不拆的话整条留痕会退化成一个
      repr 字符串，日报和脚本都没法按种类筛，所以拆成 `{"type": 种类, "data": 对象}`。
    """
    if kind == "info" and isinstance(item, tuple) and len(item) == 2:
        return {"type": str(item[0]), "data": _payload_of(item[1])}
    return _payload_of(item)


def _rows_for(kind: str, account: str, day: str, moment: str, payloads) -> list[dict]:
    return [
        {
            "time": moment,
            "account": account,
            "trade_day": day,
            "kind": kind,
            "payload": _row_payload(kind, item),
        }
        for item in payloads
    ]


def append_lines(path: Path, rows: list[dict]) -> tuple[int, str]:
    """追加写。返回（写成的行数，失败说明）；失败只说明，不抛。"""
    if not rows:
        return 0, ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as exc:  # noqa: BLE001 - 留痕失败绝不影响记账与执行结果
        return 0, f"{type(exc).__name__}: {exc}"
    return len(rows), ""


def read_lines(path: Path) -> list[dict]:
    """读回留痕。文件不在就是空，坏行跳过（与 alerts 的读法一个口径）。"""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    rows: list[dict] = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        try:
            rows.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return rows


class ChannelTrace:
    """执行链路的通道留痕 + 告警接线。

    用法（executor 里，每次 drain 之前）：

    ```python
    trace = ChannelTrace(qmt_account, trade_day=day)
    trace.drain(channel)        # 三类推送各取一次并落盘，返回留痕自身的问题
    trace.report(notes)         # 认出溢出/断线转告警；返回值仍是全部疑点，行为不破
    ```

    `base_dir` 只给测试用（把落盘位置指到临时目录）；生产走 `runs/live/<账户>/<日>/`。
    `alert_path` 同理，让测试不碰项目默认的 alerts/alerts.jsonl。
    """

    def __init__(
        self,
        account: str = "",
        trade_day: date | str | None = None,
        *,
        base_dir: Path | None = None,
        clock=lambda: datetime.now(),
        alert_path: Path | None = None,
        alert_account: str | None = None,
    ) -> None:
        # account 决定落盘目录与告警 key（真实通道的资金账号，QmtChannel.account_id）；
        # 告警上给人看的账户名可以另给（执行器传的是 quant 账户名），缺省同 account。
        self.account = account
        self.alert_account = account if alert_account is None else alert_account
        self.trade_day = trade_day
        self.base_dir = base_dir
        self._clock = clock
        # 测试注入：告警写到别处，不碰项目默认的 alerts/alerts.jsonl
        self.alert_path = alert_path
        self.notes: list[str] = []
        self.written = 0
        # 自己报了几次溢出（含被 alerts 去重成 bump 的那些）：去重是 alerts 的事，
        # 这里要知道的是"上层一直没取"发生过几次，别把合并当成没发生
        self.overflow_count = 0

    # ---------------------------------------------------------------- 路径

    def path(self) -> Path:
        if self.base_dir is not None:
            return self.base_dir / FILE_NAME
        return channel_messages_path(self.account, self.trade_day or "未记交易日")

    def _moment(self) -> str:
        value = self._clock()
        if isinstance(value, datetime):
            return value.isoformat(timespec="seconds")
        return str(value)

    # ---------------------------------------------------------------- 落盘

    def _rows(self, kind: str, payloads) -> list[dict]:
        day = str(self.trade_day) if self.trade_day is not None else ""
        return _rows_for(kind, self.account, day, self._moment(), payloads)

    def write(self, kind: str, payloads) -> int:
        """一种 kind 的一批推送写成若干行。返回写成的行数（0 表示没写或写失败）。"""
        payloads = list(payloads)
        written, problem = append_lines(self.path(), self._rows(kind, payloads))
        if problem:
            # 只记一句话：留痕写不下去不是执行失败的理由
            self.notes.append(f"通道留痕没写进去（{kind}）：{problem}")
        self.written += written
        return written

    def drain(self, channel) -> list[str]:
        """把三个只生产的队列各取一次并落盘。channel 没有这些方法时什么都不做。

        顺序有意：先 status/info（柜台的原话），最后 messages——`drain_messages()` 会回调
        `on_message` 注册的监听者，把落盘放在它之前，监听者出错也不会让这批推送凭空消失。
        """
        notes: list[str] = []
        for kind, name in (("status", "drain_status"), ("info", "drain_info")):
            items = _call(channel, name)
            if items:
                self.write(kind, items)
                if kind == "info":
                    for entry in items:
                        if isinstance(entry, tuple) and str(entry[0]) == "disconnected":
                            self._alert_disconnect()
                            break
        messages = _call(channel, "drain_messages")
        if messages:
            self.write("message", messages)
        notes.extend(self.notes)
        self.notes = []
        return notes

    # ---------------------------------------------------------------- 告警

    def report(self, notes) -> list[str]:
        """把 drain_anomalies 带出的疑点分流：溢出转告警，其余原样回给调用方。

        返回值仍是"全部疑点"，所以 `ExecutionResult.anomalies` 与终端打印的行为不破。
        断线不靠这里的文字识别——`drain_info()` 里那条 `("disconnected", …)` 才是柜台的原话，
        在 `drain()` 落盘之后顺手报出来，两条路径共用同一个 key（去重由 alerts 负责）。
        """
        out: list[str] = []
        for note in notes or []:
            out.append(note)
            hit = OVERFLOW_RE.match(str(note))
            if hit:
                self._overflow(hit.group("queue").strip(), note)
        return out

    def gate_blocked(self, action: str, detail: str) -> None:
        """闸门或门控把报单/撤单拦下来了（规格 §2 产生点 7）。

        级别 error：拦下来本身是对的，但"为什么拦"必须当天浮到人的眼前——时段闸门拦的要人等到点再来，
        confirm/装配门控拦的要人去查配置和环境变量，两种处置完全不同，藏在命令行输出里等于没说。
        `action` 只有 `submit`（报单）和 `cancel`（撤单）两种，key 按它分开，别让报单的告警把撤单的
        合并掉（合并窗口 24 小时，一合并就看不出今天到底是哪一步卡住）。
        key 里的账户用**给人看的账户名**（`alert_account`，quant 侧的账户名），不用资金账号：
        命令行上的拒绝（`ops/commands_live.py`）发生在通道装配之前，那里只有账户名可写；
        两边同一个 namespace，人才不会看到两种对不上号的 key。
        """
        self._alert(
            "error",
            f"gate_blocked/{self.alert_account or self.account}/{action}",
            f"{'报单' if action == 'submit' else '撤单'}被闸门拒绝：账户 {self.alert_account}"[:200],
            body=(f"{detail}。这道闸门没有开关可以跳过（R7 的时段闸门 fail-closed）；"
                  "确认时段与配置后用 quant auto-run / quant auto-reconcile 重来一次。")[:400],
        )  # fmt: skip

    def _alert_disconnect(self) -> None:
        """通道推来说"我断了"。级别 error：断线期间柜台状态是查不清的，不只是丢消息。"""
        self._alert(
            "error",
            f"channel_disconnected/{self.account}",
            f"QMT 通道断线：账户 {self.alert_account}"[:200],
            body=(
                "收到通道的 disconnected 推送（或重连失败），报单会一直抛 Disconnected。"
                "官方没有自动重连（U1 §1.1）——确认客户端在跑之后用 quant channel-reconnect "
                f"{self.alert_account} 显式重连（四道闸门与时段闸门一道都不跳过）。"
            )[:400],
        )

    def _overflow(self, queue: str, note: str) -> None:
        key = f"channel_overflow/{self.account}/{queue}"
        kind = QUEUE_KINDS.get(queue, "")
        self.overflow_count += 1
        self._alert(
            "warn",
            key,
            f"通道推送队列积压溢出：{queue}（账户 {self.alert_account}）"[:200],
            body=(
                f"{note}。丢掉的是最旧的推送，柜台说过的话没能留痕"
                + (f"（落盘 kind={kind}）" if kind else "")
                + "；记账仍以同步查询为准，请检查盯盘进程有没有停摆。"
            )[:400],
        )

    def _alert(self, level: str, key: str, title: str, body: str = "") -> None:
        """产生告警。写不出去只记一句话，绝不影响记账与执行结果（规格 §2 最后一条）。"""
        try:
            alerts.raise_alert(
                level,
                SOURCE,
                key,
                title,
                body=body,
                account=self.alert_account,
                path=self.alert_path,
                now=self._clock(),
            )
        except Exception as exc:  # noqa: BLE001
            self.notes.append(f"告警没写进去（{key}）：{type(exc).__name__}: {exc}")


def _call(channel, name):
    """有这个方法就调，没有就当这个通道不需要留痕（SimChannel 就没这几个 drain）。

    出错只记进模块级的问题列表（排查用），绝不把异常传到执行链路上去。
    取回来的东西只按 kind 整形成能筛的形状（见 `_row_payload`），字段一个都不解读——
    UNVERIFIED: 真柜台的推送对象字段随版本增删（U1 §2.2），真字段要等 U1 实测再补。
    """
    fn = getattr(channel, name, None)
    if fn is None:
        return None
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - 取推送失败不能把执行链路打断
        trace_failures.append(f"{name}：{type(exc).__name__}: {exc}")
        return None


# 留痕/告警接线自己遇到的问题。测试与排查用它确认"没吞掉"，不参与任何业务判断。
trace_failures: list[str] = []
