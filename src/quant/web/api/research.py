"""研究域 API。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import date

import pandas as pd
from fastapi import APIRouter
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/api/research", tags=["research"])

# 后台任务
_backtest_tasks: dict[str, dict] = {}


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
    """查询回测进度。"""
    task = _backtest_tasks.get(task_id)
    if not task:
        return {"error": "任务不存在", "status": "not_found"}
    return task


@router.get("/backtest/{task_id}/stream")
async def stream_backtest_progress(task_id: str):
    """SSE 流：实时推送回测进度。"""
    async def event_stream():
        task = _backtest_tasks.get(task_id)
        if not task:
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

    try:
        from quant.backtest.runner import run_backtest
        from quant.config import load_universe, load_costs
        from quant.market import MarketData
        from quant.strategy.etf_rotation import build

        task["stage"] = "加载数据"
        task["progress"] = 10

        universe = load_universe()
        costs = load_costs()

        task["stage"] = "构建策略"
        task["progress"] = 20

        strategy_params = {
            "lookback": params.get("lookback", 60),
            "top_k": params.get("top_k", 2),
            "min_momentum": params.get("min_momentum", 0.0),
            "frequency": params.get("frequency", "weekly"),
            "weighting": params.get("weighting", "equal"),
        }
        strategy = build(universe.symbols, strategy_params)

        task["stage"] = "运行回测"
        task["progress"] = 30

        start = pd.Timestamp(params.get("start_date", "2020-01-01"))
        end = pd.Timestamp(params.get("end_date", str(date.today())))
        initial_cash = params.get("initial_cash", 20000.0)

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
        task["result"] = {
            "metrics": {
                "annual_return": summary.get("annual_return", 0),
                "annual_volatility": summary.get("annual_volatility", 0),
                "sharpe": summary.get("sharpe", 0),
                "max_drawdown": summary.get("max_drawdown", 0),
                "calmar": summary.get("calmar", 0),
                "total_return": summary.get("total_return", 0),
                "annual_turnover": summary.get("annual_turnover", 0),
                "total_fees": summary.get("total_fees", 0),
                "trades": summary.get("trades", 0),
                "days": summary.get("days", 0),
            },
            "nav": [{"date": str(d.date()), "value": v} for d, v in nav.items()],
            "params": strategy_params,
            "start": str(start.date()),
            "end": str(end.date()),
            "initial_cash": initial_cash,
            "final_equity": summary.get("final_equity", initial_cash),
        }
    except Exception as e:
        progress_event["done"] = True
        task["status"] = "error"
        task["stage"] = f"失败：{type(e).__name__}"
        task["result"] = {"error": str(e)}


@router.get("/trials")
async def list_trials():
    """试验日志。"""
    try:
        from quant.research.protocol import read_trials

        trials = read_trials()
        trials.reverse()
        return {"trials": trials, "count": len(trials)}
    except Exception as e:
        return {"trials": [], "error": str(e)}


@router.get("/protocol")
async def get_protocol():
    """研究规程。"""
    try:
        from quant.research.protocol import load_protocol

        protocol = load_protocol()
        return {
            "periods": {
                name: {"start": str(s.date()), "end": str(e.date())}
                for name, (s, e) in protocol.periods.items()
            },
            "holdout_start": str(protocol.holdout_start.date()),
            "grid": protocol.grid,
            "min_sharpe_ratio_vs_design": protocol.min_sharpe_ratio_vs_design,
            "initial_cash": protocol.initial_cash,
        }
    except Exception as e:
        return {"error": str(e)}
