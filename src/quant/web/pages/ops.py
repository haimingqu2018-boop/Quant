"""运维域页面。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")
templates.env.cache_size = 400


@router.get("/ops/alerts")
async def ops_alerts(request: Request):
    """告警中心。"""
    alerts = []
    try:
        from quant.ops.alerts import read_alerts
        alerts = read_alerts()
    except Exception:
        pass

    return templates.TemplateResponse(
        request,
        "pages/ops_alerts.html",
        {
            "page_title": "告警中心",
            "current_domain": "ops",
            "current_page": "alerts",
            "alerts": alerts,
            "alert_count": len([a for a in alerts if a.get("level") == "error"]),
        },
    )


@router.get("/ops/stages")
async def ops_stages(request: Request):
    """运行日志。"""
    return templates.TemplateResponse(
        request,
        "pages/ops_stages.html",
        {
            "page_title": "运行日志",
            "current_domain": "ops",
            "current_page": "stages",
        },
    )


@router.get("/ops/settings")
async def ops_settings(request: Request):
    """系统设置。"""
    return templates.TemplateResponse(
        request,
        "pages/ops_settings.html",
        {
            "page_title": "系统设置",
            "current_domain": "ops",
            "current_page": "settings",
        },
    )


@router.get("/ops/securities")
async def ops_securities(request: Request):
    """证券管理。"""
    return templates.TemplateResponse(
        request,
        "pages/ops_securities.html",
        {
            "page_title": "证券管理",
            "current_domain": "ops",
            "current_page": "securities",
        },
    )
