"""用户接口。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.dependencies import get_current_user
from app.models import User
from app.schemas.user import UserRead

__all__ = ["router"]

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserRead, summary="当前登录用户")
async def read_current_user(current_user: Annotated[User, Depends(get_current_user)]) -> UserRead:
    """返回当前登录用户的信息。"""
    return UserRead.model_validate(current_user)
