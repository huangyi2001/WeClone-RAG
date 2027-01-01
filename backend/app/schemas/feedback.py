"""意见反馈的请求与响应模型。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, field_serializer

__all__ = ["FeedbackCreate", "FeedbackListResponse", "FeedbackRead"]


class FeedbackCreate(BaseModel):
    """提交意见反馈的请求体。"""

    content: str = Field(min_length=1, max_length=500, description="反馈内容")


class FeedbackRead(BaseModel):
    """一条意见反馈：只暴露内容与提交时间，不返回用户信息。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    content: str
    created_at: datetime

    @field_serializer("created_at")
    def serialize_created_at(self, value: datetime) -> str:
        """序列化为带时区的 ISO 时间；数据库丢弃时区时按 UTC 补齐。"""
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()


class FeedbackListResponse(BaseModel):
    """今日意见反馈的分页响应。"""

    items: list[FeedbackRead] = Field(default_factory=list)
    has_more: bool = False
