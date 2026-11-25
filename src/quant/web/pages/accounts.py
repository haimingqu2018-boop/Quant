"""账户域页面。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from quant.web.help_content import PAGE_HELP
from quant.web.logging_config import get_logger

logger = get_logger("accounts")
router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")
templates.env.cache_size = 400


@router.get("/accounts")
async def accounts_list(request: Request):
    """账户列表。"""
    accounts = []
    try:
        import json

        from quant import paths as qpaths

        base = qpaths.accounts_dir()
        if base.exists():
            for d in sorted(base.iterdir()):
                if d.is_dir() and (d / "account.json").exists():
                    with open(d / "account.json") as f:
                        config = json.load(f)
                    accounts.append({
                        "name": d.name,
                        "mode": config.get("mode", "paper"),
                        "strategy": config.get("strategy", {}).get("type", "rotation"),
                        "initial_cash": config.get("initial_cash", 0),
                    })
    except Exception:
        pass

    return templates.TemplateResponse(
        request,
        "pages/accounts_list.html",
        {
            "page_title": "账户",
            "current_domain": "accounts",
            "page_key": "accounts_list",
            "help_items": PAGE_HELP,
            "accounts": accounts,
        },
    )


@router.get("/accounts/{name}")
async def account_detail(request: Request, name: str):
    """账户详情。"""
    return templates.TemplateResponse(
        request,
        "pages/account_detail.html",
        {
            "page_title": f"账户 {name}",
            "current_domain": "accounts",
            "account_name": name,
        },
    )


@router.get("/accounts/{name}/ticket")
async def account_ticket(request: Request, name: str):
    """调仓清单。"""
    return templates.TemplateResponse(
        request,
        "pages/account_ticket.html",
        {
            "page_title": f"调仓清单 {name}",
            "current_domain": "accounts",
            "account_name": name,
        },
    )


@router.get("/accounts/{name}/actions")
async def account_actions(request: Request, name: str):
    """账户操作。"""
    return templates.TemplateResponse(
        request,
        "pages/account_actions.html",
        {
            "page_title": f"操作 {name}",
            "current_domain": "accounts",
            "account_name": name,
        },
    )
