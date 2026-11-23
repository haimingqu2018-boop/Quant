"""告警：本地留痕、去重、可确认，可选外发。

存储 `alerts/alerts.jsonl`，**只追加**：新告警写一行 `new`，重复写一行 `bump`，确认写一行 `ack`，
读的时候按顺序折叠出"当前状态"。这样任何一次告警的产生时间、重复次数、确认时间都还在文件里，
不会因为"确认了就消失"丢掉线索，也不会像就地改字段那样被后一次覆盖前一次。

去重规则（写死的，规格 §2）：同 `key` 在 24 小时内不新增行，只把 `count += 1`、`last_at` 更新；
窗口从这条告警**第一次报出**的时刻算——从最近一次算的话，一个每天响一次的老问题会永远并进同一条、
再也不会浮出来。跨 24 小时视为新问题再报一条。已经被确认过的 `key` 再响时**另起一条新告警**——
否则老问题复发会落在"已确认"里看不见。

`key` 由各产生点显式给出（例如 `validate_error/510300.SH/2026-11-23`、`replay_mismatch/paper1`、
`fills_missing/live1/2026-11-20`），**不许用整条中文正文当 key**：正文会改措辞，key 要稳定。

外发在 `ops/notify.py`：默认关闭，关闭时零网络调用。发送失败不影响这里的落盘，也不影响每日流程退出码。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from quant import paths
from quant.ops import notify

LEVELS = ("info", "warn", "error")
OPS = ("new", "bump", "ack")
DEDUP_WINDOW = timedelta(hours=24)
_LEVEL_RANK = {"error": 0, "warn": 1, "info": 2}


class AlertError(ValueError):
    pass


@dataclass
class Alert:
    id: str
    at: str  # 第一次产生（ISO 秒）
    level: str
    source: str  # 阶段名或命令名
    account: str
    key: str
    title: str
    body: str
    acked_at: str | None = None
    ack_reason: str = ""
    count: int = 1
    first_at: str = ""
    last_at: str = ""
    notified: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        self.first_at = self.first_at or self.at
        self.last_at = self.last_at or self.at

    @property
    def acked(self) -> bool:
        return self.acked_at is not None

    @property
    def is_error(self) -> bool:
        return self.level == "error"

    def to_line(self, op: str = "new") -> dict:
        if op == "new":
            row = asdict(self)
            row["op"] = "new"
            return row
        if op == "bump":
            return {"op": "bump", "id": self.id, "at": self.last_at}
        if op == "ack":
            return {"op": "ack", "id": self.id, "at": self.acked_at, "reason": self.ack_reason}
        raise AlertError(f"不认识的告警操作：{op}")


def alerts_path() -> Path:
    return paths.alerts_dir() / "alerts.jsonl"


def _parse(value: str | datetime | None) -> datetime:
    if value is None:
        return datetime.now()
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    return datetime.fromisoformat(value)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _append(line: dict, path: Path | None) -> Path:
    target = path or alerts_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    return target


def read_lines(path: Path | None = None) -> list[dict]:
    target = path or alerts_path()
    if not target.exists():
        return []
    rows = []
    for raw in target.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            rows.append(json.loads(raw))
        except json.JSONDecodeError:
            # 半行（并发写坏、磁盘满）：跳过坏行而不是让整条命令崩掉，
            # 但要把坏行数量交给调用方——读的时候有痕迹，不静默
            rows.append({"op": "broken"})
    return rows


def fold(lines: list[dict]) -> tuple[list[Alert], int]:
    """把操作流折叠成当前状态。返回（告警列表按 last_at 从新到旧，坏行数）。"""
    by_id: dict[str, Alert] = {}
    broken = 0
    for row in lines:
        op = row.get("op")
        if op == "new":
            data = {k: v for k, v in row.items() if k != "op"}
            data.pop("notified", None)
            try:
                alert = Alert(**data)
            except TypeError:
                # 字段对不上（schema 改过或行被写坏）：算坏行，不猜着补默认值
                broken += 1
                continue
            by_id[alert.id] = alert
        elif op == "bump":
            alert = by_id.get(row.get("id"))
            if alert is None:
                broken += 1
                continue
            alert.count += 1
            alert.last_at = row.get("at") or alert.last_at
        elif op == "ack":
            alert = by_id.get(row.get("id"))
            if alert is None:
                broken += 1
                continue
            alert.acked_at = row.get("at")
            alert.ack_reason = row.get("reason") or ""
        else:
            broken += 1
    ordered = sorted(
        by_id.values(),
        key=lambda a: (a.last_at, a.id),
        reverse=True,
    )
    return ordered, broken


def read_state(path: Path | None = None) -> tuple[list[Alert], int]:
    return fold(read_lines(path))


def raise_alert(
    level: str,
    source: str,
    key: str,
    title: str,
    body: str = "",
    account: str = "",
    *,
    path: Path | None = None,
    now: datetime | str | None = None,
    deliver: bool = True,
    notify_config: notify.NotifyConfig | None = None,
    sender=None,
) -> tuple[Alert, bool]:
    """产生一条告警。返回（当前状态的那条告警，是不是被去重吸收了）。

    被吸收时不新增 `new` 行，只追加一行 `bump`：`count += 1`、`last_at` 更新。
    """
    if level not in LEVELS:
        raise AlertError(f"不认识的告警级别：{level}（可用：{'、'.join(LEVELS)}）")
    if not key.strip():
        raise AlertError("告警必须有稳定的 key（例如 replay_mismatch/paper1），不能用正文当 key")
    moment = _parse(now)
    existing, _ = read_state(path)
    target = None
    for alert in existing:
        if alert.key != key or alert.acked:
            continue
        # 窗口从这条告警**第一次报出**的时刻算：24 小时内累计次数，跨窗就另起一条新的。
        # 从 last_at 算的话，一个每天响一次的老问题会永远并进同一条、再也不会浮出来。
        if _parse(alert.at) + DEDUP_WINDOW > moment:
            target = alert
            break
    if target is not None:
        target.count += 1
        target.last_at = _iso(moment)
        _append(target.to_line("bump"), path)
        return target, True
    alert = Alert(
        id=f"a{moment:%Y%m%d}-{uuid.uuid4().hex[:8]}",
        at=_iso(moment),
        level=level,
        source=source,
        account=account,
        key=key,
        title=title,
        body=body,
    )
    if deliver:
        # 配置永远从 config/notify.toml 取（跟随 QUANT_HOME），与告警文件写在哪儿无关
        alert.notified = notify.deliver(alert, config=notify_config, sender=sender)
    _append(alert.to_line("new"), path)
    return alert, False


def list_alerts(
    *,
    unacked_only: bool = True,
    since: datetime | str | None = None,
    level: str | None = None,
    account: str | None = None,
    path: Path | None = None,
) -> list[Alert]:
    alerts, _ = read_state(path)
    out = []
    start = _parse(since) if since is not None else None
    for alert in alerts:
        if unacked_only and alert.acked:
            continue
        if level is not None and alert.level != level:
            continue
        if account is not None and alert.account != account:
            continue
        if start is not None and _parse(alert.last_at) < start:
            continue
        out.append(alert)
    # 按 level（error 在前）与时间（新的在前）排序
    out.sort(key=lambda a: (_LEVEL_RANK.get(a.level, len(_LEVEL_RANK)), _neg_time(a.last_at)))
    return out


def _neg_time(value: str) -> float:
    """用于"时间新的排前面"的排序键。坏时间串排在最后而不是把排序炸掉。"""
    try:
        return -_parse(value).timestamp()
    except (ValueError, TypeError):
        return float("inf")


def ack(
    alert_id: str,
    reason: str = "",
    *,
    path: Path | None = None,
    now: datetime | str | None = None,
) -> Alert | None:
    """确认一条告警。找不到就返回 None，不报错——CLI 负责给出"这条已经确认过了"的说明。"""
    alerts, _ = read_state(path)
    target = next((a for a in alerts if a.id == alert_id), None)
    if target is None:
        return None
    if target.acked:
        return target
    moment = _parse(now)
    target.acked_at = _iso(moment)
    target.ack_reason = reason
    _append(target.to_line("ack"), path)
    return target


def counts(*, unacked_only: bool = True, path: Path | None = None) -> dict[str, int]:
    result = {"error": 0, "warn": 0, "info": 0, "total": 0}
    for alert in list_alerts(unacked_only=unacked_only, path=path):
        result[alert.level] += 1
        result["total"] += 1
    result["events"] = len(read_lines(path))
    return result


def summary_text(*, path: Path | None = None) -> str:
    """`run-daily` 末尾的一行摘要。"""
    unacked = list_alerts(path=path)
    stats = counts(path=path)
    if not unacked:
        # 「从来没响过」和「响过但都确认了」是两件事，后者说明这段时间确实出过问题
        if counts(unacked_only=False, path=path)["total"]:
            return "告警：未确认 0 条（此前响过，已全部确认）"
        return "告警：没有"
    error, warn = stats["error"], stats["warn"]
    newest = unacked[0]
    return (
        f"告警：未确认 {stats['total']} 条（error {error}、warn {warn}、info {stats['info']}）；"
        f"最新一条 [{newest.level}] {newest.title}（{newest.last_at}，重复 {newest.count} 次，"
        f"key：{newest.key}）"
    )


def render(alerts: list[Alert], broken: int = 0, path: Path | None = None) -> list[str]:
    lines = []
    for alert in alerts:
        mark = "已确认" if alert.acked else "未确认"
        lines.append(
            f"{alert.id} [{alert.level}] {mark} {alert.title}"
            f"（{alert.source}｜key：{alert.key}｜首报 {alert.first_at}｜最近 {alert.last_at}"
            f"｜{alert.count} 次）"
            + (f"｜账户 {alert.account}" if alert.account else "")
            + (f"｜确认于 {alert.acked_at}：{alert.ack_reason}" if alert.acked else "")
        )
        if alert.body:
            lines.append(f"    {alert.body}")
    if broken:
        # 坏行说的是"哪一份文件"读不出来：调用方给的 path 必须跟着走，
        # 不然测试临时目录里折叠出的坏行会把项目根目录的真实路径报上去
        lines.append(
            f"（有 {broken} 行读不出来，已跳过——文件可能被截断，请检查 {path or alerts_path()}）"
        )
    return lines
