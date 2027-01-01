"""会话管理服务：列出当前用户的对话、读取对话消息历史与删除对话（含 checkpoint 清理）。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.models import Conversation, ThreadUsageStat
from app.services.chat_service import ChatService

__all__ = ["ChatMessage", "ConversationService"]


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """一条历史消息：user 或 assistant 角色与纯文本内容。"""

    role: str
    content: str


class ConversationService:
    """历史对话管理：按用户隔离地列出、读取消息与删除会话。"""

    def __init__(self, *, chat_service: ChatService | None = None) -> None:
        """可注入对话服务以共享 checkpointer，未注入时延迟创建。"""
        self._chat_service = chat_service

    @property
    def chat_service(self) -> ChatService:
        """返回对话服务，未注入时按默认配置创建。"""
        if self._chat_service is None:
            self._chat_service = ChatService()
        return self._chat_service

    async def list_conversations(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
    ) -> list[Conversation]:
        """返回当前用户的全部对话，按最近活跃时间倒序。"""
        stmt = (
            select(Conversation)
            .where(Conversation.user_id == user_id)
            .order_by(Conversation.updated_at.desc(), Conversation.created_at.desc())
        )
        return list((await session.execute(stmt)).scalars().all())

    async def list_messages(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        thread_id: str,
    ) -> list[ChatMessage]:
        """从 checkpoint 读取会话的对话消息，只保留用户输入与助手最终回答。"""
        conversation = await self._get_owned(session, user_id, thread_id)
        graph = await self.chat_service.resolve_graph()
        snapshot = await graph.aget_state(
            {"configurable": {"thread_id": conversation.thread_id}}
        )
        raw = list((snapshot.values or {}).get("messages", [])) if snapshot else []
        messages: list[ChatMessage] = []
        for message in raw:
            if isinstance(message, HumanMessage):
                messages.append(ChatMessage(role="user", content=_message_text(message.content)))
            elif isinstance(message, AIMessage) and not message.tool_calls:
                text = _message_text(message.content).strip()
                if text:
                    messages.append(ChatMessage(role="assistant", content=text))
        return messages

    async def delete_conversation(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        thread_id: str,
    ) -> None:
        """删除当前用户的会话记录、对应线程的 token 统计，并尽力清理 checkpoint 短期记忆。"""
        conversation = await self._get_owned(session, user_id, thread_id)
        await session.delete(conversation)
        await session.execute(delete(ThreadUsageStat).where(ThreadUsageStat.thread_id == thread_id))
        await session.commit()
        await self.chat_service.delete_thread_state(thread_id)

    async def _get_owned(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        thread_id: str,
    ) -> Conversation:
        """加载当前用户拥有的会话，不存在或不属于当前用户时抛 404。"""
        conversation = await session.get(Conversation, thread_id)
        if conversation is None or conversation.user_id != user_id:
            raise NotFoundError("对话不存在", code="conversation_not_found")
        return conversation


def _message_text(content: object) -> str:
    """把消息内容转成纯文本，兼容字符串与多段 content 列表。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return str(content or "")
