"""研究域 API。"""

from __future__ import annotations

import asyncio
import json
import subprocess
import uuid
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from quant import paths

router = APIRouter(prefix="/api/research", tags=["research"])

# 后台任务（运行时状态，重启丢失）
_backtest_tasks: dict[str, dict] = {}

# 持久化目录
_BACKTESTS_DIR = paths.runs_dir() / "backtests"


def _ensure_backtest_dir() -> Path:
    _BACKTESTS_DIR.mkdir(parents=True, exist_ok=True)
    return _BACKTESTS_DIR


def _code_version() -> str:
    """当前代码 Git 版本。"""
    try:
        root = paths.project_root()
        rev = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "src", "config"],
            cwd=root, capture_output=True, text=True,
        ).stdout.strip()
        return f"{rev}{'+uncommitted' if dirty else ''}" if rev else "unknown"
    except OSError:
        return "unknown"


def _data_version() -> dict:
    """数据版本：各来源最后更新时间。"""
    raw_dir = paths.raw_dir() / "daily"
    versions = {}
    if raw_dir.exists():
        for source_dir in raw_dir.iterdir():
            if source_dir.is_dir():
                files = list(source_dir.glob("*.parquet"))
                if files:
                    latest = max(f.stat().st_mtime for f in files)
                    versions[source_dir.name.replace("source=", "")] = datetime.fromtimestamp(latest).isoformat()
    return versions


def _save_backtest_record(task_id: str, record: dict) -> Path:
    """持久化回测记录到磁盘。"""
    d = _ensure_backtest_dir()
    target = d / f"{task_id}.json"
    with open(target, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
    return target


def _load_backtest_record(task_id: str) -> dict | None:
    """从磁盘加载回测记录。"""
    target = _BACKTESTS_DIR / f"{task_id}.json"
    if not target.exists():
        return None
    with open(target, encoding="utf-8") as f:
        return json.load(f)


def _list_backtest_records() -> list[dict]:
    """列出所有持久化回测记录（按时间倒序）。"""
    if not _BACKTESTS_DIR.exists():
        return []
    records = []
    for f in sorted(_BACKTESTS_DIR.glob("*.json"), reverse=True):
        try:
            with open(f, encoding="utf-8") as fh:
                records.append(json.load(fh))
        except (json.JSONDecodeError, OSError):
            continue
    return records


@router.post("/backtest")
async def run_backtest(params: dict):
    """运行回测（异步）。"""
    task_id = str(uuid.uuid4())[:8]
    _backtest_tasks[task_id] = {
        "status": "running",
        "progress": 0,
        "stage": "准备中",
        "result": None,
    }
    asyncio.create_task(_run_backtest_task(task_id, params))
    return {"task_id": task_id}


@router.get("/backtest/{task_id}")
async def get_backtest_progress(task_id: str):
    """查询回测进度（优先内存，其次磁盘）。"""
    task = _backtest_tasks.get(task_id)
    if task:
        return task
    # 内存没有，从磁盘加载最终结果
    record = _load_backtest_record(task_id)
    if record:
        return {
            "status": record.get("status", "done"),
            "progress": 100 if record.get("status") == "done" else 0,
            "stage": "已完成" if record.get("status") == "done" else "未知",
            "result": record.get("result"),
            "audit": record.get("audit"),
        }
    return {"error": "任务不存在", "status": "not_found"}


@router.get("/backtest/{task_id}/stream")
async def stream_backtest_progress(task_id: str):
    """SSE 流：实时推送回测进度。"""
    async def event_stream():
        task = _backtest_tasks.get(task_id)
        if not task:
            record = _load_backtest_record(task_id)
            if record:
                yield f"data: {json.dumps({'status': 'done', 'progress': 100, 'stage': '已完成（已恢复）', 'result': record.get('result')}, ensure_ascii=False)}\n\n"
            else:
                yield f"data: {json.dumps({'error': '任务不存在'})}\n\n"
            return

        while task["status"] == "running":
            yield f"data: {json.dumps(task, ensure_ascii=False)}\n\n"
            await asyncio.sleep(0.5)

        yield f"data: {json.dumps(task, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


async def _run_backtest_task(task_id: str, params: dict):
    """后台执行回测。"""
    task = _backtest_tasks[task_id]
    progress_event = {"done": False}

    import threading

    def _heartbeat():
        p = 30
        while not progress_event["done"]:
            p = min(p + 2, 85)
            task["progress"] = p
            task["stage"] = f"运行回测中… {p}%"
            import time
            time.sleep(2)

    heartbeat = threading.Thread(target=_heartbeat, daemon=True)

    # 审计信息
    audit = {
        "task_id": task_id,
        "code_version": _code_version(),
        "data_version": _data_version(),
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }

    # 参数提取
    universe_type = params.get("universe", "etf")
    protocol_path_str = params.get("protocol")
    strategy_type = params.get("strategy", "rotation")

    audit["protocol_path"] = protocol_path_str
    audit["universe_type"] = universe_type

    try:
        from quant.backtest.runner import run_backtest
        from quant.config import load_costs, load_universe
        from quant.market import MarketData

        task["stage"] = "加载数据"
        task["progress"] = 10

        # 根据 universe 类型加载对应的标的池
        if universe_type == "stock":
            universe_path = paths.config_dir() / "universe_stock.toml"
            if not universe_path.exists():
                raise ValueError("标的池配置文件不存在：universe_stock.toml")
            universe = load_universe(universe_path)
        else:
            universe = load_universe()
        costs = load_costs()

        audit["universe"] = {
            "symbols": universe.symbols,
            "benchmark": universe.benchmark,
        }
        audit["costs"] = {
            "slippage_rate": costs.slippage_rate,
            "fees": {
                kind: {
                    "commission_rate": fee.commission_rate,
                    "commission_min": fee.commission_min,
                    "stamp_duty_rate": fee.stamp_duty_rate,
                    "transfer_fee_rate": fee.transfer_fee_rate,
                }
                for kind, fee in costs.fees.items()
            },
        }

        task["stage"] = "构建策略"
        task["progress"] = 20

        strategy_params = {
            "lookback": params.get("lookback", 60),
            "top_k": params.get("top_k", 2),
            "min_momentum": params.get("min_momentum", 0.0),
            "frequency": params.get("frequency", "weekly"),
            "weighting": params.get("weighting", "equal"),
        }

        # 动态选择策略构建函数
        if strategy_type == "stock_rotation" or universe_type == "stock":
            from quant.strategy.stock_rotation import build as strategy_build
        else:
            from quant.strategy.etf_rotation import build as strategy_build

        strategy = strategy_build(universe.symbols, strategy_params)
        audit["strategy"] = strategy_params

        task["stage"] = "运行回测"
        task["progress"] = 30

        start = pd.Timestamp(params.get("start_date", "2020-01-01"))
        end = pd.Timestamp(params.get("end_date", str(date.today())))
        # 股票默认初始资金更高（股票需要 100 股一手，2 万不够买一手茅台）
        default_cash = 200000.0 if universe_type == "stock" else 20000.0
        initial_cash = params.get("initial_cash", default_cash)
        audit["start"] = str(start.date())
        audit["end"] = str(end.date())
        audit["initial_cash"] = initial_cash

        loop = asyncio.get_event_loop()

        def _run():
            market = MarketData.load(universe, until=end)
            return run_backtest(market, universe, costs, strategy, start, end, initial_cash)

        heartbeat.start()
        result = await loop.run_in_executor(None, _run)
        progress_event["done"] = True

        task["stage"] = "计算指标"
        task["progress"] = 90

        summary = result.summary()
        nav = result.nav

        task["status"] = "done"
        task["progress"] = 100
        task["stage"] = "完成"

        result_data = {
            "metrics": {
                "annual_return": summary.get("annual_return", 0),
                "annual_volatility": summary.get("annual_volatility", 0),
                "sharpe": summary.get("sharpe", 0),
                "max_drawdown": summary.get("max_drawdown", 0),
                "calmar": summary.get("calmar", 0),
                "total_return": summary.get("total_return", 0),
                "annual_turnover": summary.get("annual_turnover", 0),
                "total_fees": summary.get("total_fees", 0),
                "fees_per_year_pct": summary.get("fees_per_year_pct", 0),
                "trades": summary.get("trades", 0),
                "days": summary.get("days", 0),
                "rejected_orders": summary.get("rejected_orders", 0),
                "dividends": summary.get("dividends", 0),
                "final_equity": summary.get("final_equity", initial_cash),
            },
            "nav": [{"date": str(d.date()), "value": v} for d, v in nav.items()],
            "params": strategy_params,
            "start": str(start.date()),
            "end": str(end.date()),
            "initial_cash": initial_cash,
        }

        task["result"] = result_data
        audit["completed_at"] = datetime.now().isoformat(timespec="seconds")
        audit["status"] = "done"

        # 持久化到磁盘
        record = {"audit": audit, "result": result_data, "status": "done"}
        _save_backtest_record(task_id, record)

    except Exception as e:
        progress_event["done"] = True
        task["status"] = "error"
        task["stage"] = f"失败：{type(e).__name__}"
        task["result"] = {"error": str(e)}
        audit["completed_at"] = datetime.now().isoformat(timespec="seconds")
        audit["status"] = "error"
        audit["error"] = str(e)
        record = {"audit": audit, "result": {"error": str(e)}, "status": "error"}
        _save_backtest_record(task_id, record)


# ===== 历史回测查询 =====

@router.get("/backtests")
async def list_backtests(limit: int = 50):
    """列出历史回测记录（从磁盘加载）。"""
    records = _list_backtest_records()
    # 只返回摘要，不返回完整 nav
    summaries = []
    for r in records[:limit]:
        audit = r.get("audit", {})
        result = r.get("result", {})
        metrics = result.get("metrics", {})
        summaries.append({
            "task_id": audit.get("task_id"),
            "time": audit.get("completed_at", audit.get("started_at", "")),
            "status": r.get("status", "unknown"),
            "start": audit.get("start", ""),
            "end": audit.get("end", ""),
            "params": audit.get("strategy", {}),
            "metrics": {
                "annual_return": metrics.get("annual_return", 0),
                "sharpe": metrics.get("sharpe", 0),
                "max_drawdown": metrics.get("max_drawdown", 0),
                "final_equity": metrics.get("final_equity", 0),
                "trades": metrics.get("trades", 0),
            },
            "code_version": audit.get("code_version", ""),
        })
    return {"backtests": summaries, "count": len(summaries)}


@router.get("/backtests/{task_id}")
async def get_backtest_detail(task_id: str):
    """获取单次回测的完整记录（含审计链）。"""
    record = _load_backtest_record(task_id)
    if not record:
        return {"error": "回测记录不存在"}
    return record


@router.get("/trials")
async def list_trials():
    """试验日志（research protocol 的 trials.jsonl）。"""
    try:
        from quant.research.protocol import read_trials
        trials = read_trials()
        trials.reverse()
        return {"trials": trials, "count": len(trials)}
    except Exception as e:
        return {"trials": [], "error": str(e)}


@router.get("/protocol")
async def get_protocol(path: str | None = None):
    """研究规程。支持 ?path= 查询参数指定规程文件名（如 research_stock.toml）。"""
    try:
        from quant import paths as qpaths
        from quant.research.protocol import load_protocol

        # 安全校验：只允许 config/ 目录下的已知规程文件
        if path:
            # 只取文件名，忽略目录部分，防止路径穿越
            safe_name = Path(path).name
            protocol_path = qpaths.config_dir() / safe_name
            # 验证最终路径确实在 config 目录内
            if not protocol_path.resolve().is_relative_to(qpaths.config_dir().resolve()):
                return {"error": "规程路径必须在 config/ 目录内"}
            if not protocol_path.exists():
                return {"error": f"规程文件不存在：{safe_name}"}
        else:
            protocol_path = None  # 使用默认规程
        protocol = load_protocol(protocol_path)
        return {
            "periods": {
                name: {"start": str(s.date()), "end": str(e.date())}
                for name, (s, e) in protocol.periods.items()
            },
            "holdout_start": str(protocol.holdout_start.date()),
            "grid": protocol.grid,
            "min_sharpe_ratio_vs_design": protocol.min_sharpe_ratio_vs_design,
            "initial_cash": protocol.initial_cash,
            "frequency": protocol.frequency,
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/universes")
async def list_universes():
    """返回可用的标的池列表。"""
    return {
        "universes": [
            {"id": "etf", "name": "ETF"},
            {"id": "stock", "name": "股票"},
        ]
    }


# ===== 策略、调仓日程、因子分析 =====


@router.get("/strategies")
async def list_strategies():
    """列出可用的策略类型及其参数。"""
    try:
        from quant.strategy import etf_rotation as strategies

        result = []
        for kind, cls in strategies.TYPES.items():
            params = []
            for name, (default, desc) in cls.PARAMS.items():
                params.append({
                    "name": name,
                    "default": "（必填）" if default is None else str(default),
                    "description": desc,
                })
            result.append({
                "type": kind,
                "name": cls.title,
                "params": params,
            })
        return {"strategies": result}
    except Exception as e:
        return {"error": str(e)}


@router.get("/schedule")
async def show_schedule(
    frequency: str = "weekly",
    start: str | None = None,
    end: str | None = None,
):
    """列出一段时间里的信号日和对应的执行日。"""
    try:
        from datetime import date, timedelta

        import pandas as pd

        from quant.data import calendar
        from quant.strategy import schedule

        today = date.today()
        first = pd.Timestamp(start) if start else pd.Timestamp(today)
        last = pd.Timestamp(end) if end else first + pd.Timedelta(days=60)

        parsed = schedule.parse(frequency)
        found = schedule.preview(frequency, first, last)

        days_out = []
        for day in found.days:
            try:
                trade = str(calendar.next_trading_day(day.date()))
            except calendar.CalendarError:
                trade = "超出交易日历"
            days_out.append({
                "signal_date": str(day.date()),
                "weekday": "一二三四五六日"[day.weekday()],
                "execution_date": trade,
            })

        return {
            "frequency": frequency,
            "description": parsed.describe(),
            "start": str(first.date()),
            "end": str(last.date()),
            "signal_days": days_out,
            "count": len(days_out),
            "undecided": [str(d.date()) for d in found.undecided],
            "known_until": str(found.known_until.date()) if found.known_until else None,
            "cut": found.cut,
        }
    except Exception as e:
        return {"error": str(e)}


@router.post("/factor-ic")
async def factor_ic(params: dict):
    """计算因子的 IC / ICIR / 分层收益。"""
    try:
        import numpy as np
        import pandas as pd

        from quant.research import factors

        factor_name = params.get("factor", "demo")
        period = int(params.get("period", 5))
        quantiles = int(params.get("quantiles", 5))

        # 目前只提供 demo 因子
        if factor_name != "demo":
            return {
                "error": "目前只支持 demo 因子，用于演示。接入真实因子请等待后续开发。"
            }

        # 生成示例数据
        np.random.seed(42)
        dates = pd.bdate_range("2024-01-01", periods=60)
        symbols = [f"S{i:02d}" for i in range(20)]

        base_prices = np.linspace(10, 100, 20)
        returns = np.random.randn(60, 20) * 0.02
        prices_array = base_prices * np.cumprod(1 + returns, axis=0)
        prices = pd.DataFrame(prices_array, index=dates, columns=symbols)

        # 构造示例因子
        factor_values = []
        for i, _date in enumerate(dates):
            if i + period + 1 < len(dates):
                future_ret = prices.iloc[i + period + 1] / prices.iloc[i + 1] - 1
                f = future_ret.values + np.random.randn(20) * 0.05
            else:
                f = np.random.randn(20)
            factor_values.append(f)

        index = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])
        factor = pd.Series(np.array(factor_values).flatten(), index=index)

        # 计算 IC / ICIR / 分层收益
        ic_series = factors.calculate_ic(factor, prices, period=period)
        icir = factors.calculate_icir(ic_series)
        quantile_returns = factors.calculate_quantile_returns(
            factor, prices, quantiles=quantiles, period=period
        )

        # 汇总统计
        ic_valid = ic_series.dropna()
        ic_stats = {
            "valid_days": int(len(ic_valid)),
            "mean": float(ic_valid.mean()) if len(ic_valid) > 0 else None,
            "std": float(ic_valid.std()) if len(ic_valid) > 0 else None,
            "icir": float(icir) if not pd.isna(icir) else None,
            "positive_ratio": float((ic_valid > 0).mean()) if len(ic_valid) > 0 else None,
        }

        # IC 时间序列
        ic_ts = [
            {"date": str(d.date()), "ic": float(v) if not pd.isna(v) else None}
            for d, v in ic_series.items()
        ]

        # 分层平均收益
        quantile_summary = []
        if len(quantile_returns) > 0:
            for col in quantile_returns.columns:
                avg = quantile_returns[col].mean()
                quantile_summary.append({
                    "quantile": col,
                    "avg_return": float(avg) if not pd.isna(avg) else None,
                })

        return {
            "factor": factor_name,
            "period": period,
            "quantiles": quantiles,
            "ic_stats": ic_stats,
            "ic_series": ic_ts,
            "quantile_returns": quantile_summary,
        }
    except Exception as e:
        return {"error": str(e)}
