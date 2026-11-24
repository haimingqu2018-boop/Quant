"""策略研究域页面。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")
templates.env.cache_size = 0


@router.get("/research")
async def research_overview(request: Request):
    """研究概览。"""
    return templates.TemplateResponse(
        request,
        "pages/research_overview.html",
        {
            "page_title": "研究概览",
            "current_domain": "research",
            "current_page": "overview",
        },
    )


@router.get("/research/backtest")
async def research_backtest_page(request: Request):
    """运行回测页。"""
    return templates.TemplateResponse(
        request,
        "pages/research_backtest.html",
        {
            "page_title": "运行回测",
            "current_domain": "research",
            "current_page": "backtest",
        },
    )


@router.get("/research/grid")
async def research_grid_page(request: Request):
    """参数网格页。"""
    return templates.TemplateResponse(
        request,
        "pages/research_grid.html",
        {
            "page_title": "参数网格",
            "current_domain": "research",
            "current_page": "grid",
        },
    )


@router.get("/research/trials")
async def research_trials_page(request: Request):
    """试验日志页。"""
    trials = []
    try:
        from quant.research.protocol import read_trials
        trials = read_trials()
        trials.reverse()  # 最新的在前
    except Exception:
        pass

    return templates.TemplateResponse(
        request,
        "pages/research_trials.html",
        {
            "page_title": "试验日志",
            "current_domain": "research",
            "current_page": "trials",
            "trials": trials,
        },
    )


@router.get("/research/inference")
async def research_inference_page(request: Request):
    """统计推断页。"""
    return templates.TemplateResponse(
        request,
        "pages/research_inference.html",
        {
            "page_title": "统计推断",
            "current_domain": "research",
            "current_page": "inference",
        },
    )
