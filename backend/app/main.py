"""FastAPI 应用入口。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.router import api_router
from app.config import get_configuration
from app.core.exceptions import AppError
from app.core.logging import logger, setup_logging
from app.dependencies import get_chat_service


async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
    """把业务异常转换成统一的 {code, message} 响应。"""
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message},
    )


async def warmup_runtime() -> None:
    """预热向量库表句柄与对话图 checkpoint，缩短首个请求的冷启动耗时。"""
    settings = get_configuration()
    if not settings.startup_warmup:
        return
    chat_service = get_chat_service()
    try:
        available = await asyncio.to_thread(chat_service.rag_service.store.warmup)
        logger.info("startup | LanceDB 预热完成，表可用={}", available)
    except Exception as exc:
        logger.warning("startup | LanceDB 预热失败：{}", exc)
    try:
        await chat_service.resolve_graph()
        logger.info("startup | 对话图与 checkpoint 预热完成")
    except Exception as exc:
        logger.warning("startup | checkpoint 预热失败：{}", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """应用启动时预热运行期资源，关闭时无需额外清理。"""
    await warmup_runtime()
    yield


def create_app() -> FastAPI:
    """创建 FastAPI 应用并挂载路由、跨域配置与异常处理器。"""
    setup_logging()
    settings = get_configuration()
    app = FastAPI(title=settings.app_name, debug=settings.debug, lifespan=lifespan)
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
