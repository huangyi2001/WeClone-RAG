"""认证接口：注册、登录、刷新、登出。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_db
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
)
from app.schemas.user import UserRead
from app.services import auth_service

__all__ = ["router"]

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED, summary="注册")
async def register(
    payload: RegisterRequest,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> UserRead:
    """注册新用户并返回用户信息。"""
    user = await auth_service.register_user(
        session,
        username=payload.username,
        email=payload.email,
        password=payload.password,
        nickname=payload.nickname,
    )
    return UserRead.model_validate(user)


@router.post("/login", response_model=TokenResponse, summary="登录")
async def login(
    payload: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> TokenResponse:
    """按设备标识自动登录（无账号时创建虚拟账号），或按账号密码 / 免密登录。"""
    return await auth_service.login(
        session,
        account=payload.account,
        password=payload.password,
        device_id=payload.device_id,
    )


@router.post("/refresh", response_model=TokenResponse, summary="刷新令牌")
async def refresh(
    payload: RefreshRequest,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> TokenResponse:
    """用 refresh token 换取新的令牌对并轮换旧令牌。"""
    return await auth_service.refresh_tokens(session, refresh_token=payload.refresh_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="登出")
async def logout(
    payload: LogoutRequest,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> None:
    """吊销 refresh token，完成登出。"""
    await auth_service.logout(session, refresh_token=payload.refresh_token)
