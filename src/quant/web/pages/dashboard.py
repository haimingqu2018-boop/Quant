"""总览页。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from quant.web.help_content import PAGE_HELP, get_page_help
from quant.web.logging_config import get_logger

logger = get_logger("dashboard")
router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")
templates.env.cache_size = 400


@dataclass
class StatusInfo:
    value: str
    subtitle: str
    status: str = "ok"  # ok | warn | bad


@dataclass
class TodoItem:
    text: str
    status: str = "pending"  # done | pending | todo
    link: str | None = None


def _get_data_status() -> StatusInfo:
    """获取数据状态。"""
    try:
        from quant.data import health as data_health
        from quant.web.dependencies import get_universe

        universe = get_universe()
        today = date.today()
        report = data_health.check_all_sources([*universe.symbols, universe.benchmark], today)
        healthy_count = sum(1 for h in report.values() if h.healthy)
        total = len(report)

        if healthy_count == total:
            return StatusInfo(f"✓ {total} 源正常", "今天已更新", "ok")
        elif healthy_count > 0:
            return StatusInfo(f"⚠ {healthy_count}/{total}", "部分来源异常", "warn")
        else:
            return StatusInfo("✗ 全部异常", "需要检查", "bad")
    except Exception:
        return StatusInfo("? 未知", "尚未初始化", "warn")


def _get_account_status() -> StatusInfo:
    """获取账户状态。"""
    try:
        from quant.paper.ledger import account_dir
        import json

        accounts = []
        base = account_dir("")
        if base.parent.exists():
            for d in base.parent.iterdir():
                if d.is_dir() and (d / "account.json").exists():
                    accounts.append(d.name)

        if accounts:
            return StatusInfo(f"{len(accounts)} 个", "点击查看详情", "ok")
        else:
            return StatusInfo("0", "还没有账户", "warn")
    except Exception:
        return StatusInfo("? 未知", "尚未初始化", "warn")


def _get_alert_status() -> StatusInfo:
    """获取告警状态。"""
    try:
        from quant.ops.alerts import read_alerts

        alerts = read_alerts()
        error_count = sum(1 for a in alerts if a.get("level") == "error")

        if error_count > 0:
            return StatusInfo(f"{error_count}", "需要处理", "bad")
        elif alerts:
            return StatusInfo(f"{len(alerts)}", "有提醒", "warn")
        else:
            return StatusInfo("0", "无需处理", "ok")
    except Exception:
        return StatusInfo("0", "无需处理", "ok")


def _get_calendar_status() -> StatusInfo:
    """获取日历状态。"""
    try:
        from quant.data import calendar
        from quant.strategy.schedule import parse, Schedule

        today = date.today()
        cal = calendar.load()
        is_td = calendar.is_trading_day(today)

        if not is_td:
            return StatusInfo("休息日", f"{today:%m-%d} 非交易日", "ok")

        # 检查是否是信号日（默认周度）
        try:
            schedule = parse("weekly")
            import pandas as pd

            is_signal = schedule.is_signal_day(pd.Timestamp(today))
            if is_signal:
                return StatusInfo("信号日", f"{today:%m-%d} 周度调仓", "warn")
            else:
                return StatusInfo("交易日", f"{today:%m-%d}", "ok")
        except Exception:
            return StatusInfo("交易日", f"{today:%m-%d}", "ok")
    except Exception:
        return StatusInfo("? 未知", "日历未加载", "warn")


def _get_todo_items() -> list[TodoItem]:
    """获取待办事项。"""
    items = []

    # 数据更新
    try:
        from quant.data import calendar

        if calendar.is_trading_day(date.today()):
            items.append(TodoItem("更新数据", "pending", "/data/update"))
        else:
            items.append(TodoItem("更新数据", "done"))
    except Exception:
        items.append(TodoItem("更新数据", "pending", "/data/update"))

    # 调仓清单
    try:
        from quant.paper.ledger import account_dir

        base = account_dir("")
        if base.parent.exists():
            for d in base.parent.iterdir():
                if d.is_dir() and (d / "account.json").exists():
                    items.append(TodoItem(f"查看 {d.name} 清单", "pending", f"/accounts/{d.name}/ticket"))
                    break
    except Exception:
        pass

    # 导入成交
    items.append(TodoItem("导入成交（收盘后）", "todo"))

    return items


@router.get("/")
async def dashboard(request: Request):
    """总览页。"""
    logger.info("总览页被访问")
    return templates.TemplateResponse(
        request,
        "pages/dashboard.html",
        {
            "page_title": "总览",
            "current_domain": "dashboard",
            "page_key": "dashboard",
            "help_items": PAGE_HELP,
            "data_status": _get_data_status(),
            "account_status": _get_account_status(),
            "alert_status": _get_alert_status(),
            "calendar_status": _get_calendar_status(),
            "todo_items": _get_todo_items(),
        },
    )
