"""意见反馈测试：提交校验、记录归属用户、仅返回当日反馈与分页。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.exceptions import BadRequestError
from app.models import Base, Feedback, User
from app.schemas.feedback import FeedbackRead
from app.services.feedback_service import FeedbackService, today_bounds


async def _create_factory() -> tuple[object, async_sessionmaker[AsyncSession]]:
    """创建内存 SQLite 引擎并建表，返回引擎与会话工厂。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _feedback_flow() -> None:
    """校验反馈写入记录用户、空内容与超长被拒绝，以及仅返回今日分页结果。"""
    engine, factory = await _create_factory()
    try:
        service = FeedbackService()
        async with factory() as session:
            user = User(username="feedback-user", email=None, hashed_password="x")
            session.add(user)
            await session.commit()

            created = await service.create(session, user_id=user.id, content="  建议支持导出记录  ")
            assert created.user_id == user.id
            assert created.content == "建议支持导出记录"
            stored = (
                await session.execute(select(Feedback).where(Feedback.id == created.id))
            ).scalar_one()
            assert stored.user_id == user.id

            for content, expected_code in (("   ", "feedback_empty"), ("字" * 501, "feedback_too_long")):
                try:
                    await service.create(session, user_id=user.id, content=content)
                except BadRequestError as exc:
                    assert exc.code == expected_code
                else:
                    raise AssertionError(f"应拒绝该反馈内容: {expected_code}")

            start, end = today_bounds()
            base = end - timedelta(minutes=10)
            session.add(
                Feedback(
                    user_id=user.id,
                    content="昨天的反馈",
                    created_at=start - timedelta(hours=1),
                )
            )
            for index in range(12):
                session.add(
                    Feedback(
                        user_id=user.id,
                        content=f"今日反馈{index}",
                        created_at=base - timedelta(seconds=index),
                    )
                )
            await session.commit()

            first_page, has_more = await service.list_today(session, offset=0, limit=10)
            print("第一页条数:", len(first_page), "has_more:", has_more, "首条:", first_page[0].content)
            assert len(first_page) == 10 and has_more is True
            assert [row.content for row in first_page][:2] == ["今日反馈0", "今日反馈1"]
            assert all(row.content != "昨天的反馈" for row in first_page)

            second_page, more_after = await service.list_today(session, offset=10, limit=10)
            print("第二页条数:", len(second_page), "has_more:", more_after)
            assert more_after is False
            assert [row.content for row in second_page] == [
                "今日反馈10",
                "今日反馈11",
                "建议支持导出记录",
            ]

            payload = FeedbackRead.model_validate(created).model_dump()
            print("反馈响应字段:", sorted(payload))
            assert set(payload) == {"id", "content", "created_at"}
            assert "user_id" not in payload
            assert isinstance(payload["created_at"], str)
    finally:
        await engine.dispose()


def test_feedback_create_and_today_pagination() -> None:
    """校验反馈提交校验、归属用户记录与当日反馈分页加载。"""
    asyncio.run(_feedback_flow())
