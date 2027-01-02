"""FastAPI 依赖：数据库会话、当前登录用户、对话服务与流式服务。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_configuration
from app.core import security
from app.core.db import get_session_factory
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.models import User
from app.services.chat_service import ChatService
from app.services.chat_stream_service import ChatStreamService
from app.services.conversation_service import ConversationService
from app.services.feedback_service import FeedbackService
from app.streaming import InMemoryStreamBroker, StreamBroker

__all__ = [
    "bearer_scheme",
    "get_chat_service",
    "get_chat_stream_service",
    "get_conversation_service",
    "get_current_user",
    "get_db",
    "get_db_session_factory",
    "get_feedback_service",
    "get_stream_broker",
]

bearer_scheme = HTTPBearer(auto_error=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    """提供请求级异步数据库会话。"""
    async with get_session_factory()() as session:
        yield session


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    """从 Bearer access token 解析并加载当前登录用户。"""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("未提供认证信息", code="not_authenticated")

    payload = security.decode_token(credentials.credentials, expected_type="access")
    user = await session.get(User, payload.user_id)
    if user is None:
        raise UnauthorizedError("用户不存在", code="user_not_found")
    if not user.is_active:
        raise ForbiddenError("账号已被禁用", code="user_disabled")
    return user


@lru_cache(maxsize=1)
def get_chat_service() -> ChatService:
    """提供进程级博主对话服务，便于接口层注入与测试覆盖。"""
    return ChatService()


@lru_cache(maxsize=1)
def get_stream_broker() -> StreamBroker:
    """提供进程级流式事件总线；切换 Redis Streams 时在此返回新实现即可。"""
    settings = get_configuration()
    return InMemoryStreamBroker(
        max_streams=settings.stream_broker_max_streams,
        retention_seconds=settings.stream_broker_retention_seconds,
    )


def get_db_session_factory() -> async_sessionmaker[AsyncSession]:
    """提供后台任务使用的数据库会话工厂，便于测试覆盖。"""
    return get_session_factory()


@lru_cache(maxsize=1)
def get_chat_stream_service() -> ChatStreamService:
    """提供进程级流式对话服务，保证发起、订阅与取消共享同一任务表。"""
    return ChatStreamService(
        chat_service=get_chat_service(),
        broker=get_stream_broker(),
        session_factory=get_db_session_factory(),
    )


def get_conversation_service(
    chat_service: Annotated[ChatService, Depends(get_chat_service)],
) -> ConversationService:
    """提供会话管理服务，复用对话服务的 checkpointer 以读取与清理短期记忆。"""
    return ConversationService(chat_service=chat_service)


def get_feedback_service() -> FeedbackService:
    """提供意见反馈服务。"""
    return FeedbackService()
