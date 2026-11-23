"""多重推断需要的是一张「交易日 × 试验」的每期收益矩阵，而 `trials.jsonl` 只留下汇总指标。

这个模块负责把矩阵落盘、对齐、读回来：

- 落盘位置：`research/grid_returns_<标签>.parquet`，索引是交易日（DatetimeIndex），列是配置的规范化键。
- 元数据：`research/grid_returns_<标签>.meta.json`，记下时段、代码版本、标的池、每列对应的参数。
  推断结果能不能复现，取决于这三样对不对得上，所以它们跟数据放在一起而不是散在报告里。
- 对齐规则：**列与列的日期必须完全一致，缺一行就报错**。不自动 reindex 填 0——把「那天没数据」写成
  「那天收益为 0」会低估波动、抬高夏普，而且这种替换在矩阵里看不出来。真要对齐请回到上游补数据。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from quant import paths
from quant.research import protocol as rp

PREFIX = "grid_returns_"
SUFFIX = ".parquet"


class GridError(ValueError):
    """矩阵本身不成立：列之间日期不一致、没有列、文件不存在。"""


def research_dir() -> Path:
    return paths.project_root() / "research"


def grid_path(label: str) -> Path:
    return research_dir() / f"{PREFIX}{label}{SUFFIX}"


def meta_path(label: str) -> Path:
    return research_dir() / f"{PREFIX}{label}.meta.json"


def list_grids() -> list[str]:
    """已有的网格标签，按时间倒序（新的在前）。"""
    found = sorted(
        (p for p in research_dir().glob(f"{PREFIX}*{SUFFIX}") if not p.name.startswith(".")),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return [p.name[len(PREFIX) : -len(SUFFIX)] for p in found]


def key_of(params: dict) -> str:
    """把一份参数写成一个列名：写法不同、意思相同的参数得到同一个键。

    用 `strategies.normalise` 之后的参数（频率、多重lookback 的顺序都已归一），
    这里只负责把它变成可读、可排序、可反解析的字符串。
    """
    parts = []
    for name in sorted(params):
        value = params[name]
        if isinstance(value, (list, tuple)):
            value = ",".join(str(v) for v in value)
        elif isinstance(value, dict):
            value = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
        parts.append(f"{name}={value}")
    return "/".join(parts)


def params_of(key: str) -> dict:
    """列名还原成参数（数字还原成数字，逗号分隔还原成列表，JSON 对象还原成字典）。只用于展示与追溯。"""
    out: dict = {}
    for part in key.split("/"):
        if not part or "=" not in part:
            continue
        name, raw = part.split("=", 1)
        if raw.startswith("{"):
            out[name] = json.loads(raw)
        elif "," in raw:
            out[name] = [_number(v) for v in raw.split(",")]
        else:
            out[name] = _number(raw)
    return out


def _number(text: str):
    """把字符串还原成 Python 值：布尔值、数字、或原样返回。"""
    # 先处理布尔值
    if text.lower() == "true":
        return True
    if text.lower() == "false":
        return False
    # 再尝试数字
    for cast in (int, float):
        try:
            return cast(text)
        except ValueError:
            continue
    return text


def _values_equal(a, b) -> bool:
    """比较两个值是否相等，类型不同则不等（防止 20 与 20.0 静默混同）。"""
    if type(a) is not type(b):
        return False
    return a == b


def daily_returns(nav: pd.Series) -> pd.Series:
    """净值序列 → 每期简单收益率。起点那一行（还没有收益的一天）丢掉。"""
    returns = nav.astype(float).pct_change(fill_method=None)
    returns = returns.iloc[1:]
    if returns.isna().any():
        bad = [f"{d:%Y-%m-%d}" for d in returns.index[returns.isna()]]
        raise GridError(f"净值算不出收益，缺失的日期：{bad[:5]}")
    return returns


def save(label: str, columns: dict[str, pd.Series], *, params: dict[str, dict] | None = None,
         span: tuple | None = None, note: str = "") -> Path:  # fmt: skip
    """逐列收益落盘为一张 T×N 矩阵。返回写出的路径。"""
    if not columns:
        raise GridError("没有列可存")
    index = None
    offenders = []
    for key, series in columns.items():
        if not isinstance(series.index, pd.DatetimeIndex):
            raise GridError(f"列 {key} 的索引不是日期，不能进矩阵")
        if index is None:
            index = series.index
        elif not series.index.equals(index):
            offenders.append(key)
    if offenders:
        raise GridError(
            f"这些列的日期与其他列不一致，矩阵不能存：{offenders[:5]}。"
            "回测时段相同、交易日历相同就不该出现这种情况；出现了说明有的试验少跑了或多跑了日子。"
        )
    matrix = pd.DataFrame(columns, index=index).sort_index()
    if matrix.isna().any().any():
        bad = [str(c) for c in matrix.columns if matrix[c].isna().any()]
        raise GridError(f"矩阵里有空格子，列：{bad[:5]}")
    path = grid_path(label)
    path.parent.mkdir(parents=True, exist_ok=True)
    matrix.to_parquet(path)
    meta = {
        "label": label,
        "written_at": f"{datetime.now():%Y-%m-%d %H:%M:%S}",
        "code": rp.code_version(),
        "T": int(matrix.shape[0]),
        "N": int(matrix.shape[1]),
        "start": f"{matrix.index.min():%Y-%m-%d}",
        "end": f"{matrix.index.max():%Y-%m-%d}",
        "span": [f"{pd.Timestamp(span[0]):%Y-%m-%d}", f"{pd.Timestamp(span[1]):%Y-%m-%d}"]
        if span
        else None,  # fmt: skip
        "note": note,
        "columns": {key: (params or {}).get(key) for key in matrix.columns},
    }
    meta_path(label).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def parse_key(text: str) -> dict:
    """把命令行上写的配置（`lookback=20/top_k=2`、`lookback=20,top_k=2`）解析成参数字典。"""
    spec: dict = {}
    for part in text.replace(",", "/").split("/"):
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"参数要写成 键=值，看不懂 {part!r}")
        name, raw = part.split("=", 1)
        spec[name.strip()] = _number(raw.strip())
    if not spec:
        raise ValueError(f"没有解析到任何参数：{text!r}")
    return spec


def match(names: list[str], spec: dict | str) -> str:
    """在列名里找与给定参数一致的那一列。

    列名带的是整理之后的全部参数（包括频率），所以允许只写关键参数——但必须唯一命中，
    命中多列时报错列出候选，不随便挑一列（挑错了整份报告就都在说另一个配置）。
    """
    wanted = parse_key(spec) if isinstance(spec, str) else dict(spec)
    hits = [
        name
        for name in names
        if all(_values_equal(params_of(name).get(k), v) for k, v in wanted.items())
    ]
    if not hits:
        raise KeyError(f"矩阵里没有 {key_of(wanted)} 这一列。现有列：{names}")
    if len(hits) > 1:
        raise KeyError(
            f"{key_of(wanted)} 同时对上 {len(hits)} 列：{hits}。请把参数写全（例如补上 frequency=…）"
        )
    return hits[0]


def load(label_or_path: str | Path) -> pd.DataFrame:
    """按标签或路径读回矩阵，同时校验元数据里的形状与文件一致。"""
    path = Path(label_or_path)
    if not path.exists():
        path = grid_path(str(label_or_path))
    if not path.exists():
        known = list_grids()
        raise GridError(
            f"找不到网格收益文件 {label_or_path}。已有标签：{known or '（还没有存过，先跑 quant study）'}"
        )
    matrix = pd.read_parquet(path)
    meta = read_meta(path)
    if meta:
        for name, want in (("T", matrix.shape[0]), ("N", matrix.shape[1])):
            if meta.get(name) is not None and int(meta[name]) != want:
                raise GridError(
                    f"{path.name} 与它的元数据不符：{name} 记的是 {meta[name]}，实际是 {want}"
                )
    if matrix.empty or matrix.shape[1] == 0:
        raise GridError(f"{path.name} 是空的，做不了推断")
    if not isinstance(matrix.index, pd.DatetimeIndex):
        raise GridError(f"{path.name} 的索引不是日期")
    if matrix.isna().any().any():
        raise GridError(f"{path.name} 里有空格子，先补齐再跑推断")
    return matrix.sort_index()


def read_meta(path: Path) -> dict:
    side = meta_path(path.name[len(PREFIX) : -len(SUFFIX)])
    return json.loads(side.read_text(encoding="utf-8")) if side.exists() else {}


def trials_with_returns(label: str | None = None) -> int:
    """试验日志里进了矩阵的试验数（用于报告里说明 N 的构成）。"""
    labels = [label] if label else list_grids()
    keys = set()
    for item in labels:
        try:
            keys.update(load(item).columns)
        except (GridError, OSError):
            continue
    return len(keys)
