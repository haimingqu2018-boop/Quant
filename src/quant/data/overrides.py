"""行情与除权数据的人工裁决入口（第 8 轮）。

`data/adjudicate.py`（第 5 轮）解决的是「某一天某个字段取哪个值」，但它只留痕：
读取路径上从来没有人调用过 `apply_adjudications()`，算信号用的数据不受它影响。
这一版把另一条链路补全 —— overrides **真的参与计算**，专门用来处理
「各来源一直对不上、清洗层把它记成待查」的日子（规格第 5 节第 3 条）。

留痕语义与 adjudicate 完全平行：append-only 的 `data/overrides.jsonl`，
撤销时不删行、只在原行上标 `superseded`；改同一个 key 会先把旧行标掉再追加新行。

三种裁决（一条记录只做一件事）：

- `kind="field"`：覆盖某天某字段的值（`--set close=1.234`），字段限 open/high/low/close/volume/amount；
- `kind="suspended"`：把某天标记为停牌（`--as-suspended`），该日不产生 bar；
- `kind="factor"`：给某个除权除息日改折算因子（`--factor 0.5`）。

作用点（照实说明，不做没做到的事）：

- 前两类在 `MarketData.load` 读到清洗层之后由 `apply_bars()` 应用：
  field 改那天的字段值，suspended 把那天的 bar 从帧里去掉（顺带去掉同日生效的事件，
  否则事件会被推到复牌日、凭空多出一个折算步）。
  第 9 轮补上另一半：清洗层把某天记成待查时那一行本来不进帧，`apply_bars` 够不着，
  所以 `keep_rescued()` 规定 field 裁决覆盖到的那天可以例外放行（前提是四个价格字段都有值），
  其余待查行照旧等同于没有行情。整行缺失的一天救不回来——`data-override` 会当场这么说。
- factor 作用在 `quant.data.actions.total_return_factor` 之前：`adjust_actions()` 把被改的
  `split_ratio` 写进内存里那份除权事件表，复权价（`DataView.adjusted_close`，也就是策略算信号
  用的那条链路）按新因子重算。**撮合与估值用的未复权价、以及账户里的现金分红入账都不受影响**
  ——它们本来就不用这个因子（见 actions.py 模块说明）。
- 本模块只作用于「读」：绝不改动 `data/raw/` 与 `data/curated/` 里的任何文件。
- `data/overrides.jsonl` 不存在时是纯 no-op：一次 exists 检查后原样返回传入的对象。

与 adjudicate 的关系（顺序在这里定死，测试钉住）：

- 两边各自独立留痕，互不覆盖、互不删除对方的记录。
- 同一 symbol + 同一 date + 同一 field 两边都有生效记录时，先套 adjudicate、后套 override，
  即 **override 赢**。理由：override 是本轮新加的显式入口，`--set` 出来的值就是最终口径；
  adjudicate 只是历史留痕。（当前实现里 adjudicate 不进读取路径，所以这条规则实际不会触发，
  但 `apply_frame()` 把顺序写成这样，将来接上也不会变。）
- 同一天同时有 suspended 与 field/factor 时，**停牌优先**：那天没有 bar，
  给一个不存在的 bar 改字段、或让事件顺延生效，都没有意义。

`MarketData.load`（唯一的取数入口）走的是 `load_records()` + `apply_bars()` + `adjust_actions()`
这一组纯函数；`apply_frame()` 是给不在那条路径上的调用方用的总入口（它才会套 adjudicate）。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from quant import paths
from quant.data import adjudicate
from quant.data.schema import PRICE_COLUMNS

# 允许覆盖的字段（成交额 amount 在清洗层里有，撮合不用，但留痕要能改）
OVERRIDE_FIELDS = ("open", "high", "low", "close", "volume", "amount")
KIND_FIELD, KIND_SUSPENDED, KIND_FACTOR = "field", "suspended", "factor"
KINDS = (KIND_FIELD, KIND_SUSPENDED, KIND_FACTOR)


class OverrideError(ValueError):
    """裁决本身不合法（未知字段、非法日期、负因子……）。"""


@dataclass
class Override:
    """一条人工裁决记录。"""

    date: str  # YYYY-MM-DD
    symbol: str
    kind: str  # field | suspended | factor
    field: str | None = None  # kind == field 时的字段名
    value: float | None = None  # field 的新值；factor 的新 split_ratio
    reason: str = ""
    decided_at: str = ""
    decided_by: str = "user"
    superseded: str | None = None
    revoke_reason: str | None = None

    @property
    def key(self) -> str:
        return f"{self.date}/{self.symbol}/{self.kind}{f'/{self.field}' if self.field else ''}"

    def day(self) -> pd.Timestamp:
        return pd.Timestamp(self.date)


def overrides_path() -> Path:
    return paths.data_dir() / "overrides.jsonl"


def read_overrides() -> list[Override]:
    """读取全部裁决记录（含已撤销的）。文件不存在时为空列表。"""
    target = overrides_path()
    if not target.exists():
        return []
    records = []
    for number, line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            records.append(Override(**_parse_line(line, number, target)))
    return records


def _parse_line(raw: str, number: int, target: Path) -> dict:
    """一行裁决的解析。

    第 9 轮 §8 补的：半行（断电、磁盘满、手工编辑）以前直接把 `JSONDecodeError` 抛到天上，
    而 `read_overrides()` 挂在取数路径上，于是现场看到的是一屏 traceback、退出码 1，
    却不知道该动哪个文件。现在报"哪个文件第几行、能怎么修"，错误类型仍是本模块的
    `OverrideError`（`ValueError` 的子类，命令行为它留了出口）。
    """
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise OverrideError(
            f"{target} 第 {number} 行读不出来：{exc}。这个文件是一行一条 JSON，"
            "出现半行说明被截断或手工改过——把那一行补全或删掉再跑（删掉只影响这一条裁决，"
            "其余裁决和已清洗的行情都不动）"
        ) from exc


def _atomic_write(records: list[dict]) -> None:
    """整份重写：临时文件写完并 fsync，再原子替换。

    不用 `open(target, "w")` 就地清空重写：那种写法在写一半时断电会把留痕文件本身弄成半截
    （第 5 轮的 `adjudicate.revoke` 就是这个形状，第 9 轮一并改掉）。
    """
    target = overrides_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".jsonl.part")
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
    with open(partial, "w", encoding="utf-8") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())  # 留痕不能因为断电少半行
    os.replace(partial, target)


def active_overrides(symbol: str | None = None) -> list[Override]:
    """当前生效的裁决（每个 key 只剩最后一条未被取代的），按日期升序。"""
    winner: dict[str, Override] = {}
    for record in read_overrides():
        if record.superseded is not None:
            continue
        winner[record.key] = record
    out = [r for r in winner.values() if symbol is None or r.symbol == symbol]
    return sorted(out, key=lambda r: (r.date, r.symbol, r.kind, r.field or ""))


def list_overrides(
    symbol: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    active_only: bool = False,
) -> list[Override]:
    """列出裁决记录，可按条件过滤（与 adjudicate.list_adjudications 同一套参数）。"""
    records = read_overrides()
    if symbol is not None:
        records = [r for r in records if r.symbol == symbol]
    if start_date is not None:
        records = [r for r in records if r.date >= f"{start_date:%Y-%m-%d}"]
    if end_date is not None:
        records = [r for r in records if r.date <= f"{end_date:%Y-%m-%d}"]
    if active_only:
        records = [r for r in records if r.superseded is None]
    return records


def get_active(
    symbol: str, day: date | str, kind: str, field: str | None = None
) -> Override | None:
    """某一条当前生效的裁决。"""  # fmt: skip
    stamp = day if isinstance(day, str) else f"{pd.Timestamp(day):%Y-%m-%d}"
    for record in reversed(read_overrides()):
        if record.date == stamp and record.symbol == symbol and record.kind == kind:
            if kind != KIND_FIELD or record.field == field:
                return None if record.superseded is not None else record
    return None


def _check(kind: str, field: str | None, value: float | None, stamp: str) -> None:
    if kind not in KINDS:
        raise OverrideError(f"未知的裁决种类：{kind}，可选 {'/'.join(KINDS)}")
    if kind == KIND_FIELD:
        if field not in OVERRIDE_FIELDS:
            raise OverrideError(f"只能覆盖 {'、'.join(OVERRIDE_FIELDS)} 这几个字段，收到 {field!r}")
        if value is None:
            raise OverrideError(f"覆盖 {field} 必须给出数值")
        if not pd.notna(value):
            raise OverrideError(f"{field} 的裁决值不是有限数值：{value!r}")
        if field in (*PRICE_COLUMNS, "amount", "volume") and value < 0:
            raise OverrideError(f"{field} 不能是负数：{value}")
    if kind == KIND_FACTOR:
        if value is None:
            raise OverrideError("改折算因子必须给出因子值")
        if not pd.notna(value) or value <= 0:
            raise OverrideError(f"折算因子必须是正数（拆分比例），收到 {value!r}")
    try:
        parsed = datetime.strptime(stamp, "%Y-%m-%d").date()
    except ValueError:
        raise OverrideError(f"日期写成 YYYY-MM-DD：{stamp!r}") from None
    if parsed.year < 1990:
        raise OverrideError(f"日期不合理：{stamp}")


def override(
    trade_date: date | str,
    symbol: str,
    *,
    kind: str,
    field: str | None = None,
    value: float | None = None,
    reason: str,
    decided_by: str = "user",
) -> Override:
    """写入一条裁决；同 key 上的旧记录先标记 superseded（不删除）。"""
    if not reason or not reason.strip():
        raise OverrideError("裁决必须写明理由（--reason）")
    if not symbol:
        raise OverrideError("裁决必须写明证券代码")
    stamp = trade_date if isinstance(trade_date, str) else f"{pd.Timestamp(trade_date):%Y-%m-%d}"
    _check(kind, field, value, stamp)
    record = Override(
        date=stamp,
        symbol=symbol,
        kind=kind,
        field=field if kind == KIND_FIELD else None,
        value=None if kind == KIND_SUSPENDED else float(value),
        reason=reason.strip(),
        decided_at=datetime.now().isoformat(timespec="seconds"),
        decided_by=decided_by,
    )
    # 同 key 的旧记录标记为被取代 + 追加新记录，一次原子重写做完（与 revoke 共用 `_rewrite`）
    _rewrite(
        stamp,
        symbol,
        kind,
        field if kind == KIND_FIELD else None,
        f"被新裁决取代：{record.reason}",
        asdict(record),
    )
    return record


def _rewrite(
    day: str,
    symbol: str,
    kind: str,
    field: str | None,
    reason: str,
    new_record: dict | None,
) -> bool:
    """同一次原子重写里做完"把同 key 的旧行标记为被取代"和"追加新行"。

    原来分两步（先 `_supersede` 再 append），第 9 轮 §8 注入证明它会丢裁决：旧行标完
    `superseded` 之后新行没写进去（只读盘、磁盘满、进程被杀），这条裁决就等于被删掉了——
    现场看到的现象是"覆盖过的值又没了"，比报错难查得多。合成一次之后，要么两步都成，
    要么文件一个字不变。

    返回是否有旧行被标记为被取代。`new_record=None` 就是纯撤销。
    """
    target = overrides_path()
    records: list[dict] = []
    hit = False
    now = datetime.now().isoformat(timespec="seconds")
    if target.exists():
        for number, line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            record = _parse_line(line, number, target)
            same = (
                record["date"] == day
                and record["symbol"] == symbol
                and record["kind"] == kind
                and (field is None or record.get("field") == field)
                and record["superseded"] is None
            )
            if same:
                record["superseded"] = now
                record["revoke_reason"] = reason
                hit = True
            records.append(record)
    if new_record is not None:
        # 新行排在最后：active_overrides 按"同 key 取最后一条"折叠，顺序即优先级
        records.append(new_record)
    if hit or new_record is not None:
        _atomic_write(records)
    return hit


def revoke_override(
    trade_date: date | str,
    symbol: str,
    kind: str,
    reason: str,
    field: str | None = None,
) -> Override | None:
    """撤销一条裁决：在原行上标记 superseded，不删任何行。返回被撤销的那条，没有则 None。"""
    if not reason or not reason.strip():
        raise OverrideError("撤销裁决必须写明理由（--reason）")
    if kind not in KINDS:
        raise OverrideError(f"未知的裁决种类：{kind}，可选 {'/'.join(KINDS)}")
    if kind == KIND_FIELD and field not in OVERRIDE_FIELDS:
        raise OverrideError(f"只能撤销 {'、'.join(OVERRIDE_FIELDS)} 的字段裁决，收到 {field!r}")
    stamp = trade_date if isinstance(trade_date, str) else f"{pd.Timestamp(trade_date):%Y-%m-%d}"
    target_field = field if kind == KIND_FIELD else None
    victim = get_active(symbol, stamp, kind, target_field)
    if victim is None:
        return None
    _rewrite(stamp, symbol, kind, target_field, reason.strip(), None)
    return victim


def describe(record: Override) -> str:
    """一行文字说明（命令行和校验都用它）。"""
    if record.kind == KIND_SUSPENDED:
        return f"{record.symbol} {record.date} 标记为停牌"
    if record.kind == KIND_FACTOR:
        return f"{record.symbol} {record.date} 除权折算因子改为 {record.value:g}"
    return f"{record.symbol} {record.date} {record.field} 改为 {record.value:g}"


def overrides_summary() -> str:
    """裁决记录摘要（与 adjudicate.adjudications_summary 同格式）。"""
    records = read_overrides()
    if not records:
        return "没有人工裁决（overrides）记录"
    active = active_overrides()
    revoked = [r for r in records if r.superseded is not None]
    lines = [
        f"人工裁决（overrides）：共 {len(records)} 条",
        f"  有效：{len(active)} 条",
        f"  已撤销：{len(revoked)} 条",
    ]
    if active:
        lines.append("有效裁决：")
        for record in active[-10:]:
            lines.append(f"  {record.key}｜{describe(record)}（{record.reason[:50]}）")
    return "\n".join(lines)


# ---------------------------------------------------------------- 应用到数据


def _days(records: list[Override], symbol: str, kind: str) -> set[pd.Timestamp]:
    return {r.day() for r in records if r.symbol == symbol and r.kind == kind}


def apply_bars(frame: pd.DataFrame, symbol: str, records: list[Override]) -> pd.DataFrame:
    """把 field / suspended 两类裁决应用到清洗层帧上（索引无关：date 列或 DatetimeIndex 都行）。

    没有任何相关裁决时原样返回同一个对象（零副作用、零拷贝）；需要改动时才 copy。
    """
    fields = [r for r in records if r.symbol == symbol and r.kind == KIND_FIELD]
    suspended = _days(records, symbol, KIND_SUSPENDED)
    if frame.empty or (not fields and not suspended):
        return frame
    has_date_column = "date" in frame.columns
    stamps = (
        pd.to_datetime(frame["date"]).dt.normalize()
        if has_date_column
        else pd.DatetimeIndex(pd.to_datetime(frame.index)).normalize()
    )
    out = frame.copy()
    if suspended:
        out = out[~stamps.isin(suspended)]
        # 用原始位置重新取日期，索引是 DatetimeIndex 时也不会错位
        stamps = stamps[~stamps.isin(suspended)]
    for record in fields:
        if record.field not in out.columns:
            continue
        hit = (out.index if not has_date_column else stamps) == record.day()
        if not hit.any():
            continue
        out.loc[hit, record.field] = float(record.value)
    return out.reset_index(drop=True) if has_date_column else out


def rescued_days(records: list[Override]) -> set[pd.Timestamp]:
    """`--set` 类裁决覆盖到的日子。

    这些天清洗层多半记成待查；裁决的作用就是把它救回成"可以进计算的一行"。
    停牌裁决不在这里出现——它是反方向（把那行去掉），在 `apply_bars` 里已经生效。
    """
    return {record.day() for record in records if record.kind == KIND_FIELD}


def keep_rescued(frame: pd.DataFrame, records: list[Override]) -> pd.DataFrame:
    """套完裁决之后，挑出允许进计算的行。

    清洗层里 `status != "ok"` 的行对系统等同于没有行情（第 5 轮的口径），而 `apply_bars` 只改得值、
    改不了"确认"这件事：它只在那一行已经在帧里时才动得到。第 9 轮把缺的这半条规则写在这里——

    - 已确认（ok）的行照旧保留；
    - `--set` 覆盖到的那天：四个价格字段都取得到数才保留（NaN 进撮合比停下来更糟）；
    - 其余待查行照旧看不见；
    - 没有任何 `--set` 裁决时原样返回同一个对象（零副作用、零拷贝，跟 `apply_bars` 一个口径）。
    """
    from quant.data import curate

    rescued = rescued_days(records)
    if frame.empty or not rescued or "status" not in frame.columns or "date" not in frame.columns:
        return frame
    stamps = pd.to_datetime(frame["date"]).dt.normalize()
    confirmed = frame["status"] == curate.OK
    out = frame[confirmed | stamps.isin(rescued)]
    rescued_rows = stamps.isin(rescued) & ~confirmed
    if rescued_rows.any():
        complete = frame.loc[rescued_rows, PRICE_COLUMNS].notna().all(axis=1)
        out = out[~out.index.isin(complete[~complete].index)]
    return out.reset_index(drop=True)


def adjust_actions(events: pd.DataFrame, symbol: str, records: list[Override]) -> pd.DataFrame:
    """把 factor 类裁决写进内存里那份除权事件表（改 split_ratio）。

    只影响 `total_return_factor` → 复权价 → 策略信号这条链路；不动磁盘，也不动未复权价。
    停牌裁决优先：那天既然没有 bar，就不该有事件在那天生效。
    """
    factors = [r for r in records if r.symbol == symbol and r.kind == KIND_FACTOR]
    if events.empty or not factors:
        return events
    index = pd.to_datetime(events["ex_date"]).dt.normalize()
    suspended = _days(records, symbol, KIND_SUSPENDED)
    out = events.copy()
    for record in factors:
        if record.day() in suspended:
            continue
        hit = index == record.day()
        if not hit.any():
            continue
        out.loc[hit, "split_ratio"] = float(record.value)
    return out


def load_records() -> list[Override]:
    """当前生效的全部裁决。"""
    return active_overrides()


def apply_frame(frame: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """把 field / suspended 两类裁决套进一帧数据（索引无关：date 列或 DatetimeIndex 都行）。

    这是给**不在 MarketData 读取路径上**的调用方用的总入口（例如 R5 那套只留痕的
    `adjudicate.apply_adjudications` 的替代品、或者研究脚本自己读 parquet 时想用裁决后的数）。
    `MarketData.load` 走的是下面两个分开的纯函数，好处是除权事件表也能一起改：

    - `apply_bars(frame, symbol, records)`：行情帧；
    - `adjust_actions(events, symbol, records)`：除权事件表。

    顺序：先 adjudicate、后 override —— 同一 symbol/date/field 两边都有生效记录时 **override 赢**
    （模块说明里定死了，测试钉住）。当前 `MarketData.load` 不套 adjudicate（R5 就没接），
    所以这条规则只在走这个函数的调用方身上生效。

    文件不存在（override 与 adjudication 都没有）时原样返回传入的对象，不复制、不改类型。
    """
    records = load_records()
    relevant = [r for r in records if r.symbol == symbol]
    adjudicated = [
        a
        for a in adjudicate.read_adjudications()
        if a.symbol == symbol and a.superseded is None and a.field in OVERRIDE_FIELDS
    ]
    if not relevant and not adjudicated:
        return frame
    out = frame
    if adjudicated:
        by_field: dict[str, dict[pd.Timestamp, float]] = {}
        for adj in adjudicated:
            by_field.setdefault(adj.field, {})[pd.Timestamp(adj.date)] = float(adj.value)
        stamps = (
            pd.to_datetime(out["date"]).dt.normalize()
            if "date" in out.columns
            else pd.DatetimeIndex(pd.to_datetime(out.index)).normalize()
        )
        out = out.copy()
        for field, mapping in by_field.items():
            if field not in out.columns:
                continue
            for day, value in mapping.items():
                out.loc[stamps == day, field] = value
    return apply_bars(out, symbol, relevant)
