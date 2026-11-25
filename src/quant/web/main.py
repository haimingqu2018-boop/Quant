"""FastAPI 应用。"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

WEB_DIR = Path(__file__).parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"


def create_app() -> FastAPI:
    """创建 FastAPI 应用。"""
    app = FastAPI(title="量化控制面板", docs_url="/api/docs")
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    # 启用模板缓存（生产环境不需要每次重新解析）
    templates = Jinja2Templates(directory=TEMPLATES_DIR)
    # cache_size=400 缓存最近 400 个模板，足够覆盖全部页面
    templates.env.cache_size = 400

    # 注册页面路由（传入共享的 templates 实例）
    from quant.web.pages import accounts, dashboard, data, ops, research

    for module in (dashboard, data, research, accounts, ops):
        module.templates = templates
        app.include_router(module.router)

    # 注册 API 路由
    from quant.web.api import accounts as api_accounts
    from quant.web.api import config as api_config
    from quant.web.api import data as api_data
    from quant.web.api import ops as api_ops
    from quant.web.api import research as api_research
    from quant.web.api import securities as api_securities

    app.include_router(api_data.router)
    app.include_router(api_research.router)
    app.include_router(api_accounts.router)
    app.include_router(api_ops.router)
    app.include_router(api_securities.router)
    app.include_router(api_config.router)

    # 浏览器自动请求 favicon.ico，返回 204 避免 404 日志
    @app.get("/favicon.ico")
    async def favicon():
        from fastapi.responses import Response
        return Response(status_code=204)

    return app
