"""公众号列表接口：返回文章表中已有文章的公众号名称，供前端选择对话对象。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_current_user, get_db
from app.models import User
from app.schemas.chat import AccountListResponse
from app.services.article_service import ArticleService

__all__ = ["router"]

router = APIRouter(prefix="/accounts", tags=["accounts"])


@router.get("", response_model=AccountListResponse, summary="可用公众号列表")
async def list_accounts(
    session: Annotated[AsyncSession, Depends(get_db)],
    _current_user: Annotated[User, Depends(get_current_user)],
) -> AccountListResponse:
    """返回文章表里出现过的全部公众号名称。"""
    accounts = await ArticleService().list_accounts(session)
    return AccountListResponse(accounts=list(accounts))
