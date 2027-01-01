"""FastAPI 应用入口。"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.router import api_router
from app.config import get_configuration
from app.core.exceptions import AppError
from app.core.logging import setup_logging


async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
    """把业务异常转换成统一的 {code, message} 响应。"""
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message},
    )


def create_app() -> FastAPI:
    """创建 FastAPI 应用并挂载路由、跨域配置与异常处理器。"""
    setup_logging()
    settings = get_configuration()
    app = FastAPI(title=settings.app_name, debug=settings.debug)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(api_router)
    return app


app = create_app()
