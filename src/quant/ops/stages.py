"""分阶段记录：把"做了且没问题 / 做了但要人处理 / 按设定没做"分开写清楚。

第 8 轮的第一条交付物。为什么要三态：升级前 `logs/runs.jsonl` 只有一行汇总（哪天、各账户
advanced/halted/skipped、退出码），"环节按开关没做"和"环节做了但出问题"在事后看不出来——
这正是"关掉一个环节几天后回来查"最容易骗过自己的地方。

落盘位置 `runs/daily/<YYYYMMDD_HHMMSS>.json`，一次运行一份，追加不覆盖；同一秒内撞名时加 `_2`、`_3`。
每记一个阶段就重写一次文件（临时文件 + `os.replace` 原子替换），所以流程在中间崩掉时
**已经记下的阶段还在**。`quant daily-log` 和驾驶舱读这里，不读 `logs/daily/run_*.log` 那种纯文本。

`logs/runs.jsonl` 那一条汇总里追加同一份 `stages` 数组（旧字段一个不动），两处内容一致。

阶段名固定为 STAGES，与 `config/control.toml` 的 `stages.*` 对应：
`fetch / signal / execution / advance / report` 五项有开关；
`validate` 不是开关（第 1 轮评审定的：数据校验保护的就是重放一致性，不能关），
`verify`（回放核对）和 `alerts`（告警出口）也不是开关，但同样要报状态。
不在表里的名字一律拒绝——阶段集合不许自己发明。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from quant import paths

STATUSES = ("ok", "attention", "not_run")
STAGES = ("fetch", "validate", "verify", "signal", "execution", "advance", "report", "alerts")
SWITCH_STAGES = ("fetch", "signal", "execution", "advance", "report")

STATUS_TEXT = {"ok": "正常", "attention": "要处理", "not_run": "没做"}


class StageError(ValueError):
    """阶段名或状态不在允许的集合里。"""


def _now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


@dataclass
class StageRecord:
    """一条 = 一个阶段。`account` 为空表示这一步是全局的（数据、告警）。"""

    name: str
    status: str
    seconds: float = 0.0
    counts: dict[str, Any] = None  # type: ignore[assignment]
    reason: str = ""
    account: str = ""

    def __post_init__(self) -> None:
        self.counts = {} if self.counts is None else dict(self.counts)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "status": self.status,
            "seconds": round(float(self.seconds), 3),
            "counts": self.counts,
            "reason": self.reason,
            "account": self.account,
        }


class StagesLog:
    """一次运行的阶段记录。`root=None` 时只在内存里累积，不落盘（供库调用和测试用）。"""

    def __init__(
        self,
        command: str = "run-daily",
        day: date | str | None = None,
        root: Path | None = ...,  # type: ignore[assignment]
        stamp: str | None = None,
    ) -> None:
        self.command = command
        self.day = str(day) if day is not None else ""
        self.started_at = datetime.now().isoformat(timespec="seconds")
        self.records: list[StageRecord] = []
        self.accounts: list[dict] = []
        self.exit: int | None = None
        self.finished_at: str | None = None
        self._t0 = time.perf_counter()
        # root 用 ... 作默认值：传 None 表示"不落盘"，不传才是默认目录
        self.root = paths.runs_dir() / "daily" if root is ... else root
        self.path = None
        if self.root is not None:
            self.path = _run_path(self.root, stamp or _now_stamp())
            # 立刻占位写一次：_run_path 只看文件在不在，不写的话同一秒起的第二次运行
            # 会算出同一个名字，后一份把前一份覆盖掉（一天跑两次是常事）
            self._flush()

    # ---------- 记录 ----------

    def add(
        self,
        name: str,
        status: str,
        *,
        account: str = "",
        counts: dict | None = None,
        reason: str = "",
        started: float | None = None,
        seconds: float | None = None,
        flush: bool = True,
    ) -> StageRecord:
        if name not in STAGES:
            raise StageError(f"不认识的阶段：{name}（可用：{'、'.join(STAGES)}）")
        if status not in STATUSES:
            raise StageError(f"不认识的阶段状态：{status}（可用：{'、'.join(STATUSES)}）")
        if seconds is None:
            seconds = (time.perf_counter() - started) if started is not None else 0.0
        record = StageRecord(
            name=name,
            status=status,
            seconds=seconds,
            counts=counts or {},
            reason=reason,
            account=account,
        )
        self.records.append(record)
        if flush and self.path is not None:
            self._flush()
        return record

    def clock(self) -> float:
        """给调用方取起点用：`t0 = log.clock()` …… `log.add(..., started=t0)`。"""
        return time.perf_counter()

    def set_accounts(self, summary: list[dict]) -> None:
        self.accounts = list(summary)
        if self.path is not None:
            self._flush()

    def finish(self, exit_code: int | None = None) -> dict:
        self.exit = exit_code
        self.finished_at = datetime.now().isoformat(timespec="seconds")
        if self.path is not None:
            self._flush()
        return self.payload()

    # ---------- 落盘与读取 ----------

    def payload(self) -> dict:
        return {
            "command": self.command,
            "date": self.day,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "exit": self.exit,
            "stages": [r.to_dict() for r in self.records],
            "accounts": self.accounts,
        }

    def _flush(self) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self.payload(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        os.replace(tmp, self.path)

    def text_lines(self) -> list[str]:
        """给人看的几行：阶段 状态 用时 原因。"""
        out = []
        for r in self.records:
            who = f"[{r.account}] " if r.account else ""
            extra = " ".join(f"{k}={v}" for k, v in r.counts.items())
            out.append(
                f"{who}{r.name} {STATUS_TEXT[r.status]}"
                f"（{r.seconds:.2f}s）"
                + (f" {extra}" if extra else "")
                + (f"：{r.reason}" if r.reason else "")
            )
        return out


def _run_path(root: Path, stamp: str) -> Path:
    target = root / f"{stamp}.json"
    n = 1
    while target.exists():
        n += 1
        target = root / f"{stamp}_{n}.json"
    return target


def read_run(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def all_runs(root: Path | None = None) -> list[Path]:
    base = paths.runs_dir() / "daily" if root is None else root
    if not base.exists():
        return []
    return sorted(base.glob("*.json"))


def runs_for_day(day: date | str, root: Path | None = None) -> list[Path]:
    """某天的一次或多次运行，按时间从早到晚。文件名时间戳排序即为运行顺序。"""
    want = str(day)
    return [p for p in all_runs(root) if read_run(p).get("date") == want]


def latest_run(root: Path | None = None) -> Path | None:
    runs = all_runs(root)
    return runs[-1] if runs else None


def summarize(path: Path) -> list[str]:
    """把一份运行记录渲染成文本行，供 `quant daily-log` 与盘前脚本复用。"""
    payload = read_run(path)
    head = (
        f"{payload.get('date') or '-'} {payload.get('command')} "
        f"开始 {payload.get('started_at')} 退出码 {payload.get('exit')}"
    )
    lines = [head]
    for record in payload.get("stages", []):
        status = STATUS_TEXT.get(record.get("status"), record.get("status"))
        who = f"[{record['account']}] " if record.get("account") else ""
        extra = " ".join(f"{k}={v}" for k, v in (record.get("counts") or {}).items())
        lines.append(
            f"  {who}{record.get('name')} {status}（{record.get('seconds', 0):.2f}s）"
            + (f" {extra}" if extra else "")
            + (f"：{record.get('reason')}" if record.get("reason") else "")
        )
    return lines


def order_for_display(records: list[dict]) -> list[dict]:
    """退出码非 0 的那次运行里，attention / not_run 排在前面（规格 §1）。"""
    rank = {"attention": 0, "not_run": 1, "ok": 2}
    return sorted(records, key=lambda r: (rank.get(r.get("status"), 3), str(r.get("account"))))
