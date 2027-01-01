"""历史对话列表与消息历史的响应模型。"""

from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, field_serializer

__all__ = ["ChatMessageRead", "ConversationRead"]


class ConversationRead(BaseModel):
    """一条历史对话：thread_id、标题、公众号与创建/活跃时间。"""

    model_config = ConfigDict(from_attributes=True)

    thread_id: str
    title: str
    account: str
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def serialize_timestamp(self, value: datetime) -> str:
        """序列化为带时区的 ISO 时间；数据库丢弃时区时按 UTC 补齐。"""
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()


class ChatMessageRead(BaseModel):
    """一条历史消息：user 或 assistant 角色与文本内容。"""

    role: str
    content: str
