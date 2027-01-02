"""公众号文章表：保存每篇文章的标题、公众号、时间、完整正文、原文链接与 md5。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

__all__ = ["Article"]


class Article(Base, TimestampMixin):
    """公众号单篇文章，支持按公众号与标题查询。"""

    __tablename__ = "articles"
    __table_args__ = (
        UniqueConstraint("account", "title", "published_at", name="uq_articles_account_title_time"),
        Index("ix_articles_account_published_at", "account", "published_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    account: Mapped[str] = mapped_column(String(128), index=True)
    title: Mapped[str] = mapped_column(String(255), index=True)
    author: Mapped[str] = mapped_column(String(128), default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    content: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(255), default="", index=True)
    link: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    md5: Mapped[str] = mapped_column(String(64), default="", server_default="", index=True)
