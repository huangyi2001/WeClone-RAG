"""token 用量统计服务：记录每个用户与每个 thread_id 的模型 token 消耗与对话次数。"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.chat_model import TokenUsage
from app.models import ThreadUsageStat, UserUsageStat

__all__ = ["UsageService"]


class UsageService:
    """对话 token 统计：按用户累计与按 thread_id 明细各记一张表。"""

    async def record(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        thread_id: str,
        usage: TokenUsage,
        account: str = "",
        today: date | None = None,
    ) -> None:
        """累加一次对话的 token 用量与调用次数，用户今日次数跨天自动归零后重新计数。"""
        current = today or datetime.now().date()
        user_stat = await session.get(UserUsageStat, user_id)
        if user_stat is None:
            user_stat = UserUsageStat(
                user_id=user_id,
                today_date=current,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                conversation_count=0,
                today_conversation_count=0,
            )
            session.add(user_stat)
        elif user_stat.today_date != current:
            user_stat.today_date = current
            user_stat.today_conversation_count = 0
        user_stat.prompt_tokens += usage.prompt_tokens
        user_stat.completion_tokens += usage.completion_tokens
        user_stat.total_tokens += usage.total_tokens
        user_stat.conversation_count += 1
        user_stat.today_conversation_count += 1

        thread_stat = await session.get(ThreadUsageStat, thread_id)
        if thread_stat is None:
            thread_stat = ThreadUsageStat(
                thread_id=thread_id,
                user_id=user_id,
                account=account,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                conversation_count=0,
            )
            session.add(thread_stat)
        elif account:
            thread_stat.account = account
        thread_stat.prompt_tokens += usage.prompt_tokens
        thread_stat.completion_tokens += usage.completion_tokens
        thread_stat.total_tokens += usage.total_tokens
        thread_stat.conversation_count += 1
        await session.flush()
