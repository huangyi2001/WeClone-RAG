"""对话表：记录一次会话的 thread_id、归属用户、所选公众号与对话标题。"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

__all__ = ["Conversation"]


class Conversation(Base, TimestampMixin):
    """对话会话：thread_id 与 LangGraph checkpoint 的 thread_id 对应。"""

    __tablename__ = "conversations"

    thread_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    account: Mapped[str] = mapped_column(String(128), index=True)
    title: Mapped[str] = mapped_column(String(128), default="", server_default="")
