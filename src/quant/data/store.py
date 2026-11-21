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
