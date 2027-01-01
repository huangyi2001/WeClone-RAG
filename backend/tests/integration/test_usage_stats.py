"""token 用量统计测试：用量提取、每日计数重置、用户与 thread 统计表累计及会话删除清理。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import date
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.config import Configuration
from app.core.chat_model import TokenUsage, extract_token_usage
from app.models import (
    Base,
    BloggerStyle,
    ThreadUsageStat,
    User,
    UserUsageStat,
)
from app.services.chat_service import ChatService
from app.services.conversation_service import ConversationService
from app.services.style_service import StyleService
from app.services.usage_service import UsageService


class FakeLLM:
    """按队列返回预设回复的聊天模型替身，回复可携带 token 用量。"""

    def __init__(self, responses: list[Any]) -> None:
        """保存预设回复队列与调用记录。"""
        self.responses = list(responses)
        self.calls: list[list[BaseMessage]] = []

    async def ainvoke(self, messages: Sequence[BaseMessage], **kwargs: object) -> AIMessage:
        """记录消息并返回下一条预设回复，字符串包装为无用量 AIMessage。"""
        self.calls.append(list(messages))
        if not self.responses:
            raise AssertionError("FakeLLM 预设回复已用完")
        value = self.responses.pop(0)
        if isinstance(value, AIMessage):
            return value
        return AIMessage(content=str(value))

    def bind_tools(self, tools: Sequence[Any], **kwargs: object) -> "FakeLLM":
        """接受工具绑定并返回自身。"""
        return self


class FakeRagService:
    """始终返回空命中的 RAG 服务替身。"""

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        where: str | None = None,
        context_lines: int = 0,
    ) -> list[Any]:
        """返回空命中列表。"""
        return []


class FakeArticleService:
    """始终返回空列表的文章服务替身。"""

    async def search_relevant(
        self,
        session: AsyncSession,
        account: str,
        query: str,
        *,
        limit: int = 3,
    ) -> list[Any]:
        """返回空文章列表。"""
        return []


class FakeWebSearch:
    """始终返回空结果的联网搜索替身。"""

    async def search(self, query: str, *, count: int | None = None) -> list[Any]:
        """返回空结果列表。"""
        return []


def _usage_message(
    content: str,
    *,
    prompt: int,
    completion: int,
    total: int | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> AIMessage:
    """构造带 usage_metadata 的 AIMessage，可同时附带工具调用。"""
    metadata = {
        "input_tokens": prompt,
        "output_tokens": completion,
        "total_tokens": total if total is not None else prompt + completion,
    }
    return AIMessage(content=content, tool_calls=tool_calls or [], usage_metadata=metadata)


async def _create_factory() -> tuple[Any, async_sessionmaker[AsyncSession]]:
    """创建内存 SQLite 引擎并建表，返回引擎与会话工厂。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def test_extract_token_usage() -> None:
    """校验从 usage_metadata、OpenAI 风格 token_usage 提取用量并兼容缺失。"""
    direct = extract_token_usage(
        AIMessage(
            content="答",
            usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        )
    )
    assert direct.as_dict() == {
        "prompt_tokens": 100,
        "completion_tokens": 20,
        "total_tokens": 120,
    }

    fallback = extract_token_usage(
        AIMessage(
            content="答",
            response_metadata={
                "token_usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60}
            },
        )
    )
    assert (fallback.prompt_tokens, fallback.completion_tokens, fallback.total_tokens) == (
        50,
        10,
        60,
    )

    missing_total = extract_token_usage(
        AIMessage(
            content="答",
            usage_metadata={"input_tokens": 7, "output_tokens": 3, "total_tokens": 0},
        )
    )
    assert missing_total.total_tokens == 10

    empty = extract_token_usage(AIMessage(content="答"))
    assert empty.as_dict() == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    merged = TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    merged.add(direct)
    assert merged.as_dict() == {
        "prompt_tokens": 110,
        "completion_tokens": 25,
        "total_tokens": 135,
    }
    print("token 用量提取:", direct.as_dict(), fallback.as_dict(), merged.as_dict())


async def _daily_reset_flow() -> None:
    """校验用户今日对话次数跨天归零、累计用量持续累加且 thread 表记录归属用户。"""
    engine, factory = await _create_factory()
    try:
        service = UsageService()
        async with factory() as session:
            user = User(username="usage-daily", email=None, hashed_password="x")
            session.add(user)
            await session.flush()
            await service.record(
                session,
                user_id=user.id,
                thread_id="thread-a",
                account="金渐成",
                usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                today=date(2027, 1, 1),
            )
            await service.record(
                session,
                user_id=user.id,
                thread_id="thread-a",
                account="金渐成",
                usage=TokenUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
                today=date(2027, 1, 2),
            )
            await session.commit()

            user_stat = await session.get(UserUsageStat, user.id)
            thread_stat = await session.get(ThreadUsageStat, "thread-a")
            assert user_stat is not None and thread_stat is not None
            print("用户统计:", user_stat.total_tokens, user_stat.conversation_count, user_stat.today_conversation_count)
            assert user_stat.prompt_tokens == 30
            assert user_stat.completion_tokens == 15
            assert user_stat.total_tokens == 45
            assert user_stat.conversation_count == 2
            assert user_stat.today_conversation_count == 1
            assert user_stat.today_date == date(2027, 1, 2)
            assert thread_stat.user_id == user.id
            assert thread_stat.account == "金渐成"
            assert thread_stat.total_tokens == 45
            assert thread_stat.conversation_count == 2
    finally:
        await engine.dispose()


def test_usage_service_daily_reset() -> None:
    """校验用户今日对话次数跨天重置与 thread 用量累计。"""
    asyncio.run(_daily_reset_flow())


async def _chat_usage_flow() -> None:
    """校验对话按轮累计模型 token 用量、写入两张统计表，并随会话删除清理 thread 统计。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            user = User(username="usage-chat", email=None, hashed_password="x")
            session.add(user)
            session.add(
                BloggerStyle(
                    account="金渐成",
                    prompt="你是金渐成，语气冷静克制。",
                    score=90,
                    score_reason="风格清晰",
                    article_count=20,
                    model="hy4-flash",
                )
            )
            await session.commit()
            user_id = user.id

        llm = FakeLLM(
            [
                _usage_message(
                    "",
                    prompt=200,
                    completion=20,
                    tool_calls=[
                        {
                            "name": "search_rag",
                            "args": {"query": "黄金 长期"},
                            "id": "call_1",
                            "type": "tool_call",
                        }
                    ],
                ),
                _usage_message("黄金长期看多，分批配置更稳妥。", prompt=300, completion=80),
                "黄金还能买吗",
                _usage_message("白银同样分批配置。", prompt=100, completion=50),
                _usage_message("新对话的回答。", prompt=40, completion=10),
                "新的对话标题",
            ]
        )
        chat_service = ChatService(
            settings=Configuration(),
            llm=llm,
            checkpointer=InMemorySaver(),
            style_service=StyleService(settings=Configuration(), llm=FakeLLM([])),
            article_service=FakeArticleService(),
            rag_service=FakeRagService(),
            web_search=FakeWebSearch(),
        )

        async with factory() as session:
            first = await chat_service.answer(
                session, user_id=user_id, account="金渐成", input="黄金现在能买吗？"
            )
            print("首轮结果 token:", first.token_usage.as_dict())
            assert first.token_usage.as_dict() == {
                "prompt_tokens": 500,
                "completion_tokens": 100,
                "total_tokens": 600,
            }
            assert first.to_dict()["token_usage"]["total_tokens"] == 600

            user_stat = await session.get(UserUsageStat, user_id)
            thread_stat = await session.get(ThreadUsageStat, first.thread_id)
            assert user_stat is not None and thread_stat is not None
            assert user_stat.total_tokens == 600
            assert user_stat.conversation_count == 1
            assert user_stat.today_conversation_count == 1
            assert thread_stat.user_id == user_id
            assert thread_stat.total_tokens == 600
            assert thread_stat.conversation_count == 1

            second = await chat_service.answer(
                session, user_id=user_id, input="那白银呢？", thread_id=first.thread_id
            )
            assert second.thread_id == first.thread_id
            assert second.token_usage.as_dict() == {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "total_tokens": 150,
            }
            await session.refresh(user_stat)
            await session.refresh(thread_stat)
            assert user_stat.total_tokens == 750
            assert user_stat.conversation_count == 2
            assert user_stat.today_conversation_count == 2
            assert thread_stat.total_tokens == 750
            assert thread_stat.conversation_count == 2

            other = await chat_service.answer(
                session, user_id=user_id, account="金渐成", input="换个话题"
            )
            assert other.thread_id != first.thread_id
            other_thread_stat = await session.get(ThreadUsageStat, other.thread_id)
            assert other_thread_stat is not None
            assert other_thread_stat.user_id == user_id
            assert other_thread_stat.total_tokens == 50
            await session.refresh(user_stat)
            assert user_stat.total_tokens == 800
            assert user_stat.conversation_count == 3
            assert user_stat.today_conversation_count == 3

            rows = (
                await session.execute(
                    select(ThreadUsageStat).where(ThreadUsageStat.user_id == user_id)
                )
            ).scalars().all()
            assert len(rows) == 2
            print("thread 统计:", [(row.thread_id[:6], row.total_tokens) for row in rows])

            conversations = ConversationService(chat_service=chat_service)
            await conversations.delete_conversation(session, user_id, first.thread_id)
            assert await session.get(ThreadUsageStat, first.thread_id) is None
            assert await session.get(ThreadUsageStat, other.thread_id) is not None
            remaining = await session.get(UserUsageStat, user_id)
            assert remaining is not None and remaining.total_tokens == 800
    finally:
        await engine.dispose()


def test_chat_records_token_usage() -> None:
    """校验对话按轮累计模型 token 并写入用户与 thread 统计表。"""
    asyncio.run(_chat_usage_flow())
