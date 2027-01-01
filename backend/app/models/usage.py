"""token 用量统计表：按用户汇总与按会话（thread_id）明细。"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import BigInteger, Date, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

__all__ = ["ThreadUsageStat", "UserUsageStat"]


class UserUsageStat(Base, TimestampMixin):
    """每个用户的累计 token 消耗与对话次数，今日次数按日期滚动重置。"""

    __tablename__ = "user_usage_stats"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    prompt_tokens: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    completion_tokens: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    total_tokens: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    conversation_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    today_conversation_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    today_date: Mapped[date | None] = mapped_column(Date, default=None)


class ThreadUsageStat(Base, TimestampMixin):
    """每个对话 thread_id 的累计 token 消耗与对话次数，同时记录归属用户与公众号。"""

    __tablename__ = "thread_usage_stats"

    thread_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    account: Mapped[str] = mapped_column(String(128), default="", server_default="")
    prompt_tokens: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    completion_tokens: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    total_tokens: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    conversation_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
