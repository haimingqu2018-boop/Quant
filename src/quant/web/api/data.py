"""数据域 API。"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import date

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from quant.web.logging_config import get_logger

logger = get_logger("api.data")
router = APIRouter(prefix="/api/data", tags=["data"])

# 后台任务状态
_update_tasks: dict[str, dict] = {}


@router.get("/health")
async def get_health():
    """数据源健康度。"""
    try:
        from quant.data import health as data_health
        from quant.web.dependencies import get_universe

        universe = get_universe()
        today = date.today()
        report = data_health.check_all_sources([*universe.symbols, universe.benchmark], today)
        return {
            "sources": [
                {
                    "name": name,
                    "completeness": h.completeness,
                    "staleness_days": h.staleness_days,
                    "healthy": h.healthy,
                    "problem_count": len(h.problem_symbols),
                    "problem_symbols": h.problem_symbols[:5],
                }
                for name, h in report.items()
            ],
            "date": f"{today:%Y-%m-%d}",
        }
    except Exception as e:
        return {"sources": [], "error": str(e)}


@router.post("/update")
async def trigger_update():
    """触发数据更新（异步）。"""
    task_id = str(uuid.uuid4())[:8]
    logger.info(f"数据更新任务 {task_id} 已创建")
    _update_tasks[task_id] = {
        "status": "running",
        "progress": 0,
        "stage": "准备中",
        "result": None,
    }
    asyncio.create_task(_run_update(task_id))
    return {"task_id": task_id}


@router.get("/update/{task_id}")
async def get_update_progress(task_id: str):
    """查询更新进度（SSE）。"""
    task = _update_tasks.get(task_id)
    if not task:
        return {"error": "任务不存在", "status": "not_found"}
    return task


@router.get("/update/{task_id}/stream")
async def stream_update_progress(task_id: str):
    """SSE 流：实时推送更新进度。"""
    async def event_stream():
        task = _update_tasks.get(task_id)
        if not task:
            yield f"data: {json.dumps({'error': '任务不存在'})}\n\n"
            return

        while task["status"] == "running":
            yield f"data: {json.dumps(task, ensure_ascii=False)}\n\n"
            await asyncio.sleep(1)

        # 最终状态
        yield f"data: {json.dumps(task, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


async def _run_update(task_id: str):
    """后台执行数据更新。"""
    task = _update_tasks[task_id]
    progress_event = {"done": False}

    # 心跳线程：在 update_all 运行期间缓慢推进进度，让用户看到"还活着"

    def _heartbeat():
        p = 10
        while not progress_event["done"]:
            p = min(p + 1, 85)
            task["progress"] = p
            task["stage"] = f"获取数据中… {p}%"
            import time
            time.sleep(3)

    heartbeat = threading.Thread(target=_heartbeat, daemon=True)

    try:
        from quant.config import load_universe
        from quant.data.update import update_all

        task["stage"] = "加载标的池"
        task["progress"] = 5
        universe = load_universe()

        task["stage"] = "获取数据中…"
        task["progress"] = 10

        # 在线程池中运行（避免阻塞事件循环）
        loop = asyncio.get_event_loop()
        heartbeat.start()
        report = await loop.run_in_executor(None, update_all, universe, True, True)
        progress_event["done"] = True

        task["stage"] = "清洗数据"
        task["progress"] = 90

        # 汇总结果
        fetched = {}
        failures = []
        for symbol, sources in report.fetched.items():
            for source, result in sources.items():
                if isinstance(result, int):
                    fetched[f"{symbol}/{source}"] = result
                else:
                    failures.append(f"{symbol}/{source}: {result}")

        task["status"] = "done"
        task["progress"] = 100
        task["stage"] = "完成"
        logger.info(f"数据更新 {task_id} 完成：{len(fetched)} 份数据，{sum(fetched.values())} 行")
        task["result"] = {
            "fetched_count": len(fetched),
            "total_rows": sum(fetched.values()),
            "failures": failures[:10],
            "revisions": report.revisions,
        }
    except Exception as e:
        progress_event["done"] = True
        task["status"] = "error"
        task["stage"] = f"失败：{type(e).__name__}"
        task["result"] = {"error": str(e)}


@router.get("/symbols")
async def list_symbols(kind: str | None = None):
    """标的池列表。

    参数:
        kind: 可选过滤，支持 "stock"、"etf"（对应 kind=fund），不传则返回全部
    """
    try:
        import pandas as pd

        from quant.config import load_universe
        from quant.data import update as data_update
        from quant import paths

        # 读取证券名称
        names = {}
        sec_path = data_update.securities_path()
        if sec_path.exists():
            sec_df = pd.read_parquet(sec_path)
            names = dict(zip(sec_df["symbol"], sec_df["name"], strict=False))

        # 品种中文名映射
        kind_names = {
            "fund": "基金", "stock": "股票", "cbond": "可转债", "index": "指数",
        }

        # 根据 kind 参数加载对应的 universe 文件
        # etf 参数加载 universe_etf.toml，stock 参数加载 universe_stock.toml
        # 不传则加载两个文件
        config_dir = paths.config_dir()
        universes = []

        if kind == "stock":
            # 只加载股票文件
            stock_path = config_dir / "universe_stock.toml"
            if stock_path.exists():
                universes.append(load_universe(stock_path))
        elif kind == "etf":
            # 只加载 ETF 文件
            etf_path = config_dir / "universe_etf.toml"
            if etf_path.exists():
                universes.append(load_universe(etf_path))
        else:
            # 加载全部（ETF + 股票文件）
            etf_path = config_dir / "universe_etf.toml"
            stock_path = config_dir / "universe_stock.toml"
            if etf_path.exists():
                universes.append(load_universe(etf_path))
            if stock_path.exists():
                universes.append(load_universe(stock_path))

        # 合并所有标的（去重）
        all_symbols = {}
        benchmark = None
        for u in universes:
            if benchmark is None:
                benchmark = u.benchmark
            for symbol, instrument in u.instruments.items():
                if symbol not in all_symbols:
                    all_symbols[symbol] = instrument

        # 按 kind 过滤结果
        # etf 对应 kind=fund，stock 对应 kind=stock
        if kind == "etf":
            all_symbols = {s: i for s, i in all_symbols.items() if i.kind == "fund"}
        elif kind == "stock":
            all_symbols = {s: i for s, i in all_symbols.items() if i.kind == "stock"}

        return {
            "symbols": [
                {
                    "symbol": s,
                    "name": names.get(s, ""),
                    "kind": inst.kind,
                    "kind_cn": kind_names.get(inst.kind, inst.kind),
                    "asset_class": inst.asset_class,
                    "t0": inst.t0,
                }
                for s, inst in all_symbols.items()
            ],
            "benchmark": benchmark,
        }
    except Exception as e:
        return {"symbols": [], "error": str(e)}


@router.get("/symbols/{symbol}")
async def get_symbol_detail(symbol: str):
    """单只证券详情。"""
    try:
        from quant.data import curate, store

        frame = curate.read_curated(symbol, only_ok=False)
        if frame.empty:
            return {"error": f"没有 {symbol} 的数据"}

        ok_frame = curate.read_curated(symbol, only_ok=True)
        raw = store.read_daily(symbol)

        return {
            "symbol": symbol,
            "total_rows": len(frame),
            "ok_rows": len(ok_frame),
            "pending_rows": len(frame) - len(ok_frame),
            "date_range": {
                "first": str(frame["date"].min().date()) if not frame.empty else None,
                "last": str(frame["date"].max().date()) if not frame.empty else None,
            },
            "sources": list(raw["source"].unique()) if not raw.empty else [],
            "status_counts": frame["status"].value_counts().to_dict() if not frame.empty else {},
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/calendar")
async def get_calendar(month: int | None = None, year: int | None = None):
    """交易日历。"""
    try:
        from quant.data import calendar

        today = date.today()
        y = year or today.year
        m = month or today.month

        import pandas as pd

        month_start = pd.Timestamp(y, m, 1)
        month_end = month_start + pd.offsets.MonthEnd(0)
        month_days = calendar.trading_days(month_start.date(), month_end.date())

        # 检查信号日（默认周度）
        from quant.strategy.schedule import parse

        schedule = parse("weekly")
        signal_days = [d for d in month_days if schedule.is_signal_day(d)]

        return {
            "year": y,
            "month": m,
            "trading_days": [str(d.date()) for d in month_days],
            "signal_days": [str(d.date()) for d in signal_days],
            "today": str(today),
            "is_trading_day": calendar.is_trading_day(today),
        }
    except Exception as e:
        return {"error": str(e)}


def _parse_date(text: str | None) -> date | None:
    """解析 YYYY-MM-DD 或 YYYYMMDD 格式的日期。"""
    if not text:
        return None
    from datetime import datetime

    try:
        return datetime.strptime(text.replace("-", ""), "%Y%m%d").date()
    except ValueError:
        return None


@router.post("/validate")
async def validate_data(body: dict | None = None):
    """校验数据完整性。"""
    try:
        from quant.config import load_universe
        from quant.data import validate

        body = body or {}
        day = _parse_date(body.get("date")) or date.today()
        problems = validate.validate(load_universe(), day)
        return {
            "date": f"{day:%Y-%m-%d}",
            "problems": [
                {"severity": p.level, "symbol": p.subject, "message": p.message}
                for p in problems
            ],
            "has_errors": validate.has_errors(problems),
        }
    except Exception as e:
        return {"error": str(e)}


@router.post("/override")
async def data_override(body: dict):
    """数据裁决（行情/除权覆盖）。

    支持三种操作：
    - 覆盖字段：set_fields 指定字段和值
    - 标记停牌：as_suspended=true
    - 修改因子：factor 指定折算因子
    - 撤销裁决：revoke=true
    """
    try:
        from quant.data import overrides

        symbol = body.get("symbol")
        if not symbol:
            return {"error": "symbol 必填"}

        date_str = body.get("date")
        day = _parse_date(date_str)
        if day is None:
            return {"error": "date 必填（YYYY-MM-DD 或 YYYYMMDD）"}

        reason = body.get("reason", "").strip()
        if not reason:
            return {"error": "reason 必填"}

        revoke = body.get("revoke", False)

        if revoke:
            # 撤销裁决
            stamp = f"{day:%Y-%m-%d}"
            current = overrides.active_overrides(symbol)
            chosen = [(r.kind, r.field) for r in current if r.date == stamp]
            if not chosen:
                return {"error": f"没有找到生效的裁决：{symbol} {stamp}"}
            revoked = []
            for kind, field in chosen:
                victim = overrides.revoke_override(day, symbol, kind, reason, field=field)
                if victim is not None:
                    revoked.append(victim.key)
            return {"revoked": revoked}

        # 写入新裁决
        as_suspended = body.get("as_suspended", False)
        factor = body.get("factor")
        set_fields = body.get("set_fields", {})

        # 判断裁决类型
        kinds = []
        if as_suspended:
            kinds.append((overrides.KIND_SUSPENDED, None, None))
        if factor is not None:
            kinds.append((overrides.KIND_FACTOR, None, float(factor)))
        for field_name, field_value in set_fields.items():
            if field_name not in overrides.OVERRIDE_FIELDS:
                return {
                    "error": f"set_fields 只能覆盖 {list(overrides.OVERRIDE_FIELDS)}，收到 {field_name!r}"
                }
            kinds.append((overrides.KIND_FIELD, field_name, float(field_value)))

        if len(kinds) != 1:
            return {"error": "as_suspended / factor / set_fields 三者必须且只能给一个"}

        kind, field, value = kinds[0]
        record = overrides.override(
            day, symbol, kind=kind, field=field, value=value, reason=reason
        )
        return {
            "created": record.key,
            "description": overrides.describe(record),
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/overrides")
async def list_overrides(symbol: str | None = None, active_only: bool = True):
    """列出数据裁决记录。"""
    try:
        from quant.data import overrides

        if active_only:
            records = overrides.active_overrides(symbol)
        else:
            records = overrides.list_overrides(
                symbol=symbol, active_only=False
            )
        return {
            "overrides": [
                {
                    "key": r.key,
                    "date": r.date,
                    "symbol": r.symbol,
                    "kind": r.kind,
                    "field": r.field,
                    "value": r.value,
                    "reason": r.reason,
                    "decided_at": r.decided_at,
                    "superseded": r.superseded,
                    "description": overrides.describe(r),
                }
                for r in records
            ]
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/adjudications")
async def list_adjudications(
    symbol: str | None = None,
    start: str | None = None,
    end: str | None = None,
    active_only: bool = True,
):
    """列出人工裁决记录。"""
    try:
        from quant.data import adjudicate

        start_date = _parse_date(start)
        end_date = _parse_date(end)
        records = adjudicate.list_adjudications(
            symbol=symbol,
            start_date=start_date,
            end_date=end_date,
            active_only=active_only,
        )
        return {
            "adjudications": [
                {
                    "key": r.key,
                    "date": r.date,
                    "symbol": r.symbol,
                    "field": r.field,
                    "value": r.value,
                    "reason": r.reason,
                    "adjudicated_at": r.adjudicated_at,
                    "superseded": r.superseded,
                }
                for r in records
            ]
        }
    except Exception as e:
        return {"error": str(e)}


@router.post("/adjudicate")
async def add_adjudication(body: dict):
    """添加人工裁决。"""
    try:
        from quant.data import adjudicate

        symbol = body.get("symbol")
        if not symbol:
            return {"error": "symbol 必填"}

        date_str = body.get("date")
        day = _parse_date(date_str)
        if day is None:
            return {"error": "date 必填（YYYY-MM-DD）"}

        field = body.get("field")
        if not field:
            return {"error": "field 必填（open/high/low/close/volume/amount）"}

        value = body.get("value")
        if value is None:
            return {"error": "value 必填"}

        reason = body.get("reason", "").strip()
        if not reason:
            return {"error": "reason 必填"}

        revoke = body.get("revoke", False)

        if revoke:
            ok = adjudicate.revoke(day, symbol, field, reason)
            if ok:
                return {"status": "revoked", "key": f"{day:%Y-%m-%d}/{symbol}/{field}"}
            return {"error": f"没有找到生效的裁决：{symbol} {day} {field}"}

        adj = adjudicate.adjudicate(day, symbol, field, float(value), reason=reason)
        return {
            "created": adj.key,
            "value": adj.value,
            "reason": adj.reason,
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/versions")
async def data_versions(run_id: str | None = None):
    """数据版本记录。"""
    try:
        from quant.data import versions

        if run_id:
            record = versions.read_versions(run_id)
            if record is None:
                return {"error": f"找不到运行 {run_id} 的数据版本记录"}
            return {
                "versions": [
                    {
                        "run_id": record.run_id,
                        "run_at": record.run_at,
                        "calendar_version": record.calendar_version,
                        "adjudications_used": record.adjudications_used,
                        "symbol_count": len(record.data_versions),
                    }
                ]
            }

        records = versions.read_versions()
        if not records:
            return {"versions": [], "message": "没有数据版本记录"}

        # 返回最近 10 次
        recent = records[-10:]
        return {
            "versions": [
                {
                    "run_id": r.run_id,
                    "run_at": r.run_at,
                    "calendar_version": r.calendar_version,
                    "adjudications_used": len(r.adjudications_used),
                    "symbol_count": len(r.data_versions),
                }
                for r in recent
            ]
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/etf-nav")
async def etf_nav_data(
    symbol: str,
    start: str | None = None,
    end: str | None = None,
):
    """ETF 净值数据。"""
    try:
        import pandas as pd

        from quant.data import etf_nav

        nav_data = etf_nav.load_nav(symbol)
        if nav_data is None or nav_data.frame.empty:
            return {"error": f"没有找到 {symbol} 的净值数据"}

        frame = nav_data.frame.copy()

        # 按日期过滤
        start_date = _parse_date(start)
        end_date = _parse_date(end)
        if start_date:
            frame = frame[frame["date"] >= pd.Timestamp(start_date)]
        if end_date:
            frame = frame[frame["date"] <= pd.Timestamp(end_date)]

        # 转换为字典列表
        records = []
        for _, row in frame.iterrows():
            record = {
                "date": f"{row['date']:%Y-%m-%d}" if pd.notna(row["date"]) else None,
            }
            for col in ["iopv", "nav", "premium_rate"]:
                if col in row and pd.notna(row[col]):
                    record[col] = float(row[col])
                else:
                    record[col] = None
            records.append(record)

        return {
            "symbol": symbol,
            "count": len(records),
            "data": records,
        }
    except Exception as e:
        return {"error": str(e)}
