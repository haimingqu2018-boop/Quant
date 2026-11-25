"""数据域页面。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from quant.web.help_content import PAGE_HELP
from quant.web.logging_config import get_logger

logger = get_logger("data")
router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")
templates.env.cache_size = 400


@router.get("/data")
async def data_overview(request: Request):
    """数据概览。"""
    # 模板通过 JS fetch /api/data/health 获取数据，Python 端无需构建 source_cards
    return templates.TemplateResponse(
        request,
        "pages/data_overview.html",
        {
            "page_title": "数据概览",
            "current_domain": "data",
            "current_page": "overview",
        },
    )


@router.get("/data/update")
async def data_update_page(request: Request):
    """数据更新页。"""
    logger.info("数据更新页被访问")
    return templates.TemplateResponse(
        request,
        "pages/data_update.html",
        {
            "page_title": "数据更新",
            "current_domain": "data",
            "current_page": "update",
            "page_key": "data_update",
            "help_items": PAGE_HELP,
        },
    )


@router.get("/data/symbols")
async def data_symbols_page(request: Request):
    """证券浏览页。"""
    # 模板通过 JS fetch /api/data/symbols 获取数据，Python 端无需构建 symbols
    return templates.TemplateResponse(
        request,
        "pages/data_symbols.html",
        {
            "page_title": "证券浏览",
            "current_domain": "data",
            "current_page": "symbols",
        },
    )


@router.get("/data/calendar")
async def data_calendar_page(request: Request):
    """交易日历页。"""
    return templates.TemplateResponse(
        request,
        "pages/data_calendar.html",
        {
            "page_title": "交易日历",
            "current_domain": "data",
            "current_page": "calendar",
        },
    )
