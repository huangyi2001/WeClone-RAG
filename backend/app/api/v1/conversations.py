"""历史对话接口：列出当前用户的对话、读取消息历史与删除对话。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_conversation_service, get_current_user, get_db
from app.models import User
from app.schemas.conversation import ChatMessageRead, ConversationRead
from app.services.conversation_service import ConversationService

__all__ = ["router"]

router = APIRouter(prefix="/conversations", tags=["conversations"])


@router.get("", response_model=list[ConversationRead], summary="当前用户的历史对话列表")
async def list_conversations(
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[ConversationService, Depends(get_conversation_service)],
) -> list[ConversationRead]:
    """返回当前用户的全部历史对话，按最近活跃时间倒序。"""
    rows = await service.list_conversations(session, current_user.id)
    return [ConversationRead.model_validate(row) for row in rows]


@router.get(
    "/{thread_id}/messages",
    response_model=list[ChatMessageRead],
    summary="某个历史对话的消息记录",
)
async def list_conversation_messages(
    thread_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[ConversationService, Depends(get_conversation_service)],
) -> list[ChatMessageRead]:
    """从 checkpoint 读取指定对话的用户与助手消息，忽略工具中间消息。"""
    messages = await service.list_messages(session, current_user.id, thread_id)
    return [ChatMessageRead(role=item.role, content=item.content) for item in messages]


@router.delete(
    "/{thread_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除历史对话",
)
async def delete_conversation(
    thread_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[ConversationService, Depends(get_conversation_service)],
) -> None:
    """删除当前用户的指定对话及其 checkpoint 短期记忆。"""
    await service.delete_conversation(session, current_user.id, thread_id)
