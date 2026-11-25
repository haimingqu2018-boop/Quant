"""总览页。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from quant.web.help_content import PAGE_HELP
from quant.web.logging_config import get_logger

logger = get_logger("dashboard")
router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")
templates.env.cache_size = 400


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
        },
    )
