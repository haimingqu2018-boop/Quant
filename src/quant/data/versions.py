"""数据版本清单。

每次运行时记录使用的数据版本，便于复现和审计。

格式：logs/data_versions.jsonl
{
  "run_at": "2026-11-23T18:30:00",
  "run_id": "20261123-183000",
  "data_versions": {
    "510300.SH": {
      "source": "tdx",
      "last_updated": "2026-11-23T16:00:00",
      "date_range": ["2014-01-02", "2026-11-23"],
      "row_count": 3245,
      "checksum": "sha256:abc123..."
    }
  },
  "calendar_version": "2026-11-01",
  "adjudications_used": ["2026-10-15/510300.SH/close"]
}
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd

from quant import paths
from quant.data import store


@dataclass
class DataVersion:
    """某个证券的数据版本信息。"""

    symbol: str
    source: str
    last_updated: str | None  # ISO format
    date_range: list[str]  # [start, end]
    row_count: int
    checksum: str  # sha256 of data


@dataclass
class RunDataVersions:
    """一次运行的数据版本清单。"""

    run_at: str  # ISO format
    run_id: str
    data_versions: dict[str, DataVersion]
    calendar_version: str | None
    adjudications_used: list[str]  # 使用的裁决记录 key 列表


def versions_path() -> Path:
    return paths.logs_dir() / "data_versions.jsonl"


def compute_checksum(data: pd.DataFrame) -> str:
    """计算数据帧的校验和。"""
    # 将数据转为字节流并计算 SHA256
    content = data.to_csv(index=False).encode("utf-8")
    return f"sha256:{hashlib.sha256(content).hexdigest()[:16]}"


def get_data_version(symbol: str, source: str) -> DataVersion | None:
    """获取某个证券的数据版本信息。"""
    try:
        data = store.read_daily(symbol, source)
        if data is None or data.empty:
            return None

        # 简化版：不使用 last_update_time
        last_updated = None
        date_range = [
            f"{data['date'].min():%Y-%m-%d}",
            f"{data['date'].max():%Y-%m-%d}",
        ]

        return DataVersion(
            symbol=symbol,
            source=source,
            last_updated=last_updated,
            date_range=date_range,
            row_count=len(data),
            checksum=compute_checksum(data),
        )
    except Exception:
        return None


def record_run(
    symbols: list[str],
    source: str = "tdx",
    adjudications_used: list[str] | None = None,
) -> RunDataVersions:
    """记录一次运行的数据版本。"""
    run_at = datetime.now()
    run_id = run_at.strftime("%Y%m%d-%H%M%S")

    data_versions = {}
    for symbol in symbols:
        version = get_data_version(symbol, source)
        if version is not None:
            data_versions[symbol] = version

    # 日历版本
    from quant.data import calendar

    cal_path = calendar.calendar_path()
    # 这里原来写的是 `f"{st_mtime:%Y-%m-%d}"`：st_mtime 是 float，float 不接受日期格式串，
    # 一调用就 ValueError。而调用方（`daily.run_daily`）把它包在 `except Exception: pass` 里，
    # 于是"数据版本清单"这个功能从写下那天起就没成功记过一次，也没有任何地方报出来。
    # 第 9 轮的独立参考实现撞上的，记进 review\R9_fault_matrix.md。
    stat = cal_path.stat() if cal_path.exists() else None
    calendar_version = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d") if stat else None

    run_versions = RunDataVersions(
        run_at=run_at.isoformat(timespec="seconds"),
        run_id=run_id,
        data_versions=data_versions,
        calendar_version=calendar_version,
        adjudications_used=adjudications_used or [],
    )

    # 写入文件
    target = versions_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a", encoding="utf-8") as f:
        record = {
            "run_at": run_versions.run_at,
            "run_id": run_versions.run_id,
            "data_versions": {k: asdict(v) for k, v in run_versions.data_versions.items()},
            "calendar_version": run_versions.calendar_version,
            "adjudications_used": run_versions.adjudications_used,
        }
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

    return run_versions


def read_versions(run_id: str | None = None) -> RunDataVersions | list[RunDataVersions] | None:
    """读取数据版本记录。

    run_id 为 None 时返回全部记录，否则返回指定 run_id 的记录。
    """
    target = versions_path()
    if not target.exists():
        return [] if run_id is None else None

    records = []
    for line in target.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        data = json.loads(line)
        data_versions = {k: DataVersion(**v) for k, v in data.get("data_versions", {}).items()}
        record = RunDataVersions(
            run_at=data["run_at"],
            run_id=data["run_id"],
            data_versions=data_versions,
            calendar_version=data.get("calendar_version"),
            adjudications_used=data.get("adjudications_used", []),
        )
        records.append(record)

    if run_id is not None:
        for r in records:
            if r.run_id == run_id:
                return r
        return None

    return records


def latest_version() -> RunDataVersions | None:
    """获取最近一次运行的数据版本。"""
    records = read_versions()
    if not records:
        return None
    return records[-1]


def versions_summary(run_id: str | None = None) -> str:
    """生成数据版本摘要。"""
    if run_id is not None:
        record = read_versions(run_id)
        if record is None:
            return f"找不到运行 {run_id} 的数据版本记录"
        records = [record]
    else:
        records = read_versions()
        if not records:
            return "没有数据版本记录"
        records = records[-5:]  # 只显示最近 5 次

    lines = ["数据版本记录："]
    for r in records:
        lines.append(f"  运行 {r.run_id}（{r.run_at}）")
        lines.append(f"    证券数：{len(r.data_versions)}")
        if r.calendar_version:
            lines.append(f"    日历版本：{r.calendar_version}")
        if r.adjudications_used:
            lines.append(f"    使用裁决：{len(r.adjudications_used)} 条")

    return "\n".join(lines)


def check_data_consistency(
    current: RunDataVersions,
    reference: RunDataVersions,
) -> list[str]:
    """检查两次运行的数据一致性。

    返回不一致的证券列表。
    """
    issues = []
    for symbol, version in current.data_versions.items():
        if symbol not in reference.data_versions:
            issues.append(f"{symbol}: 新证券，之前没有数据")
            continue

        ref_version = reference.data_versions[symbol]
        if version.checksum != ref_version.checksum:
            issues.append(
                f"{symbol}: 数据变化（行数 {ref_version.row_count} → {version.row_count}）"
            )
        if version.row_count < ref_version.row_count:
            issues.append(f"{symbol}: 数据减少（{ref_version.row_count} → {version.row_count}）")

    return issues
