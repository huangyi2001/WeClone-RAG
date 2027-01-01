"""意见反馈接口：提交反馈与分页查看今天的反馈。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_current_user, get_db, get_feedback_service
from app.models import User
from app.schemas.feedback import FeedbackCreate, FeedbackListResponse, FeedbackRead
from app.services.feedback_service import FeedbackService

__all__ = ["router"]

router = APIRouter(prefix="/feedbacks", tags=["feedbacks"])


@router.get("", response_model=FeedbackListResponse, summary="今日意见反馈列表")
async def list_feedbacks(
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[FeedbackService, Depends(get_feedback_service)],
    offset: Annotated[int, Query(ge=0, description="跳过条数，用于下拉加载更多")] = 0,
    limit: Annotated[int, Query(ge=1, le=50, description="每页条数")] = 10,
) -> FeedbackListResponse:
    """返回今天的意见反馈，按提交时间倒序分页，不暴露提交用户。"""
    rows, has_more = await service.list_today(session, offset=offset, limit=limit)
    return FeedbackListResponse(
        items=[FeedbackRead.model_validate(row) for row in rows],
        has_more=has_more,
    )


@router.post(
    "",
    response_model=FeedbackRead,
    status_code=status.HTTP_201_CREATED,
    summary="提交意见反馈",
)
async def create_feedback(
    payload: FeedbackCreate,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[FeedbackService, Depends(get_feedback_service)],
) -> FeedbackRead:
    """记录当前用户提交的意见反馈并返回该条内容。"""
    feedback = await service.create(session, user_id=current_user.id, content=payload.content)
    return FeedbackRead.model_validate(feedback)
