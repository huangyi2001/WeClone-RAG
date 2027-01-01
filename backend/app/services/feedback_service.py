"""意见反馈服务：提交反馈与按天分页查询当日反馈。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError
from app.models import Feedback

__all__ = ["FeedbackService"]

MAX_CONTENT_LENGTH = 500


def today_bounds(now: datetime | None = None) -> tuple[datetime, datetime]:
    """返回本机时区「今天」对应的 UTC 起止时间区间，左闭右开。"""
    current = (now or datetime.now().astimezone()).astimezone()
    start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


class FeedbackService:
    """意见反馈业务：写入反馈并只返回当天反馈的分页列表。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        content: str,
    ) -> Feedback:
        """保存一条意见反馈，内容去空白后不能为空且不超过上限。"""
        text = content.strip()
        if not text:
            raise BadRequestError("反馈内容不能为空", code="feedback_empty")
        if len(text) > MAX_CONTENT_LENGTH:
            raise BadRequestError(
                f"反馈内容不能超过 {MAX_CONTENT_LENGTH} 字",
                code="feedback_too_long",
            )
        feedback = Feedback(user_id=user_id, content=text)
        session.add(feedback)
        await session.commit()
        await session.refresh(feedback)
        return feedback

    async def list_today(
        self,
        session: AsyncSession,
        *,
        offset: int = 0,
        limit: int = 10,
        now: datetime | None = None,
    ) -> tuple[list[Feedback], bool]:
        """按提交时间倒序分页返回今天的意见反馈，同时返回是否还有更多。"""
        start, end = today_bounds(now)
        stmt = (
            select(Feedback)
            .where(Feedback.created_at >= start, Feedback.created_at < end)
            .order_by(Feedback.created_at.desc(), Feedback.id.desc())
            .offset(offset)
            .limit(limit + 1)
        )
        rows = list((await session.execute(stmt)).scalars().all())
        has_more = len(rows) > limit
        return rows[:limit], has_more
