"""流式对话、内存事件总线、历史会话管理与免密登录集成测试。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.agents.graph import build_chat_graph
from app.config import Configuration
from app.core.chat_model import LLMError
from app.dependencies import (
    get_chat_service,
    get_chat_stream_service,
    get_conversation_service,
    get_db,
    get_stream_broker,
)
from app.main import app
from app.models import Article, Base, BloggerStyle
from app.services.chat_service import ChatService
from app.services.chat_stream_service import ChatStreamService, split_answer
from app.services.conversation_service import ConversationService
from app.services.style_service import StyleService
from app.streaming import InMemoryStreamBroker, iter_sse


class FakeLLM:
    """按队列返回预设回复的聊天模型替身，可配置响应延迟用于测试取消。"""

    def __init__(self, responses: list[Any], *, delay: float = 0.0) -> None:
        """保存预设回复、调用记录与响应延迟。"""
        self.responses = list(responses)
        self.delay = delay
        self.calls: list[list[BaseMessage]] = []

    async def ainvoke(self, messages: Sequence[BaseMessage], **kwargs: object) -> AIMessage:
        """记录消息后按延迟返回预设回复，异常预设直接抛出。"""
        self.calls.append(list(messages))
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        if not self.responses:
            raise AssertionError("FakeLLM 预设回复已用完")
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, AIMessage):
            return value
        return AIMessage(content=str(value))

    def bind_tools(self, tools: Sequence[Any], **kwargs: object) -> "FakeLLM":
        """接受工具绑定并返回自身。"""
        return self


class FakeRagService:
    """返回固定命中的 RAG 服务替身。"""

    def __init__(self, error: Exception | None = None) -> None:
        """设置可选的待抛出异常。"""
        self.error = error

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        where: str | None = None,
        context_lines: int = 0,
    ) -> list[Any]:
        """无异常时返回空命中，否则抛出预设异常。"""
        if self.error is not None:
            raise self.error
        return []


class FakeArticleService:
    """返回空列表的文章服务替身。"""

    async def search_relevant(
        self,
        session: AsyncSession,
        account: str,
        query: str,
        *,
        limit: int = 3,
    ) -> list[Any]:
        """始终返回空文章列表。"""
        return []


class FakeWebSearch:
    """返回空列表的联网搜索替身。"""

    async def search(self, query: str, *, count: int | None = None) -> list[Any]:
        """始终返回空结果。"""
        return []


async def _create_factory() -> tuple[Any, async_sessionmaker[AsyncSession]]:
    """创建内存 SQLite 引擎并建表，返回引擎与会话工厂。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _seed_data(factory: async_sessionmaker[AsyncSession]) -> None:
    """写入已缓存的博主风格与一篇公众号文章。"""
    async with factory() as session:
        session.add(
            BloggerStyle(
                account="金渐成",
                prompt="你是金渐成，语气冷静克制，喜欢用数据和反问收尾。",
                score=90,
                score_reason="风格清晰",
                article_count=20,
                model="hy4-flash",
            )
        )
        session.add(
            Article(
                account="金渐成",
                title="黄金的逻辑",
                author="金不换",
                content="黄金的长期逻辑是货币贬值与避险需求。",
                source="a.md",
            )
        )
        await session.commit()


def _make_chat_service(
    llm: FakeLLM,
    *,
    saver: InMemorySaver,
    rag_error: Exception | None = None,
) -> ChatService:
    """装配注入替身与内存 checkpointer 的对话服务。"""
    return ChatService(
        settings=Configuration(),
        llm=llm,
        checkpointer=saver,
        style_service=StyleService(settings=Configuration(), llm=FakeLLM([])),
        article_service=FakeArticleService(),
        rag_service=FakeRagService(rag_error),
        web_search=FakeWebSearch(),
    )


def _parse_sse(text: str) -> list[dict[str, Any]]:
    """把 SSE 文本解析为 {id, type, data} 事件列表，忽略心跳注释。"""
    events: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(":"):
            continue
        fields: dict[str, str] = {}
        for line in block.splitlines():
            key, _, value = line.partition(": ")
            fields[key] = value
        events.append(
            {
                "id": int(fields["id"]),
                "type": fields["event"],
                "data": json.loads(fields["data"]),
            }
        )
    return events


async def _broker_flow() -> None:
    """校验内存事件总线的游标续传、超时、关闭语义、容量淘汰与 SSE 转发。"""
    broker = InMemoryStreamBroker(max_streams=2)
    await broker.create("s1", "u1")
    assert await broker.is_owner("s1", "u1")
    assert not await broker.is_owner("s1", "u2")
    assert not await broker.is_owner("missing", "u1")

    first = await broker.publish("s1", "status", {"message": "开始"})
    second = await broker.publish("s1", "delta", {"text": "你好"})
    third = await broker.publish("s1", "done", {"answer": "你好"})
    assert (first, second, third) == (1, 2, 3)

    event = await broker.next_event("s1", after_id=0, timeout=0.01)
    assert event is not None and event.id == 1 and event.type == "status"
    event = await broker.next_event("s1", after_id=2, timeout=0.01)
    assert event is not None and event.id == 3 and event.type == "done"
    assert await broker.next_event("s1", after_id=3, timeout=0.01) is None

    await broker.close("s1")
    resumed = [item.id for item in await _collect(broker, "s1", last_id=1)]
    assert resumed == [2, 3]
    with pytest.raises(StopAsyncIteration):
        await broker.next_event("s1", after_id=3, timeout=0.01)

    await broker.create("s2", "u1")
    await broker.close("s2")
    await broker.create("s3", "u2")
    assert not await broker.is_owner("s1", "u1")
    assert await broker.is_owner("s3", "u2")

    await broker.create("sse", "u1")
    await broker.publish("sse", "status", {"message": "准备"})
    await broker.publish("sse", "delta", {"text": "答"})
    await broker.publish("sse", "done", {"answer": "答"})
    await broker.close("sse")
    chunks = [chunk async for chunk in iter_sse(broker, "sse", last_id=0, heartbeat=0.01)]
    joined = "".join(chunks)
    print("SSE 输出:\n" + joined)
    assert "id: 1\nevent: status\n" in joined
    assert "id: 3\nevent: done\n" in joined
    parsed = _parse_sse(joined)
    assert [item["type"] for item in parsed] == ["status", "delta", "done"]
    with pytest.raises(KeyError):
        await broker.publish("missing", "status", {})


async def _collect(broker: InMemoryStreamBroker, stream_id: str, *, last_id: int) -> Any:
    """按 last_id 收集流中剩余的事件。"""
    events: list[Any] = []
    cursor = last_id
    while True:
        try:
            event = await broker.next_event(stream_id, after_id=cursor, timeout=0.01)
        except StopAsyncIteration:
            break
        if event is None:
            continue
        events.append(event)
        cursor = event.id
    return events


def test_inmemory_stream_broker_cursor_and_sse() -> None:
    """校验内存事件总线与 SSE 格式化。"""
    asyncio.run(_broker_flow())


def test_split_answer() -> None:
    """校验回答分片函数按字符数切分并处理空文本。"""
    assert split_answer("abcdefg", 3) == ["abc", "def", "g"]
    assert split_answer("", 3) == []
    assert split_answer("abc", 0) == ["a", "b", "c"]


async def _stream_api_flow() -> None:
    """校验免密登录、流式对话 SSE、断线续传、历史会话列表、消息历史、续聊与删除。"""
    engine, factory = await _create_factory()
    try:
        await _seed_data(factory)

        async def override_get_db() -> Any:
            """用测试内存会话替换接口层 get_db 依赖。"""
            async with factory() as session:
                yield session

        saver = InMemorySaver()
        llm = FakeLLM(
            [
                "黄金长期看多，分批配置更稳妥。",
                "黄金还能买吗",
                "白银同样分批配置。",
            ]
        )
        chat_service = _make_chat_service(llm, saver=saver)
        broker = InMemoryStreamBroker()
        stream_service = ChatStreamService(
            chat_service=chat_service,
            broker=broker,
            session_factory=factory,
            chunk_size=4,
            chunk_delay=0,
        )
        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_chat_service] = lambda: chat_service
        app.dependency_overrides[get_chat_stream_service] = lambda: stream_service
        app.dependency_overrides[get_conversation_service] = lambda: ConversationService(
            chat_service=chat_service
        )
        app.dependency_overrides[get_stream_broker] = lambda: broker
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                login = await client.post("/api/v1/auth/login", json={"account": "前端用户"})
                assert login.status_code == 200, login.text
                tokens = login.json()
                headers = {"Authorization": f"Bearer {tokens['access_token']}"}

                me = await client.get("/api/v1/users/me", headers=headers)
                assert me.status_code == 200 and me.json()["username"] == "前端用户"

                assert (await client.get("/api/v1/conversations")).status_code == 401
                empty = await client.get("/api/v1/conversations", headers=headers)
                assert empty.status_code == 200 and empty.json() == []

                accounts = await client.get("/api/v1/accounts", headers=headers)
                assert accounts.status_code == 200
                assert accounts.json() == {"accounts": ["金渐成"]}

                missing = await client.post(
                    "/api/v1/chat/stream",
                    json={"input": "没有公众号"},
                    headers=headers,
                )
                assert missing.status_code == 400 and missing.json()["code"] == "account_required"

                started = await client.post(
                    "/api/v1/chat/stream",
                    json={"account": "金渐成", "input": "黄金还能买吗？"},
                    headers=headers,
                )
                assert started.status_code == 202, started.text
                info = started.json()
                stream_id, thread_id = info["stream_id"], info["thread_id"]
                print("发起流式对话:", info)
                assert len(thread_id) == 32 and info["account"] == "金渐成"

                unauthorized = await client.get(f"/api/v1/chat/stream/{stream_id}")
                assert unauthorized.status_code == 401

                response = await client.get(f"/api/v1/chat/stream/{stream_id}", headers=headers)
                assert response.status_code == 200, response.text
                assert response.headers["content-type"].startswith("text/event-stream")
                events = _parse_sse(response.text)
                print("SSE 事件:", [(item["id"], item["type"]) for item in events])
                types = [item["type"] for item in events]
                assert [item["id"] for item in events] == list(range(1, len(events) + 1))
                assert types[0] == "status" and types[-1] == "done"
                assert "delta" in types
                stages = [item["data"].get("stage") for item in events if item["type"] == "status"]
                assert "load_style" in stages and "thinking" in stages
                deltas = "".join(item["data"]["text"] for item in events if item["type"] == "delta")
                assert deltas == "黄金长期看多，分批配置更稳妥。"
                done = events[-1]["data"]
                assert done["answer"] == "黄金长期看多，分批配置更稳妥。"
                assert done["title"] == "黄金还能买吗"
                assert done["thread_id"] == thread_id
                assert done["account"] == "金渐成"
                assert done["tool_calls"] == [] and done["errors"] == []

                resumed = await client.get(
                    f"/api/v1/chat/stream/{stream_id}",
                    params={"last_id": 2},
                    headers=headers,
                )
                resumed_events = _parse_sse(resumed.text)
                assert resumed_events
                assert all(item["id"] > 2 for item in resumed_events)
                assert resumed_events[-1]["type"] == "done"

                other = await client.post("/api/v1/auth/login", json={"account": "访客"})
                other_headers = {"Authorization": f"Bearer {other.json()['access_token']}"}
                forbidden = await client.get(
                    f"/api/v1/chat/stream/{stream_id}", headers=other_headers
                )
                assert forbidden.status_code == 404
                assert forbidden.json()["code"] == "stream_not_found"
                cancel_other = await client.post(
                    f"/api/v1/chat/stream/{stream_id}/cancel", headers=other_headers
                )
                assert cancel_other.status_code == 404

                listed = await client.get("/api/v1/conversations", headers=headers)
                conversations = listed.json()
                print("会话列表:", conversations)
                assert len(conversations) == 1
                assert conversations[0]["thread_id"] == thread_id
                assert conversations[0]["title"] == "黄金还能买吗"
                assert conversations[0]["account"] == "金渐成"

                history = await client.get(
                    f"/api/v1/conversations/{thread_id}/messages", headers=headers
                )
                assert history.status_code == 200
                messages = history.json()
                print("历史消息:", messages)
                assert messages == [
                    {"role": "user", "content": "黄金还能买吗？"},
                    {"role": "assistant", "content": "黄金长期看多，分批配置更稳妥。"},
                ]

                follow = await client.post(
                    "/api/v1/chat/stream",
                    json={"thread_id": thread_id, "input": "那白银呢？"},
                    headers=headers,
                )
                assert follow.status_code == 202, follow.text
                follow_events = _parse_sse(
                    (
                        await client.get(
                            f"/api/v1/chat/stream/{follow.json()['stream_id']}",
                            headers=headers,
                        )
                    ).text
                )
                follow_done = follow_events[-1]
                assert follow_done["type"] == "done"
                assert follow_done["data"]["thread_id"] == thread_id
                assert follow_done["data"]["title"] == "黄金还能买吗"
                assert follow_done["data"]["answer"] == "白银同样分批配置。"

                history = await client.get(
                    f"/api/v1/conversations/{thread_id}/messages", headers=headers
                )
                assert [item["role"] for item in history.json()] == [
                    "user",
                    "assistant",
                    "user",
                    "assistant",
                ]

                assert len(llm.calls) == 3

                deleted = await client.delete(
                    f"/api/v1/conversations/{thread_id}", headers=headers
                )
                assert deleted.status_code == 204
                assert (await client.get("/api/v1/conversations", headers=headers)).json() == []
                gone = await client.get(
                    f"/api/v1/conversations/{thread_id}/messages", headers=headers
                )
                assert gone.status_code == 404
                assert gone.json()["code"] == "conversation_not_found"
                assert (
                    await client.delete(f"/api/v1/conversations/{thread_id}", headers=headers)
                ).status_code == 404

                snapshot = await build_chat_graph(saver).aget_state(
                    {"configurable": {"thread_id": thread_id}}
                )
                assert not (snapshot.values or {}).get("messages")
        finally:
            app.dependency_overrides.clear()
    finally:
        await engine.dispose()


def test_stream_chat_api_flow() -> None:
    """校验免密登录到流式对话、历史会话管理与删除的完整接口流程。"""
    asyncio.run(_stream_api_flow())


async def _cancel_flow() -> None:
    """校验取消生成：SSE 收到 cancelled 事件并结束，首轮新建的空会话被清理。"""
    engine, factory = await _create_factory()
    try:
        await _seed_data(factory)

        async def override_get_db() -> Any:
            """用测试内存会话替换接口层 get_db 依赖。"""
            async with factory() as session:
                yield session

        saver = InMemorySaver()
        llm = FakeLLM(["慢回答", "慢标题"], delay=0.5)
        chat_service = _make_chat_service(llm, saver=saver)
        broker = InMemoryStreamBroker()
        stream_service = ChatStreamService(
            chat_service=chat_service,
            broker=broker,
            session_factory=factory,
            chunk_delay=0,
        )
        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_chat_stream_service] = lambda: stream_service
        app.dependency_overrides[get_conversation_service] = lambda: ConversationService(
            chat_service=chat_service
        )
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                login = await client.post("/api/v1/auth/login", json={"account": "取消用户"})
                headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

                started = await client.post(
                    "/api/v1/chat/stream",
                    json={"account": "金渐成", "input": "帮我写一篇长文"},
                    headers=headers,
                )
                assert started.status_code == 202
                stream_id = started.json()["stream_id"]
                await asyncio.sleep(0.05)

                cancelled = await client.post(
                    f"/api/v1/chat/stream/{stream_id}/cancel", headers=headers
                )
                assert cancelled.status_code == 204

                response = await client.get(
                    f"/api/v1/chat/stream/{stream_id}", headers=headers
                )
                events = _parse_sse(response.text)
                print("取消后的 SSE:", [(item["id"], item["type"]) for item in events])
                assert events and events[-1]["type"] == "cancelled"
                assert all(item["type"] != "done" for item in events)

                again = await client.post(
                    f"/api/v1/chat/stream/{stream_id}/cancel", headers=headers
                )
                assert again.status_code == 204

                remaining = await client.get("/api/v1/conversations", headers=headers)
                assert remaining.json() == []
        finally:
            app.dependency_overrides.clear()
    finally:
        await engine.dispose()


def test_stream_chat_cancel() -> None:
    """校验取消流式生成与空会话清理。"""
    asyncio.run(_cancel_flow())


async def _error_flow() -> None:
    """校验模型失败时 SSE 收到 error 事件，首轮新建的会话被清理。"""
    engine, factory = await _create_factory()
    try:
        await _seed_data(factory)

        async def override_get_db() -> Any:
            """用测试内存会话替换接口层 get_db 依赖。"""
            async with factory() as session:
                yield session

        llm = FakeLLM([LLMError("免费额度已用尽")])
        chat_service = _make_chat_service(llm, saver=InMemorySaver())
        broker = InMemoryStreamBroker()
        stream_service = ChatStreamService(
            chat_service=chat_service,
            broker=broker,
            session_factory=factory,
            chunk_delay=0,
        )
        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_chat_stream_service] = lambda: stream_service
        app.dependency_overrides[get_conversation_service] = lambda: ConversationService(
            chat_service=chat_service
        )
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                login = await client.post("/api/v1/auth/login", json={"account": "失败用户"})
                headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
                started = await client.post(
                    "/api/v1/chat/stream",
                    json={"account": "金渐成", "input": "黄金还能买吗？"},
                    headers=headers,
                )
                assert started.status_code == 202
                response = await client.get(
                    f"/api/v1/chat/stream/{started.json()['stream_id']}", headers=headers
                )
                events = _parse_sse(response.text)
                print("出错 SSE:", [(item["id"], item["type"]) for item in events])
                assert events[-1]["type"] == "error"
                assert events[-1]["data"]["code"] == "llm_error"
                assert "免费额度已用尽" in events[-1]["data"]["message"]
                remaining = await client.get("/api/v1/conversations", headers=headers)
                assert remaining.json() == []
        finally:
            app.dependency_overrides.clear()
    finally:
        await engine.dispose()


def test_stream_chat_error_event() -> None:
    """校验流式生成失败时的错误事件与会话清理。"""
    asyncio.run(_error_flow())
