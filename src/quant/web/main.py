"""FastAPI 应用。"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, FileSystemLoader

WEB_DIR = Path(__file__).parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"


def create_app() -> FastAPI:
    """创建 FastAPI 应用。"""
    app = FastAPI(title="量化控制面板", docs_url="/api/docs")
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    # 禁用模板缓存以避免 unhashable type 错误
    templates = Jinja2Templates(
        directory=TEMPLATES_DIR,
    )
    templates.env.cache_size = 0

    # 注册路由（传入共享的 templates 实例）
    from quant.web.pages import dashboard, data, research, accounts, ops

    for module in (dashboard, data, research, accounts, ops):
        module.templates = templates
        app.include_router(module.router)

    return app
