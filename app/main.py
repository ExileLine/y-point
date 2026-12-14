# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : main.py

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.staticfiles import StaticFiles

from app.api import api
from app.api.v1.openai_compat import router as openai_compat_router
from app.core.config import get_config
from app.core.exception_handlers import register_exception_handlers
from app.core.lifespan import lifespan
from app.core.middleware import MyMiddleware
from app.core.response import api_response

project_config = get_config()


def create_app():
    """创建 FastAPI 应用并注册中间件、路由及静态资源。"""
    debug = project_config.DEBUG

    app = FastAPI(
        title=project_config.DOCS_TITLE,
        description=project_config.DOCS_DESCRIPTION,
        summary=project_config.DOCS_SUMMARY,
        version=project_config.DOCS_VERSION,
        openapi_url=project_config.DOCS_OPENAPI_URL if project_config.DOCS_ENABLE else None,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,  # 事件注册(应用启动前与关闭后执行的事件处理器)
        debug=debug,
    )

    # 跨域: 如果 allow_credentials=True，则 allow_origins 不能设置为 ["*"]，必须明确指定允许的域名。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=project_config.ALLOW_ORIGINS,
        allow_credentials=project_config.ALLOW_CREDENTIALS,
        allow_methods=project_config.ALLOW_METHODS,
        allow_headers=project_config.ALLOW_HEADERS,
    )

    app.add_middleware(
        MyMiddleware,
        log_headers=debug,
        log_body=debug,
        exclude_paths=["/docs", "/openapi.json", "/redoc", "/static*"],
        sensitive_headers=project_config.SENSITIVE_HEADERS,
        mask_sensitive_headers=project_config.MASK_SENSITIVE_HEADERS,
    )

    # 异常处理器注册
    register_exception_handlers(app, debug)

    # 路由注册
    app.include_router(api)
    app.include_router(openai_compat_router, prefix="/v1")

    # 静态资源(生产环境通过配置获取路径)
    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", summary="检查服务存活状态", tags=["root"])
    async def root_redirect():
        """使用统一成功响应返回服务的基础存活状态。"""
        return api_response(
            data={
                "status": "ok",
            },
        )

    if project_config.DOCS_ENABLE:

        @app.get("/docs", summary="查看接口文档", include_in_schema=False)
        async def custom_swagger_ui_html():
            """返回供浏览器渲染的 Swagger HTML 页面，保留文档页面的媒体类型。"""
            local_assets = (static_dir / "swagger-ui-bundle.js").exists() and (static_dir / "swagger-ui.css").exists()
            return get_swagger_ui_html(
                openapi_url=app.openapi_url,
                title=f"{app.title} Swagger UI",
                swagger_js_url=("/static/swagger-ui-bundle.js" if local_assets else "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.18.2/swagger-ui-bundle.js"),
                swagger_css_url=("/static/swagger-ui.css" if local_assets else "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.18.2/swagger-ui.css"),
                swagger_favicon_url=("/static/favicon.png" if (static_dir / "favicon.png").exists() else "https://fastapi.tiangolo.com/img/favicon.png"),
            )

    return app


app = create_app()
