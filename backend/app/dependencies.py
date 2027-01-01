"""FastAPI 依赖：数据库会话与当前登录用户。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.core.db import get_session_factory
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.models import User
from app.services.chat_service import ChatService

__all__ = ["bearer_scheme", "get_chat_service", "get_current_user", "get_db"]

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


def get_chat_service() -> ChatService:
    """提供博主对话服务实例，便于接口层注入与测试覆盖。"""
    return ChatService()
