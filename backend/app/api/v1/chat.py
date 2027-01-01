"""博主对话接口：传入所选公众号与用户输入，返回模仿该博主语气生成的回答。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_chat_service, get_current_user, get_db
from app.models import User
from app.schemas.chat import (
    ArticleRefRead,
    ChatRequest,
    ChatResponse,
    RagHitRead,
    ToolCallRead,
    WebResultRead,
)
from app.services.chat_service import ChatResult, ChatService

__all__ = ["router"]

router = APIRouter(prefix="/chat", tags=["chat"])


@router.post("", response_model=ChatResponse, summary="与指定公众号博主对话")
async def chat(
    payload: ChatRequest,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> ChatResponse:
    """首轮创建会话并返回 thread_id 与标题，续聊按 thread_id 读取 checkpoint 历史。"""
    result = await service.answer(
        session,
        user_id=current_user.id,
        account=payload.account,
        input=payload.input,
        thread_id=payload.thread_id,
    )
    return _to_response(result)


def _to_response(result: ChatResult) -> ChatResponse:
    """把服务层对话结果转换成接口响应模型。"""
    return ChatResponse(
        thread_id=result.thread_id,
        title=result.title,
        account=result.account,
        answer=result.answer,
        style_prompt=result.style_prompt,
        tool_calls=[ToolCallRead(**item) for item in result.tool_calls],
        rag_hits=[RagHitRead(**item) for item in result.rag_hits],
        articles=[
            ArticleRefRead(title=str(item.get("title", "")), time=str(item.get("time", "")))
            for item in result.articles
        ],
        web_results=[
            WebResultRead(
                title=str(item.get("title", "")),
                url=str(item.get("url", "")),
                site=str(item.get("site", "")),
                date=str(item.get("date", "")),
                passage=str(item.get("passage", "")),
            )
            for item in result.web_results
        ],
        errors=result.errors,
    )
