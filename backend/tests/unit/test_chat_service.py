"""对话服务测试：整轮生成超过配置时限时返回 turn_timeout。"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from app.config import Configuration
from app.core.exceptions import AppError
from app.services.chat_service import ChatService


def test_run_conversation_timeout() -> None:
    """校验对话图长时间未返回时按整轮超时抛出 504 turn_timeout。"""

    class SlowGraph:
        """替身图：模拟长时间不返回的生成过程。"""

        async def ainvoke(self, *args: object, **kwargs: object) -> dict[str, object]:
            """休眠超过超时时间后返回空状态。"""
            await asyncio.sleep(2)
            return {}

    async def _flow() -> None:
        """执行一次会超时的对话。"""
        service = ChatService(
            settings=Configuration(chat_turn_timeout_seconds=0.05),
            llm=object(),
            graph=SlowGraph(),
        )
        with pytest.raises(AppError) as exc:
            await service.run_conversation(
                thread_id="thread-timeout",
                user_id=uuid.uuid4(),
                account="A",
                is_new=False,
                text="hi",
            )
        assert exc.value.code == "turn_timeout"
        assert exc.value.status_code == 504

    asyncio.run(_flow())
