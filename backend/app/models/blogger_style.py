"""博主对话风格提示词表：每个公众号缓存一条生成的提示词与评分。"""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

__all__ = ["BloggerStyle"]


class BloggerStyle(Base, TimestampMixin):
    """公众号博主的对话风格提示词记录，含生成时使用的文章数与评分。"""

    __tablename__ = "blogger_styles"
    __table_args__ = (
        CheckConstraint("score >= 0 AND score <= 100", name="ck_blogger_styles_score_range"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    account: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    prompt: Mapped[str] = mapped_column(Text)
    score: Mapped[int] = mapped_column(Integer, default=0)
    score_reason: Mapped[str] = mapped_column(Text, default="")
    article_count: Mapped[int] = mapped_column(Integer, default=0)
    model: Mapped[str] = mapped_column(String(128), default="")
