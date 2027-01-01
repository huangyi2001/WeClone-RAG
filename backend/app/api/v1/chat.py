"""博主对话接口：非流式对话、流式对话（SSE 订阅与取消）与对话结果组装。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import (
    get_chat_service,
    get_chat_stream_service,
    get_current_user,
    get_db,
)
from app.models import User
from app.schemas.chat import (
    ArticleRefRead,
    ChatRequest,
    ChatResponse,
    RagHitRead,
    StreamStartResponse,
    TokenUsageRead,
    ToolCallRead,
    WebResultRead,
)
from app.services.chat_service import ChatResult, ChatService
from app.services.chat_stream_service import ChatStreamService
from app.streaming import SSE_HEADERS, iter_sse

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


@router.post(
    "/stream",
    response_model=StreamStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="发起流式对话",
)
async def start_chat_stream(
    payload: ChatRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[ChatStreamService, Depends(get_chat_stream_service)],
) -> StreamStartResponse:
    """创建会话并启动后台生成任务，立即返回 stream_id 与 thread_id 供 SSE 订阅。"""
    result = await service.start(
        user_id=current_user.id,
        input=payload.input,
        account=payload.account,
        thread_id=payload.thread_id,
    )
    return StreamStartResponse(
        stream_id=result.stream_id,
        thread_id=result.thread_id,
        account=result.account,
    )


@router.get(
    "/stream/{stream_id}",
    summary="订阅流式对话事件（SSE）",
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def stream_chat_events(
    stream_id: str,
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[ChatStreamService, Depends(get_chat_stream_service)],
    last_id: Annotated[int, Query(ge=0, description="已接收的最后事件 id，用于断线续传")] = 0,
) -> StreamingResponse:
    """校验流归属后把事件以 SSE 转发给前端，支持 last_id 续传。"""
    await service.ensure_subscriber(stream_id, user_id=str(current_user.id))
    return StreamingResponse(
        iter_sse(service.broker, stream_id, last_id=last_id),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post(
    "/stream/{stream_id}/cancel",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="取消流式对话生成",
)
async def cancel_chat_stream(
    stream_id: str,
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[ChatStreamService, Depends(get_chat_stream_service)],
) -> None:
    """取消指定流背后的后台生成任务。"""
    await service.cancel(stream_id, user_id=str(current_user.id))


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
        token_usage=TokenUsageRead(**result.token_usage.as_dict()),
    )
