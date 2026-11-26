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
    import os
    import sys

    from quant import __version__

    # 计算数据目录大小
    data_dir = qpaths.data_dir()
    data_size = 0
    if data_dir.exists():
        for f in data_dir.rglob("*"):
            if f.is_file():
                try:
                    data_size += f.stat().st_size
                except OSError:
                    pass

    # 最近一次运行
    last_run_info = None
    try:
        from quant.ops import stages

        last_run = stages.latest_run()
        if last_run is not None:
            payload, note = stages.read_run_or_note(last_run)
            if payload is not None:
                last_run_info = {
                    "file": last_run.name,
                    "date": payload.get("date"),
                    "command": payload.get("command"),
                    "started_at": payload.get("started_at"),
                    "exit_code": payload.get("exit"),
                    "stages_count": len(payload.get("stages", [])),
                }
            else:
                last_run_info = {"error": note}
    except Exception:
        pass

    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "project_root": str(qpaths.project_root()),
        "data_dir": str(data_dir),
        "data_dir_size_mb": round(data_size / (1024 * 1024), 2),
        "quant_home": os.environ.get("QUANT_HOME", str(qpaths.project_root())),
        "today": str(date.today()),
        "last_run": last_run_info,
    }


# ===== 运维端点 =====


@router.get("/daily-log")
async def daily_log(date_str: str = None, limit: int = 10):
    """每日运行日志。"""
    try:
        from quant.ops import stages

        target = date_str  # 如果给了日期就只查那天
        runs_list = []

        if target:
            runs = stages.runs_for_day(target)
        else:
            runs = stages.all_runs()
            runs = runs[-limit:]  # 默认取最近 N 次

        for path in runs:
            payload, note = stages.read_run_or_note(path)
            if payload is None:
                runs_list.append({"file": path.name, "error": note})
                continue
            runs_list.append({
                "file": path.name,
                "date": payload.get("date"),
                "command": payload.get("command"),
                "started_at": payload.get("started_at"),
                "exit_code": payload.get("exit"),
                "stages": payload.get("stages", []),
            })

        return {"runs": runs_list, "count": len(runs_list)}
    except Exception as e:
        return {"error": str(e)}


@router.post("/pre-market")
async def pre_market_check(date_str: str = None):
    """盘前检查（只读）。"""
    try:
        from datetime import date as date_cls

        from quant.data import calendar
        from quant.ops import alerts, stages

        target = date_cls.fromisoformat(date_str) if date_str else date_cls.today()
        checks = []
        needs_action = False

        def add(name: str, status: str, message: str):
            nonlocal needs_action
            checks.append({"check": name, "status": status, "message": message})
            needs_action |= status not in ("ok", "not_run")

        # 1. 交易日检查
        try:
            calendar.require_covered(target)
            trading = calendar.is_trading_day(target)
        except calendar.CalendarError as exc:
            add("交易日", "unknown", f"交易日历查不到 {target}：{exc}")
            return {"checks": checks, "needs_action": needs_action, "trading": False}

        if not trading:
            add("交易日", "ok", f"{target} 不是交易日，今天没有要处理的事")
            return {"checks": checks, "needs_action": False, "trading": False}

        add("交易日", "ok", f"{target} 是交易日")

        # 2. 上次运行检查
        last_run = stages.latest_run()
        if last_run is None:
            add(
                "上次运行",
                "not_run",
                "还没有任何阶段记录，跑一次 quant run-daily 就有了",
            )
        else:
            payload, note = stages.read_run_or_note(last_run)
            if payload is None:
                add("上次运行", "attention", f"最近一份阶段记录读不出来：{note}")
            elif payload.get("exit") is None:
                add(
                    "上次运行",
                    "attention",
                    f"{last_run.name} 那次没跑完，退出码没写（跑 quant daily-log 看详情）",
                )
            elif payload.get("exit"):
                add(
                    "上次运行",
                    "attention",
                    f"{last_run.name} 那次退出码 {payload.get('exit')}（看 daily-log 与告警）",
                )
            else:
                add("上次运行", "ok", f"{last_run.name} 那次跑完了，退出码 0")

        # 3. 未确认告警检查
        unacked = [row for row in alerts.list_alerts() if row.level == "error"]
        if unacked:
            add(
                "未确认告警",
                "attention",
                "；".join(f"{row.id} {row.title}" for row in unacked[:3])[:300],
            )
        else:
            add("未确认告警", "ok", "没有未确认的 error 级别告警")

        # 4. 数据新鲜度
        raw_dir = qpaths.raw_dir() / "daily"
        data_fresh = False
        if raw_dir.exists():
            import datetime as dt

            for source_dir in raw_dir.iterdir():
                if source_dir.is_dir():
                    files = list(source_dir.glob("*.parquet"))
                    if files:
                        latest = max(f.stat().st_mtime for f in files)
                        latest_date = dt.date.fromtimestamp(latest)
                        # 数据是最近 3 天内的就认为新鲜
                        if (target - latest_date).days <= 3:
                            data_fresh = True
                            break
        if data_fresh:
            add("数据新鲜度", "ok", "数据目录有近 3 天内的更新")
        else:
            add("数据新鲜度", "attention", "数据超过 3 天没有更新，考虑运行 quant fetch")

        return {
            "checks": checks,
            "needs_action": needs_action,
            "trading": True,
            "date": str(target),
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/control")
async def get_control():
    """控制面当前设置。"""
    try:
        from quant import control

        ctrl = control.load()
        return {
            "master_enabled": ctrl.master,
            "stages": {
                "fetch": ctrl.fetch,
                "advance": ctrl.advance,
                "signal": ctrl.signal,
                "execution": ctrl.execution,
                "report": ctrl.report,
            },
            "accounts": ctrl.accounts,
            "control_file": str(control.control_path()),
            "file_exists": control.control_path().exists(),
        }
    except Exception as e:
        return {"error": str(e)}
