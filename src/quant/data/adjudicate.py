"""数据人工裁决。

数据有问题但无法自动修复时，需要人工介入：
- 行情数据明显异常（如价格跳变 50%）
- 数据源缺失且无法从其他源补齐
- 基金净值与 IOPV 偏差过大

裁决记录存入 data/adjudications.jsonl，可撤销（不删除，标记 superseded）。
重放时使用裁决值而非原始值。

第 9 轮 §8 把三件事对齐到 `overrides.py` 的口径（`validate.py` 会读这个文件，所以它在读取路径上）：

- 半行/写坏报 `AdjudicationError`（`ValueError` 子类）并说清"哪个文件第几行、能怎么改"，
  不再把裸 `JSONDecodeError` 抛到命令外面；
- 改写整个文件时用临时文件 + `os.replace`，不再 `open(target, "w")` 就地清空——写一半时断电
  会把留痕本身弄成半截；
- "标记旧行为被取代"与"追加新行"合成一次原子重写，中途失败要么两步都成、要么文件一个字不变。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from quant import paths


class AdjudicationError(ValueError):
    """裁决文件读不出来（半行、被外部程序改坏）。"""


@dataclass
class Adjudication:
    """一条裁决记录。"""

    date: str  # YYYY-MM-DD
    symbol: str
    field: str  # open, high, low, close, volume, amount
    value: float
    reason: str
    adjudicated_at: str  # ISO format
    adjudicated_by: str
    superseded: str | None = None  # 被哪条裁决取代（ISO timestamp）
    revoke_reason: str | None = None  # 撤销理由

    @property
    def key(self) -> str:
        return f"{self.date}/{self.symbol}/{self.field}"


def adjudications_path() -> Path:
    return paths.data_dir() / "adjudications.jsonl"


def _parse_line(raw: str, number: int, target: Path) -> dict:
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise AdjudicationError(
            f"{target} 第 {number} 行读不出来：{exc}。这个文件是一行一条 JSON，"
            "出现半行说明被截断或手工改过——把那一行补全或删掉再跑（删掉只影响这一条裁决）"
        ) from exc


def _load_lines() -> list[dict]:
    target = adjudications_path()
    if not target.exists():
        return []
    return [
        _parse_line(line, number, target)
        for number, line in enumerate(
            target.read_text(encoding="utf-8").splitlines(), start=1
        )  # fmt: skip
        if line.strip()
    ]


def _atomic_write(records: list[dict]) -> None:
    """临时文件写完并 fsync，再原子替换（不在原文件上就地清空重写）。"""
    target = adjudications_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".jsonl.part")
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
    with open(partial, "w", encoding="utf-8") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, target)


def read_adjudications() -> list[Adjudication]:
    """读取全部裁决记录。"""
    return [Adjudication(**record) for record in _load_lines()]


def _rewrite(date_str: str, symbol: str, field: str, reason: str, new_record: dict | None) -> bool:
    """一次原子重写里做完"标记同 key 旧行为被取代"与"追加新行"。

    返回是否有旧行被标记。原来 `adjudicate()` 先 `revoke()` 再追加，中间失败就等于把这条裁决
    删掉了（第 9 轮 §8 在 `overrides.py` 上发现的是同一个形状，两边一起改）。
    """
    records = _load_lines()
    hit = False
    now = datetime.now().isoformat(timespec="seconds")
    for record in records:
        same = (
            record["date"] == date_str
            and record["symbol"] == symbol
            and record["field"] == field
            and record["superseded"] is None
        )
        if same:
            record["superseded"] = now
            record["revoke_reason"] = reason
            hit = True
    if new_record is not None:
        records.append(new_record)
    if hit or new_record is not None:
        _atomic_write(records)
    return hit


def write_adjudication(adj: Adjudication) -> Path:
    """追加一条裁决记录（不动已有行；整份原子重写，不留半行）。"""
    _atomic_write([*_load_lines(), asdict(adj)])
    return adjudications_path()


def get_active_adjudication(date_str: str, symbol: str, field: str) -> Adjudication | None:
    """获取某条有效的裁决（未被撤销的）。"""
    for adj in reversed(read_adjudications()):
        if adj.date == date_str and adj.symbol == symbol and adj.field == field:
            if adj.superseded is None:
                return adj
    return None


def adjudicate(
    trade_date: date,
    symbol: str,
    field: str,
    value: float,
    reason: str,
    adjudicated_by: str = "user",
) -> Adjudication:
    """设置一条裁决。"""
    adj = Adjudication(
        date=f"{trade_date:%Y-%m-%d}",
        symbol=symbol,
        field=field,
        value=value,
        reason=reason,
        adjudicated_at=datetime.now().isoformat(timespec="seconds"),
        adjudicated_by=adjudicated_by,
    )
    # 旧裁决的取代标记与新行在同一次原子重写里完成：中途失败不会把这条裁决弄丢
    _rewrite(adj.date, adj.symbol, adj.field, f"被新裁决取代：{reason}", asdict(adj))
    return adj


def revoke(trade_date: date, symbol: str, field: str, reason: str) -> bool:
    """撤销一条裁决（标记 superseded，不删除）。"""
    return _rewrite(f"{trade_date:%Y-%m-%d}", symbol, field, reason, None)


def apply_adjudications(frame: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """将裁决应用到数据帧上。

    frame 必须有 date 列和对应的字段列。
    """
    result = frame.copy()
    for _, row in result.iterrows():
        date_str = f"{pd.Timestamp(row['date']):%Y-%m-%d}"
        for field in ["open", "high", "low", "close", "volume", "amount"]:
            if field not in result.columns:
                continue
            adj = get_active_adjudication(date_str, symbol, field)
            if adj is not None:
                result.loc[row.name, field] = adj.value
    return result


def list_adjudications(
    symbol: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    active_only: bool = False,
) -> list[Adjudication]:
    """列出裁决记录，可按条件过滤。"""
    records = read_adjudications()

    if symbol is not None:
        records = [r for r in records if r.symbol == symbol]
    if start_date is not None:
        records = [r for r in records if r.date >= f"{start_date:%Y-%m-%d}"]
    if end_date is not None:
        records = [r for r in records if r.date <= f"{end_date:%Y-%m-%d}"]
    if active_only:
        records = [r for r in records if r.superseded is None]

    return records


def adjudications_summary() -> str:
    """生成裁决记录摘要。"""
    records = read_adjudications()
    if not records:
        return "没有裁决记录"

    active = [r for r in records if r.superseded is None]
    revoked = [r for r in records if r.superseded is not None]

    lines = [
        f"裁决记录：共 {len(records)} 条",
        f"  有效：{len(active)} 条",
        f"  已撤销：{len(revoked)} 条",
    ]

    if active:
        lines.append("有效裁决：")
        for r in active[-10:]:  # 只显示最近 10 条
            lines.append(f"  {r.key} = {r.value}（{r.reason[:50]}）")

    return "\n".join(lines)
