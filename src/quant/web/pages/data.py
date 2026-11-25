"""数据域页面。"""

from __future__ import annotations

from datetime import date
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
    source_cards = []
    try:
        from quant.data import health as data_health
        from quant.web.dependencies import get_universe

        universe = get_universe()
        today = date.today()
        report = data_health.check_all_sources([*universe.symbols, universe.benchmark], today)

        for name, h in report.items():
            source_cards.append({
                "name": name,
                "completeness": f"{h.completeness:.1%}",
                "staleness": f"{h.staleness_days} 天前" if h.staleness_days > 0 else "今天",
                "status": "ok" if h.healthy else "warn",
                "problem_count": len(h.problem_symbols),
            })
    except Exception:
        source_cards = [
            {"name": s, "completeness": "?", "staleness": "未知", "status": "warn", "problem_count": 0}
            for s in ["tdx", "sina", "tencent", "baostock"]
        ]

    return templates.TemplateResponse(
        request,
        "pages/data_overview.html",
        {
            "page_title": "数据概览",
            "current_domain": "data",
            "current_page": "overview",
            "source_cards": source_cards,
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
    symbols = []
    kind_names = {"fund": "基金", "stock": "股票", "cbond": "可转债", "index": "指数"}
    try:
        import pandas as pd

        from quant.data import update as data_update
        from quant.web.dependencies import get_universe

        universe = get_universe()

        # 读取证券名称
        names = {}
        sec_path = data_update.securities_path()
        if sec_path.exists():
            sec_df = pd.read_parquet(sec_path)
            names = dict(zip(sec_df["symbol"], sec_df["name"], strict=False))

        for s in universe.symbols:
            kind = universe.kind_of(s)
            symbols.append({
                "symbol": s,
                "name": names.get(s, ""),
                "kind": kind,
                "kind_cn": kind_names.get(kind, kind),
                "asset_class": universe.instruments[s].asset_class,
                "t0": universe.instruments[s].t0,
            })
    except Exception:
        pass

    return templates.TemplateResponse(
        request,
        "pages/data_symbols.html",
        {
            "page_title": "证券浏览",
            "current_domain": "data",
            "current_page": "symbols",
            "symbols": symbols,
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
