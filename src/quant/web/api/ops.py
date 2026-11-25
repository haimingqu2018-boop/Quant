"""运维域 API。"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter

from quant import paths as qpaths

router = APIRouter(prefix="/api/ops", tags=["ops"])


@router.get("/alerts")
async def list_alerts(level: str = None, limit: int = 50):
    """告警列表。"""
    try:
        from quant.ops.alerts import read_alerts

        alerts = read_alerts()
        if level:
            alerts = [a for a in alerts if a.get("level") == level]
        alerts = alerts[-limit:]
        alerts.reverse()  # 最新在前
        return {"alerts": alerts, "count": len(alerts)}
    except Exception as e:
        return {"alerts": [], "error": str(e)}


@router.post("/alerts/{index}/ack")
async def acknowledge_alert(index: int):
    """确认告警。"""
    # TODO: 实现告警确认持久化
    return {"status": "ok", "index": index}


@router.get("/stages")
async def list_stages(date_str: str = None, limit: int = 30):
    """运行阶段日志。"""
    try:
        runs_dir = qpaths.runs_dir()
        stages = []

        if runs_dir.exists():
            run_files = sorted(runs_dir.glob("daily/*.json"), reverse=True)
            for f in run_files[:limit]:
                import json

                with open(f) as fh:
                    data = json.load(fh)
                stages.append({
                    "date": f.stem,
                    "phases": data.get("phases", {}),
                    "status": data.get("status", "unknown"),
                })

        return {"stages": stages, "count": len(stages)}
    except Exception as e:
        return {"stages": [], "error": str(e)}


@router.get("/settings/universe")
async def get_universe_settings():
    """标的池配置。"""
    try:
        from quant.web.dependencies import get_universe

        universe = get_universe()
        return {
            "symbols": [
                {
                    "symbol": s,
                    "kind": universe.instruments[s].kind,
                    "asset_class": universe.instruments[s].asset_class,
                    "t0": universe.instruments[s].t0,
                }
                for s in universe.symbols
            ],
            "benchmark": universe.benchmark,
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/settings/costs")
async def get_cost_settings():
    """费率配置。"""
    try:
        from quant.web.dependencies import get_costs

        costs = get_costs()
        return {
            "fees": {
                kind: {
                    "commission_rate": fee.commission_rate,
                    "commission_min": fee.commission_min,
                    "stamp_duty_rate": fee.stamp_duty_rate,
                    "transfer_fee_rate": fee.transfer_fee_rate,
                }
                for kind, fee in costs.fees.items()
            },
            "slippage_rate": costs.slippage_rate,
            "max_participation": costs.max_participation,
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/settings/risk")
async def get_risk_settings():
    """风控配置。"""
    try:
        from quant.execution.ticket import load_risk

        limits = load_risk()
        return {
            "trading_enabled": limits.trading_enabled,
            "max_order_amount": limits.max_order_amount,
            "max_orders": limits.max_orders,
            "max_drawdown_pause": limits.max_drawdown_pause,
            "cash_tolerance": limits.cash_tolerance,
            "max_order_pct": limits.max_order_pct,
            "max_turnover_pct": limits.max_turnover_pct,
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/system-info")
async def get_system_info():
    """系统信息。"""
    import sys

    from quant import __version__

    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "project_root": str(qpaths.project_root()),
        "data_dir": str(qpaths.data_dir()),
        "today": str(date.today()),
    }
