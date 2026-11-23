"""数据人工裁决。

数据有问题但无法自动修复时，需要人工介入：
- 行情数据明显异常（如价格跳变 50%）
- 数据源缺失且无法从其他源补齐
- 基金净值与 IOPV 偏差过大

裁决记录存入 data/adjudications.jsonl，可撤销（不删除，标记 superseded）。
重放时使用裁决值而非原始值。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from quant import paths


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


def read_adjudications() -> list[Adjudication]:
    """读取全部裁决记录。"""
    target = adjudications_path()
    if not target.exists():
        return []
    records = []
    for line in target.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(Adjudication(**json.loads(line)))
    return records


def write_adjudication(adj: Adjudication) -> Path:
    """追加一条裁决记录。"""
    target = adjudications_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(adj), ensure_ascii=False) + "\n")
    return target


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
    # 检查是否已有有效裁决
    existing = get_active_adjudication(f"{trade_date:%Y-%m-%d}", symbol, field)
    if existing is not None:
        # 撤销旧裁决
        revoke(trade_date, symbol, field, f"被新裁决取代：{reason}")

    adj = Adjudication(
        date=f"{trade_date:%Y-%m-%d}",
        symbol=symbol,
        field=field,
        value=value,
        reason=reason,
        adjudicated_at=datetime.now().isoformat(timespec="seconds"),
        adjudicated_by=adjudicated_by,
    )
    write_adjudication(adj)
    return adj


def revoke(trade_date: date, symbol: str, field: str, reason: str) -> bool:
    """撤销一条裁决（标记 superseded，不删除）。"""
    date_str = f"{trade_date:%Y-%m-%d}"
    target_path = adjudications_path()
    if not target_path.exists():
        return False

    records = []
    revoked = False
    for line in target_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if (
            record["date"] == date_str
            and record["symbol"] == symbol
            and record["field"] == field
            and record["superseded"] is None
        ):
            record["superseded"] = datetime.now().isoformat(timespec="seconds")
            record["revoke_reason"] = reason
            revoked = True
        records.append(record)

    if revoked:
        with open(target_path, "w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return revoked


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
