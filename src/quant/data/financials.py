"""财务数据：带公告日的时点约束（PIT, Point-in-Time）。

财务数据必须按公告日对齐，不能按报告期对齐，否则会引入未来函数。
例如 2024 年报在 2025-04-15 公告，策略在 2025-04-14 不能看到这份年报。

数据来源：东方财富 stock_yjbb_em（经 AKShare），包含公告日。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

from quant import paths

FINANCIALS_COLUMNS = [
    "symbol",       # 证券代码，如 600519.SH
    "ann_date",     # 公告日，策略只能在这一天及之后看到这份报告
    "report_date",  # 报告期，如 2024-12-31 表示 2024 年报
    "eps",          # 每股收益
    "roe",          # 净资产收益率 (%)
    "revenue",      # 营业收入（元）
    "net_profit",   # 净利润（元）
]


def financials_path() -> Path:
    """财务表在 curated 层的路径。"""
    return paths.curated_dir() / "financials.parquet"


def fetch_financials(
    symbols: list[str],
    start: str | date | None = None,
    end: str | date | None = None,
) -> pd.DataFrame:
    """从东方财富抓取财务数据（带公告日）。

    Args:
        symbols: 证券代码列表，如 ["600519.SH", "000001.SZ"]
        start: 报告期起始，如 "2024-01-01" 或 "20240101"
        end: 报告期截止

    Returns:
        DataFrame with columns: symbol, ann_date, report_date, eps, roe, revenue, net_profit
    """
    import akshare as ak

    # 解析日期参数
    if isinstance(start, date):
        start = start.strftime("%Y%m%d")
    elif start and len(start) == 10:  # YYYY-MM-DD
        start = start.replace("-", "")

    if isinstance(end, date):
        end = end.strftime("%Y%m%d")
    elif end and len(end) == 10:
        end = end.replace("-", "")

    # 确定要抓取的报告期列表
    # 东方财富的 date 参数格式为 YYYYMMDD，表示报告期截止日
    # 例如 20240331 表示 2024Q1，20240630 表示 2024H1
    report_dates = _generate_report_dates(start, end)

    all_frames: list[pd.DataFrame] = []

    for report_date in report_dates:
        try:
            frame = ak.stock_yjbb_em(date=report_date)
        except Exception:  # noqa: BLE001 单个报告期失败不影响其他
            continue

        if frame is None or frame.empty:
            continue

        # 标准化列名
        parsed = _parse_yjbb_frame(frame, report_date)
        if parsed.empty:
            continue

        # 只保留目标股票
        if symbols:
            parsed = parsed[parsed["symbol"].isin(symbols)]

        if not parsed.empty:
            all_frames.append(parsed)

    if not all_frames:
        return pd.DataFrame(columns=FINANCIALS_COLUMNS)

    result = pd.concat(all_frames, ignore_index=True)
    return result[FINANCIALS_COLUMNS]


def _generate_report_dates(start: str | None, end: str | None) -> list[str]:
    """生成报告期列表，从 start 到 end 的所有季报截止日。"""
    from datetime import datetime

    # 默认的起止时间
    if start:
        start_dt = datetime.strptime(start, "%Y%m%d")
    else:
        start_dt = datetime(2020, 1, 1)

    if end:
        end_dt = datetime.strptime(end, "%Y%m%d")
    else:
        end_dt = datetime.today()

    # 季报截止日：3-31, 6-30, 9-30, 12-31
    quarters = [
        (3, 31),   # Q1
        (6, 30),   # H1
        (9, 30),   # Q3
        (12, 31),  # Q4
    ]

    dates = []
    year = start_dt.year
    while True:
        for month, day in quarters:
            report_date = date(year, month, day)
            if report_date < start_dt.date():
                continue
            if report_date > end_dt.date():
                return dates
            dates.append(report_date.strftime("%Y%m%d"))
        year += 1
        if year > end_dt.year + 1:
            break

    return dates


def _parse_yjbb_frame(frame: pd.DataFrame, report_date_str: str) -> pd.DataFrame:
    """解析东方财富 stock_yjbb_em 返回的 DataFrame。

    返回标准化的财务数据表。

    AKShare 返回的列名：
    - 股票代码, 股票简称, 每股收益, 营业总收入-营业总收入, 净利润-净利润,
      净资产收益率, 最新公告日期 等
    """
    # 检查必要的列是否存在
    if "股票代码" not in frame.columns and "代码" not in frame.columns:
        return pd.DataFrame(columns=FINANCIALS_COLUMNS)

    # 转换报告期为日期
    report_date = pd.Timestamp(report_date_str)

    # 提取需要的列
    out = pd.DataFrame()

    # 股票代码列名可能是 "股票代码" 或 "代码"
    code_col = "股票代码" if "股票代码" in frame.columns else "代码"
    out["symbol"] = frame[code_col].astype(str).apply(_format_symbol)

    # 公告日：东方财富返回的列名可能是 "最新公告日期", "公告日期" 或 "披露日期"
    ann_col = None
    for col in ["最新公告日期", "公告日期", "披露日期", "ann_date"]:
        if col in frame.columns:
            ann_col = col
            break

    if ann_col:
        out["ann_date"] = pd.to_datetime(frame[ann_col], errors="coerce")
    else:
        # 没有公告日时，用报告日 + 4 个月作为估计（最晚公告期限）
        out["ann_date"] = report_date + pd.DateOffset(months=4)

    out["report_date"] = report_date

    # EPS: 每股收益
    eps_col = None
    for col in ["每股收益", "eps", "EPS"]:
        if col in frame.columns:
            eps_col = col
            break
    if eps_col:
        out["eps"] = pd.to_numeric(frame[eps_col], errors="coerce")
    else:
        out["eps"] = float("nan")

    # ROE: 净资产收益率
    roe_col = None
    for col in ["净资产收益率", "roe", "ROE"]:
        if col in frame.columns:
            roe_col = col
            break
    if roe_col:
        out["roe"] = pd.to_numeric(frame[roe_col], errors="coerce")
    else:
        out["roe"] = float("nan")

    # 营收: 营业总收入-营业总收入 或 营业收入
    revenue_col = None
    for col in ["营业总收入-营业总收入", "营业收入-营业收入", "营业收入", "营业总收入"]:
        if col in frame.columns:
            revenue_col = col
            break
    if revenue_col:
        out["revenue"] = pd.to_numeric(frame[revenue_col], errors="coerce")
    else:
        out["revenue"] = float("nan")

    # 净利润: 净利润-净利润 或 净利润
    profit_col = None
    for col in ["净利润-净利润", "净利润"]:
        if col in frame.columns:
            profit_col = col
            break
    if profit_col:
        out["net_profit"] = pd.to_numeric(frame[profit_col], errors="coerce")
    else:
        out["net_profit"] = float("nan")

    # 去除无效行
    out = out.dropna(subset=["ann_date"])
    return out


def _format_symbol(code: str) -> str:
    """将东方财富的代码格式转换为标准格式。

    东方财富: "600519", "000001"
    标准格式: "600519.SH", "000001.SZ"
    """
    code = str(code).strip()
    if len(code) == 6 and code.isdigit():
        if code.startswith(("6", "9")):
            return f"{code}.SH"
        else:
            return f"{code}.SZ"
    return code


def read_financials(
    asof: pd.Timestamp | None = None,
    symbols: list[str] | None = None,
) -> pd.DataFrame:
    """读取财务数据，支持时点约束。

    Args:
        asof: 截止日期，只返回 ann_date <= asof 的记录
        symbols: 证券代码列表，只返回这些代码的记录

    Returns:
        财务数据 DataFrame
    """
    target = financials_path()
    if not target.exists():
        return pd.DataFrame(columns=FINANCIALS_COLUMNS)

    frame = pd.read_parquet(target)
    if frame.empty:
        return frame

    # 时点约束：只返回公告日 <= asof 的记录
    if asof is not None:
        frame = frame[frame["ann_date"] <= asof]

    # 代码过滤
    if symbols is not None:
        frame = frame[frame["symbol"].isin(symbols)]

    return frame.reset_index(drop=True)


def write_financials(frame: pd.DataFrame) -> Path:
    """写入财务数据到 curated 层。"""
    target = financials_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    # 确保列顺序正确
    for col in FINANCIALS_COLUMNS:
        if col not in frame.columns:
            frame[col] = float("nan") if col in ["eps", "roe", "revenue", "net_profit"] else None

    frame = frame[FINANCIALS_COLUMNS]

    # 原子写入
    partial = target.with_suffix(".parquet.part")
    frame.to_parquet(partial, index=False)
    partial.replace(target)

    return target


def update_financials(
    symbols: list[str],
    start: str | date | None = None,
    end: str | date | None = None,
) -> int:
    """更新财务数据。

    返回更新的行数。
    """
    frame = fetch_financials(symbols, start, end)
    if frame.empty:
        return 0

    # 如果已有数据，合并去重
    existing = read_financials()
    if not existing.empty:
        # 合并：新数据覆盖旧数据
        combined = pd.concat([existing, frame], ignore_index=True)
        # 按 (symbol, report_date) 去重，保留最新的（ann_date 最大）
        combined = combined.sort_values("ann_date", ascending=False)
        combined = combined.drop_duplicates(subset=["symbol", "report_date"], keep="first")
        frame = combined.sort_values(["symbol", "report_date"]).reset_index(drop=True)

    write_financials(frame)
    return len(frame)
