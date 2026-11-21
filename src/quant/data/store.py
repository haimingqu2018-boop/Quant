"""数据落盘与查询：Parquet 文件 + DuckDB，不需要数据库服务。"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from quant import paths
from quant.data.schema import DAILY_COLUMNS, structural_problems


def daily_path(source: str, symbol: str) -> Path:
    return paths.raw_dir() / "daily" / f"source={source}" / f"{symbol}.parquet"


def write_daily(frame: pd.DataFrame, source: str, symbol: str) -> Path:
    """整表写入。先写临时文件再替换，中途失败不会留下半截文件。"""
    if list(frame.columns) != DAILY_COLUMNS:
        raise ValueError(f"列不符合统一口径：{list(frame.columns)}")
    problems = structural_problems(frame)
    if problems:
        raise ValueError("；".join(problems))
    target = daily_path(source, symbol)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".parquet.part")
    frame.to_parquet(partial, index=False)
    partial.replace(target)
    return target


def query(sql: str, parameters: list | None = None) -> pd.DataFrame:
    with duckdb.connect() as connection:
        return connection.execute(sql, parameters or []).df()


def write_frame(frame: pd.DataFrame, target: Path) -> Path:
    """先写临时文件再替换，中途失败不会留下半截文件。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    frame.to_parquet(partial, index=False)
    partial.replace(target)
    return target


def write_daily_tracked(frame: pd.DataFrame, source: str, symbol: str) -> int:
    """写入前与磁盘上的旧版本比较。来源改写过或删掉的历史记录另存一份，返回这类记录的行数。

    免费来源会悄悄修订历史数据。留下修订前的记录，回测结果前后对不上时才有据可查。
    """
    target = daily_path(source, symbol)
    revised = 0
    if target.exists():
        old = pd.read_parquet(target).set_index("date")
        new = frame.set_index("date")
        fields = ["open", "high", "low", "close", "volume"]
        common = old.index.intersection(new.index)
        a, b = old.loc[common, fields], new.loc[common, fields]
        changed = ((a - b).abs() > 1e-9).any(axis=1) | (a.isna() != b.isna()).any(axis=1)
        # 新数据起点之后才算「被删掉」，区间请求变短不算
        gone = old.index.difference(new.index)
        gone = gone[gone >= new.index.min()] if len(new) else gone[:0]
        affected = old.loc[common[changed.to_numpy()].union(gone)].reset_index()
        revised = len(affected)
        if revised:
            stamp = pd.Timestamp.now().strftime("%Y%m%d_%H%M%S")
            write_frame(
                affected, paths.raw_dir() / "revisions" / source / f"{symbol}_{stamp}.parquet"
            )
    write_daily(frame, source, symbol)
    return revised


def reference_path(name: str, symbol: str) -> Path:
    return paths.raw_dir() / "reference" / name / f"{symbol}.parquet"


def write_reference(name: str, symbol: str, frame: pd.DataFrame) -> Path:
    """配套数据（前收盘价、除权除息记录、分红）的原始层。取到「没有记录」时也要写一个空表，
    这样才能区分「来源说没有」和「来源没取到」。"""
    return write_frame(frame, reference_path(name, symbol))


def read_reference(name: str, symbol: str) -> pd.DataFrame | None:
    """没有文件时返回 None，表示这个来源不可用。"""
    target = reference_path(name, symbol)
    return pd.read_parquet(target) if target.exists() else None


def read_daily(symbol: str, source: str | None = None) -> pd.DataFrame:
    """用 DuckDB 读取已落盘的日线；不指定来源时返回所有来源。"""
    pattern = (paths.raw_dir() / "daily" / "*" / f"{symbol}.parquet").as_posix()
    if not list((paths.raw_dir() / "daily").glob(f"*/{symbol}.parquet")):
        return pd.DataFrame(columns=DAILY_COLUMNS)
    sql = f"select {', '.join(DAILY_COLUMNS)} from read_parquet('{pattern}')"
    parameters: list = []
    if source is not None:
        sql += " where source = ?"
        parameters.append(source)
    return query(sql + " order by source, date", parameters)


def summarize_daily(symbol: str) -> pd.DataFrame:
    pattern = (paths.raw_dir() / "daily" / "*" / f"{symbol}.parquet").as_posix()
    return query(
        f"""
        select source,
               count(*)                    as rows,
               min(date)::date             as first_date,
               max(date)::date             as last_date,
               arg_max(close, date)        as last_close,
               arg_max(volume, date)       as last_volume
        from read_parquet('{pattern}')
        group by source
        order by source
        """
    )
