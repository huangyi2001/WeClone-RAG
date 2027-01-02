"""博主对话 ReAct 图、工具调用与对话接口测试（SQLite 内存库 + 替身模型）。"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.agents.chat_assistant import ConversationNamer, normalize_title
from app.agents.graph import MAX_TOOL_ROUNDS, build_chat_graph
from app.agents.tools import CHAT_TOOLS, RAG_CONTEXT_LINES
from app.config import Configuration
from app.core.chat_model import LLMError
from app.core.checkpoint import CheckpointerError, PostgresCheckpointer, to_psycopg_dsn
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.web_search import WebSearchResult, YuanbaoSearchClient, YuanbaoSearchError
from app.dependencies import get_chat_service, get_db
from app.main import app
from app.models import Article, Base, BloggerStyle, Conversation
from app.services.article_service import ArticleService
from app.services.chat_service import ChatService
from app.services.rag_service import RagHit
from app.services.style_service import StyleService


class FakeLLM:
    """记录消息与工具绑定、按队列返回 AIMessage 的 LangChain 聊天模型替身。"""

    def __init__(self, responses: list[Any]) -> None:
        """设置预设回复队列、调用记录与绑定过的工具名称列表。"""
        self.responses = list(responses)
        self.calls: list[list[BaseMessage]] = []
        self.bound_tools: list[list[str]] = []

    async def ainvoke(self, messages: Sequence[BaseMessage], **kwargs: object) -> AIMessage:
        """记录 LangChain 消息并弹出下一条预设回复，字符串包装为 AIMessage 返回。"""
        self.calls.append(list(messages))
        if not self.responses:
            raise AssertionError("FakeLLM 预设回复已用完")
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, AIMessage):
            return value
        return AIMessage(content=str(value))

    def bind_tools(self, tools: Sequence[Any], **kwargs: object) -> "FakeLLM":
        """记录绑定给模型的工具名称并返回自身，保持预设回复顺序。"""
        self.bound_tools.append([getattr(item, "name", str(item)) for item in tools])
        return self


class FakeRagService:
    """记录检索参数并返回预设命中的 RAG 服务替身。"""

    def __init__(
        self,
        hits: list[RagHit] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        """保存预设命中与待抛出的异常。"""
        self.hits = hits or []
        self.calls: list[tuple[str, int]] = []
        self.context_calls: list[int] = []
        self.error = error

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        where: str | None = None,
        context_lines: int = 0,
    ) -> list[RagHit]:
        """记录检索词、top_k 与上下文行数，返回预设命中或抛出预设异常。"""
        self.calls.append((query, top_k))
        self.context_calls.append(context_lines)
        if self.error is not None:
            raise self.error
        return self.hits


class FakeWebSearch:
    """记录搜索参数并返回预设结果的元宝搜索替身。"""

    def __init__(
        self,
        results: list[WebSearchResult] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        """保存预设结果与待抛出的异常。"""
        self.results = results or []
        self.calls: list[tuple[str, int | None]] = []
        self.error = error

    async def search(self, query: str, *, count: int | None = None) -> list[WebSearchResult]:
        """异步记录搜索词与条数，返回预设结果或抛出预设异常。"""
        self.calls.append((query, count))
        if self.error is not None:
            raise self.error
        return self.results


class FakeArticleService:
    """返回预设文章记录的 ArticleService 替身，用于隔离数据库。"""

    def __init__(
        self,
        rows: list[Any] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        """保存预设文章与待抛出的异常。"""
        self.rows = rows or []
        self.calls: list[tuple[str, str]] = []
        self.error = error

    async def get_by_title(
        self,
        session: AsyncSession,
        account: str,
        title: str,
    ) -> list[Any]:
        """记录参数并按标题筛选预设文章，或抛出预设异常。"""
        self.calls.append((account, title))
        if self.error is not None:
            raise self.error
        return [row for row in self.rows if row.title == title]


def _tool_calls(*calls: tuple[str, str], prefix: str = "call") -> AIMessage:
    """构造一条包含多个 tool_calls 的 AIMessage，search_articles 带 title 参数，其余工具带 query 参数。"""
    tool_calls = [
        {
            "name": name,
            "args": {"title": value} if name == "search_articles" else {"query": value},
            "id": f"{prefix}_{index}",
        }
        for index, (name, value) in enumerate(calls, start=1)
    ]
    return AIMessage(content="", tool_calls=tool_calls)


async def _create_factory() -> tuple[Any, async_sessionmaker[AsyncSession]]:
    """创建内存 SQLite 引擎并初始化全部表，返回引擎与会话工厂。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def _seed_style(account: str = "金渐成") -> BloggerStyle:
    """构造一条已缓存的博主风格提示词记录。"""
    return BloggerStyle(
        account=account,
        prompt="你是金渐成，语气冷静克制，喜欢用数据和反问收尾。",
        score=90,
        score_reason="风格清晰",
        article_count=20,
        model="hy4-flash",
    )


def _sample_rag_hits() -> list[RagHit]:
    """构造两条 RAG 命中结果。"""
    return [
        RagHit(
            id="a.md#1",
            text="黄金的长期逻辑是货币贬值与避险需求。",
            title="黄金的逻辑",
            account="金渐成",
            author="金不换",
            time="2026-01-01 08:00",
            source="a.md",
            chunk_index=1,
            distance=0.12,
            link="https://mp.weixin.qq.com/s/gold",
        ),
        RagHit(
            id="b.md#2",
            text="不要追高，分批建仓更稳妥。",
            title="如何配置",
            account="金渐成",
            author="金不换",
            time="2026-01-02 08:00",
            source="b.md",
            chunk_index=2,
            distance=0.25,
            link="https://mp.weixin.qq.com/s/allocate",
        ),
    ]


def _sample_web_results() -> list[WebSearchResult]:
    """构造一条外网搜索结果。"""
    return [
        WebSearchResult(
            title="今日金价小幅回落",
            url="https://example.com/gold",
            site="财经网",
            date="2026-12-31 10:00",
            passage="国际金价昨日冲高后回落，市场等待新的通胀数据。",
            score=0.92,
        )
    ]


def _sample_article_rows() -> list[Any]:
    """构造两篇完整文章记录。"""
    base = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
    return [
        SimpleNamespace(
            title="黄金的逻辑",
            published_at=base,
            content="黄金的长期逻辑是货币贬值与避险需求，短期波动不改长期趋势。",
            link="https://mp.weixin.qq.com/s/gold-article",
        ),
        SimpleNamespace(
            title="如何配置",
            published_at=base + timedelta(days=1),
            content="分批建仓，不要追高。",
            link="https://mp.weixin.qq.com/s/allocate-article",
        ),
    ]


def _make_service(
    llm: FakeLLM,
    *,
    style_service: Any,
    article_service: Any,
    rag_service: Any,
    web_search: Any,
    checkpointer: Any | None = None,
    web_count: int = 3,
) -> ChatService:
    """装配注入替身与内存 checkpointer 的对话服务。"""
    settings = Configuration(llm_model="hy4-flash", yuanbao_search_count=web_count)
    return ChatService(
        settings=settings,
        llm=llm,
        checkpointer=checkpointer or InMemorySaver(),
        style_service=style_service,
        article_service=article_service,
        rag_service=rag_service,
        web_search=web_search,
        rag_top_k=4,
        web_count=web_count,
    )


async def _react_flow() -> None:
    """校验 ReAct 循环：模型决定调用三个工具，工具结果回传模型查看后再作答，结果保留进 checkpoint。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            session.add(_seed_style())
            await session.commit()

        rag = FakeRagService(_sample_rag_hits())
        articles = FakeArticleService(_sample_article_rows())
        web = FakeWebSearch(_sample_web_results())
        llm = FakeLLM(
            [
                _tool_calls(
                    ("search_rag", "黄金 长期 观点"),
                    ("search_articles", "黄金的逻辑"),
                    ("search_yuanbao", "今日金价 走势"),
                ),
                "黄金长期看多，但别追高，分批来。",
                "黄金现在能买吗",
            ]
        )
        saver = InMemorySaver()
        service = _make_service(
            llm,
            style_service=StyleService(settings=Configuration(), llm=FakeLLM([])),
            article_service=articles,
            rag_service=rag,
            web_search=web,
            checkpointer=saver,
        )
        log_records: list[str] = []
        handler_id = logger.add(
            lambda message: log_records.append(str(message)), format="{message}", level="INFO"
        )
        try:
            async with factory() as session:
                result = await service.answer(
                    session,
                    user_id=uuid.uuid4(),
                    account="金渐成",
                    input="现在还能买黄金吗？",
                )
        finally:
            logger.remove(handler_id)

        print("运行日志:", [item.strip() for item in log_records])
        joined_logs = "\n".join(log_records)
        assert "chat | 新建会话 thread_id=" in joined_logs
        assert "chat | 对话图就绪，开始执行" in joined_logs
        assert "load_style | 获取博主「金渐成」风格提示词" in joined_logs
        assert "load_style | 风格提示词就绪" in joined_logs
        assert "agent | 第 1 轮调用工具：search_rag, search_articles, search_yuanbao" in joined_logs
        assert "tools | search_rag 查询：黄金 长期 观点" in joined_logs
        assert "tools | search_rag 返回 2 条" in joined_logs
        assert "tools | search_articles 获取文章标题：黄金的逻辑" in joined_logs
        assert "tools | search_yuanbao 查询：今日金价 走势" in joined_logs
        assert "agent | 模型给出最终回答" in joined_logs
        assert "finalize | 最终回答生成完成" in joined_logs
        assert "chat | 对话标题：黄金现在能买吗" in joined_logs

        assert result.answer == "黄金长期看多，但别追高，分批来。"
        assert len(result.thread_id) == 32
        assert result.title == "黄金现在能买吗"
        assert result.style_prompt.startswith("你是金渐成")
        assert [call["name"] for call in result.tool_calls] == [
            "search_rag",
            "search_articles",
            "search_yuanbao",
        ]
        assert all(call["success"] for call in result.tool_calls)
        assert result.tool_calls[0]["arguments"] == {"query": "黄金 长期 观点"}
        assert len(result.rag_hits) == 2 and result.rag_hits[0]["id"] == "a.md#1"
        assert result.rag_hits[0]["link"] == "https://mp.weixin.qq.com/s/gold"
        assert [item["title"] for item in result.articles] == ["黄金的逻辑"]
        assert result.web_results[0]["url"] == "https://example.com/gold"
        assert result.errors == []

        assert rag.calls == [("黄金 长期 观点", 4)]
        assert rag.context_calls == [RAG_CONTEXT_LINES]
        assert articles.calls == [("金渐成", "黄金的逻辑")]
        assert web.calls == [("今日金价 走势", 3)]
        assert llm.bound_tools[0] == ["search_rag", "search_articles", "search_yuanbao"]

        assert len(llm.calls) == 3
        first_agent, second_agent, title_messages = llm.calls
        assert [type(item) for item in first_agent] == [SystemMessage, HumanMessage]
        assert "博主语气模仿助手" in first_agent[0].content
        assert "你是金渐成" in first_agent[0].content
        assert first_agent[1].content == "现在还能买黄金吗？"
        assert [type(item) for item in second_agent] == [
            SystemMessage,
            HumanMessage,
            AIMessage,
            ToolMessage,
            ToolMessage,
            ToolMessage,
        ]
        assert isinstance(second_agent[2], AIMessage) and second_agent[2].tool_calls
        tool_texts = [item.content for item in second_agent if isinstance(item, ToolMessage)]
        joined_tools = "\n".join(tool_texts)
        print("工具结果长度:", [len(text) for text in tool_texts])
        assert "黄金的长期逻辑是货币贬值与避险需求。" in joined_tools
        assert "黄金的长期逻辑是货币贬值与避险需求，短期波动不改长期趋势。" in joined_tools
        assert "国际金价昨日冲高后回落" in joined_tools
        assert "链接：https://mp.weixin.qq.com/s/gold" in joined_tools
        assert "链接：https://mp.weixin.qq.com/s/gold-article" in joined_tools
        assert "你是金渐成" in second_agent[0].content
        assert "[文章标题](原文链接)" in second_agent[0].content
        assert [type(item) for item in title_messages] == [SystemMessage, HumanMessage]
        assert "对话标题生成助手" in title_messages[0].content
        assert "现在还能买黄金吗？" in title_messages[1].content

        graph = build_chat_graph(saver)
        snapshot = await graph.aget_state({"configurable": {"thread_id": result.thread_id}})
        stored = snapshot.values["messages"]
        print(
            "checkpoint 消息类型:",
            [type(message).__name__ for message in stored],
            [message.content[:20] for message in stored],
        )
        assert [type(message) for message in stored] == [
            HumanMessage,
            AIMessage,
            ToolMessage,
            ToolMessage,
            ToolMessage,
            AIMessage,
        ]
        assert stored[0].content == "现在还能买黄金吗？"
        assert isinstance(stored[1], AIMessage) and len(stored[1].tool_calls) == 3
        tool_history = [message for message in stored if isinstance(message, ToolMessage)]
        assert [message.tool_call_id for message in tool_history] == [
            call["id"] for call in stored[1].tool_calls
        ]
        history_text = "\n".join(message.content for message in tool_history)
        assert "黄金的长期逻辑是货币贬值与避险需求。" in history_text
        assert "黄金的长期逻辑是货币贬值与避险需求，短期波动不改长期趋势。" in history_text
        assert "国际金价昨日冲高后回落" in history_text
        assert stored[-1].content == "黄金长期看多，但别追高，分批来。"
    finally:
        await engine.dispose()


def test_chat_graph_react_tool_loop() -> None:
    """校验 ReAct 工具循环、工具结果回传模型、轨迹记录与 ToolMessage 持久化。"""
    asyncio.run(_react_flow())


async def _direct_flow() -> None:
    """校验模型判断无需资料时直接作答，不调用任何工具服务。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            session.add(_seed_style())
            await session.commit()

        rag = FakeRagService(_sample_rag_hits())
        articles = FakeArticleService(_sample_article_rows())
        web = FakeWebSearch(_sample_web_results())
        llm = FakeLLM(["谢邀，今天不聊行情，喝茶。", "日常寒暄"])
        service = _make_service(
            llm,
            style_service=StyleService(settings=Configuration(), llm=FakeLLM([])),
            article_service=articles,
            rag_service=rag,
            web_search=web,
        )
        async with factory() as session:
            result = await service.answer(
                session,
                user_id=uuid.uuid4(),
                account="金渐成",
                input="在吗？",
            )

        assert result.answer == "谢邀，今天不聊行情，喝茶。"
        assert result.tool_calls == []
        assert result.rag_hits == [] and result.articles == [] and result.web_results == []
        assert result.errors == []
        assert rag.calls == [] and articles.calls == [] and web.calls == []
        assert llm.bound_tools == [["search_rag", "search_articles", "search_yuanbao"]]
        agent_messages, title_messages = llm.calls
        assert [type(item) for item in agent_messages] == [SystemMessage, HumanMessage]
        assert "在吗？" in agent_messages[1].content
        assert [type(item) for item in title_messages] == [SystemMessage, HumanMessage]
    finally:
        await engine.dispose()


def test_chat_graph_direct_answer_without_tools() -> None:
    """校验模型无需工具时直接回答，服务不被调用。"""
    asyncio.run(_direct_flow())


async def _degrade_flow() -> None:
    """校验工具失败时把错误文本回传模型并记录 errors，不中断 ReAct 循环。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            session.add(_seed_style())
            await session.commit()

        rag = FakeRagService(error=RuntimeError("向量库未入库"))
        articles = FakeArticleService(error=RuntimeError("数据库连接失败"))
        web = FakeWebSearch(error=YuanbaoSearchError("YUANBAO_SEARCH_API_KEY 未配置"))
        llm = FakeLLM(
            [
                _tool_calls(
                    ("search_rag", "黄金"),
                    ("search_articles", "黄金的逻辑"),
                    ("search_yuanbao", "黄金"),
                ),
                "没有资料我也能聊两句。",
                "黄金怎么样",
            ]
        )
        service = _make_service(
            llm,
            style_service=StyleService(settings=Configuration(), llm=FakeLLM([])),
            article_service=articles,
            rag_service=rag,
            web_search=web,
        )
        async with factory() as session:
            result = await service.answer(
                session,
                user_id=uuid.uuid4(),
                account="金渐成",
                input="黄金怎么样？",
            )

        print("工具错误:", result.errors)
        assert result.answer == "没有资料我也能聊两句。"
        assert [call["success"] for call in result.tool_calls] == [False, False, False]
        assert len(result.errors) == 3
        assert any("向量库未入库" in item for item in result.errors)
        assert any("数据库连接失败" in item for item in result.errors)
        assert any("YUANBAO_SEARCH_API_KEY" in item for item in result.errors)
        assert result.rag_hits == [] and result.articles == [] and result.web_results == []
        tool_texts = [item.content for item in llm.calls[1] if isinstance(item, ToolMessage)]
        assert len(tool_texts) == 3
        assert all("失败" in text for text in tool_texts)
        assert len(llm.bound_tools) == 2
    finally:
        await engine.dispose()


def test_chat_graph_tool_errors_degrade() -> None:
    """校验工具执行失败时返回错误说明给模型并汇总错误。"""
    asyncio.run(_degrade_flow())


async def _max_rounds_flow() -> None:
    """校验模型连续要求调用工具时，达到轮次上限后不再绑定工具并直接作答。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            session.add(_seed_style())
            await session.commit()

        responses: list[Any] = [
            _tool_calls(("search_rag", f"黄金 {index}"), prefix=f"round{index}")
            for index in range(MAX_TOOL_ROUNDS)
        ]
        responses.append("最终基于已有资料回答。")
        responses.append("黄金问题")
        llm = FakeLLM(responses)
        rag = FakeRagService(_sample_rag_hits())
        service = _make_service(
            llm,
            style_service=StyleService(settings=Configuration(), llm=FakeLLM([])),
            article_service=FakeArticleService(),
            rag_service=rag,
            web_search=FakeWebSearch(),
        )
        async with factory() as session:
            result = await service.answer(
                session,
                user_id=uuid.uuid4(),
                account="金渐成",
                input="黄金怎么看？",
            )

        assert result.answer == "最终基于已有资料回答。"
        assert len(result.tool_calls) == MAX_TOOL_ROUNDS
        assert len(llm.bound_tools) == MAX_TOOL_ROUNDS
        assert len(llm.calls) == MAX_TOOL_ROUNDS + 2
        assert rag.calls == [(f"黄金 {index}", 4) for index in range(MAX_TOOL_ROUNDS)]
        last_agent_messages = llm.calls[MAX_TOOL_ROUNDS]
        assert "最终基于已有资料回答。" not in last_agent_messages[-1].content
    finally:
        await engine.dispose()


def test_chat_graph_max_tool_rounds() -> None:
    """校验达到工具调用轮次上限后模型被强制直接回答。"""
    asyncio.run(_max_rounds_flow())


async def _history_tool_flow() -> None:
    """校验上一轮工具调用与 ToolMessage 留在历史里，且工具轮次按本轮重新计数。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            session.add(_seed_style())
            await session.commit()

        responses: list[Any] = [
            _tool_calls(("search_rag", f"黄金 {index}"), prefix=f"first{index}")
            for index in range(MAX_TOOL_ROUNDS)
        ]
        responses.append("第一轮基于资料回答。")
        responses.append("黄金怎么看")
        responses.append(_tool_calls(("search_rag", "白银 走势"), prefix="second"))
        responses.append("第二轮接着查白银。")
        llm = FakeLLM(responses)
        rag = FakeRagService(_sample_rag_hits())
        service = _make_service(
            llm,
            style_service=StyleService(settings=Configuration(), llm=FakeLLM([])),
            article_service=FakeArticleService(),
            rag_service=rag,
            web_search=FakeWebSearch(),
        )
        user_id = uuid.uuid4()
        async with factory() as session:
            first = await service.answer(
                session,
                user_id=user_id,
                account="金渐成",
                input="黄金你怎么看？",
            )
            second = await service.answer(
                session,
                user_id=user_id,
                input="那白银呢？",
                thread_id=first.thread_id,
            )

        assert second.answer == "第二轮接着查白银。"
        assert [call["name"] for call in second.tool_calls] == ["search_rag"]
        assert second.tool_calls[0]["arguments"] == {"query": "白银 走势"}
        assert len(llm.bound_tools) == MAX_TOOL_ROUNDS + 2
        second_agent = llm.calls[MAX_TOOL_ROUNDS + 2]
        expected_types: list[type] = [SystemMessage, HumanMessage]
        for _ in range(MAX_TOOL_ROUNDS):
            expected_types.extend([AIMessage, ToolMessage])
        expected_types.extend([AIMessage, HumanMessage])
        print("第二轮输入类型:", [type(item).__name__ for item in second_agent])
        assert [type(item) for item in second_agent] == expected_types
        tool_history = [item for item in second_agent if isinstance(item, ToolMessage)]
        assert len(tool_history) == MAX_TOOL_ROUNDS
        assert "黄金的长期逻辑是货币贬值与避险需求。" in "\n".join(
            item.content for item in tool_history
        )
        assert second_agent[-1].content == "那白银呢？"
    finally:
        await engine.dispose()


def test_chat_tool_messages_persist_across_turns() -> None:
    """校验 ToolMessage 随 checkpoint 进入下一轮对话，且轮次上限按本轮独立计算。"""
    asyncio.run(_history_tool_flow())


def test_tools_schema_exposes_title_or_query() -> None:
    """校验三个工具已注册，search_articles 只暴露 title 参数，其余工具只暴露 query 参数。"""
    schemas = [convert_to_openai_tool(item) for item in CHAT_TOOLS]
    names = [schema["function"]["name"] for schema in schemas]
    print("工具名称:", names)
    assert names == ["search_rag", "search_articles", "search_yuanbao"]
    expected = {"search_rag": "query", "search_articles": "title", "search_yuanbao": "query"}
    for schema in schemas:
        parameters = schema["function"]["parameters"]
        param = expected[schema["function"]["name"]]
        assert list(parameters["properties"]) == [param]
        assert parameters["required"] == [param]
        assert schema["function"]["description"]


async def _article_lookup_flow() -> None:
    """校验按标题精确获取文章全文：标题精确匹配、去除书名号、账号隔离与空标题。"""
    engine, factory = await _create_factory()
    try:
        base = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
        async with factory() as session:
            for index, (title, content) in enumerate(
                [
                    ("黄金的逻辑", "黄金长期看多，货币贬值是核心逻辑。"),
                    ("黄金的逻辑续", "继续聊黄金，短期波动不改趋势。"),
                    ("日常随笔", "今天喝茶看书。"),
                ],
                start=1,
            ):
                session.add(
                    Article(
                        account="金渐成",
                        title=title,
                        author="金不换",
                        published_at=base + timedelta(days=index),
                        content=content,
                        source="seed.md",
                    )
                )
            session.add(
                Article(
                    account="其他号",
                    title="黄金的逻辑",
                    author="甲",
                    published_at=base,
                    content="其他号的同名文章",
                    source="seed.md",
                )
            )
            await session.commit()

            service = ArticleService()
            rows = await service.get_by_title(session, "金渐成", "黄金的逻辑")
            print("标题命中:", [row.title for row in rows])
            assert [row.title for row in rows] == ["黄金的逻辑"]
            assert rows[0].account == "金渐成"
            assert rows[0].content == "黄金长期看多，货币贬值是核心逻辑。"

            wrapped = await service.get_by_title(session, " 金渐成 ", " 《黄金的逻辑》 ")
            assert [row.title for row in wrapped] == ["黄金的逻辑"]
            assert await service.get_by_title(session, "金渐成", "黄金") == []
            assert await service.get_by_title(session, "金渐成", "黄金 逻辑") == []
            assert await service.get_by_title(session, "  ", "黄金的逻辑") == []
            assert await service.get_by_title(session, "金渐成", "   ") == []
    finally:
        await engine.dispose()


def test_article_lookup_by_title() -> None:
    """校验文章按标题精确获取全文、去除书名号、不匹配关键词与账号隔离。"""
    asyncio.run(_article_lookup_flow())


async def _yuanbao_flow() -> None:
    """校验元宝搜索客户端请求构造、结果切片、鉴权错误与缺密钥提示。"""
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        """记录请求并返回三条 Pages 字符串结果。"""
        seen.append(request)
        pages = [
            json.dumps(
                {
                    "title": f"结果{index}",
                    "url": f"https://example.com/{index}",
                    "site": "示例网",
                    "date": "2026-12-31",
                    "passage": f"摘要{index}",
                    "score": 0.9,
                },
                ensure_ascii=False,
            )
            for index in (1, 2, 3)
        ]
        return httpx.Response(200, json={"Response": {"Query": "金价", "Pages": pages}})

    settings = Configuration(
        yuanbao_search_api_key="sk-test",
        yuanbao_search_url="https://example.test/SearchPro",
        yuanbao_search_count=2,
        max_retries=0,
    )
    client = YuanbaoSearchClient(settings, transport=httpx.MockTransport(ok_handler))
    results = await client.search("今日金价")
    assert len(results) == 2 and results[0].title == "结果1"
    assert results[0].url == "https://example.com/1" and results[0].passage == "摘要1"
    payload = json.loads(seen[0].content)
    assert seen[0].url.path == "/SearchPro"
    assert payload["Query"] == "今日金价" and payload["Cnt"] == 10
    assert seen[0].headers["authorization"] == "Bearer sk-test"

    calls: list[int] = []

    def auth_handler(request: httpx.Request) -> httpx.Response:
        """返回 401 鉴权错误。"""
        calls.append(1)
        return httpx.Response(
            401, json={"Error": {"Code": "UnauthorizedOperation", "Message": "未授权"}}
        )

    bad = YuanbaoSearchClient(settings, transport=httpx.MockTransport(auth_handler))
    with pytest.raises(YuanbaoSearchError) as err:
        await bad.search("今日金价")
    print("401 错误:", err.value)
    assert "YUANBAO_SEARCH_API_KEY" in str(err.value) and len(calls) == 1

    no_key = YuanbaoSearchClient(Configuration(yuanbao_search_api_key=""))
    with pytest.raises(YuanbaoSearchError, match="YUANBAO_SEARCH_API_KEY"):
        await no_key.search("今日金价")


def test_yuanbao_search_client() -> None:
    """校验元宝搜索请求体、结果解析与鉴权失败提示。"""
    asyncio.run(_yuanbao_flow())


async def _api_flow() -> None:
    """校验对话接口鉴权、响应结构、工具轨迹与续聊。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            session.add(_seed_style())
            await session.commit()

        async def override_get_db():
            """用测试内存会话替换接口层 get_db 依赖。"""
            async with factory() as session:
                yield session

        llm = FakeLLM(
            [
                _tool_calls(
                    ("search_rag", "黄金 长期 观点"),
                    ("search_articles", "黄金的逻辑"),
                    ("search_yuanbao", "今日金价 走势"),
                ),
                "黄金长期看多，但别追高，分批来。",
                "黄金现在能买吗",
                "白银同样分批配置。",
            ]
        )
        service = _make_service(
            llm,
            style_service=StyleService(settings=Configuration(), llm=FakeLLM([])),
            article_service=FakeArticleService(_sample_article_rows()),
            rag_service=FakeRagService(_sample_rag_hits()),
            web_search=FakeWebSearch(_sample_web_results()),
        )
        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_chat_service] = lambda: service
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/api/v1/chat",
                    json={"account": "金渐成", "input": "现在还能买黄金吗？"},
                )
                assert resp.status_code == 401 and resp.json()["code"] == "not_authenticated"

                reg = await client.post(
                    "/api/v1/auth/register",
                    json={
                        "username": "chat_user",
                        "email": "chat@example.com",
                        "password": "secret123",
                        "nickname": "对话用户",
                    },
                )
                assert reg.status_code == 201
                login = await client.post(
                    "/api/v1/auth/login",
                    json={"account": "chat_user", "password": "secret123"},
                )
                assert login.status_code == 200
                token = login.json()["access_token"]
                headers = {"Authorization": f"Bearer {token}"}

                resp = await client.post(
                    "/api/v1/chat",
                    json={"account": " 金渐成 ", "input": " 现在还能买黄金吗？ "},
                    headers=headers,
                )
                assert resp.status_code == 200, resp.text
                body = resp.json()
                print("接口返回:", json.dumps(body, ensure_ascii=False)[:300])
                thread_id = body["thread_id"]
                assert len(thread_id) == 32 and body["title"] == "黄金现在能买吗"
                assert body["account"] == "金渐成"
                assert body["answer"] == "黄金长期看多，但别追高，分批来。"
                assert [item["name"] for item in body["tool_calls"]] == [
                    "search_rag",
                    "search_articles",
                    "search_yuanbao",
                ]
                assert all(item["success"] for item in body["tool_calls"])
                assert body["tool_calls"][0]["arguments"] == {"query": "黄金 长期 观点"}
                assert len(body["rag_hits"]) == 2
                assert [item["title"] for item in body["articles"]] == ["黄金的逻辑"]
                assert "content" not in body["articles"][0]
                assert body["web_results"][0]["site"] == "财经网"
                assert body["errors"] == []
                assert "plan" not in body

                resp = await client.post(
                    "/api/v1/chat",
                    json={"thread_id": thread_id, "input": "那白银呢？"},
                    headers=headers,
                )
                assert resp.status_code == 200, resp.text
                follow = resp.json()
                print("续聊返回:", json.dumps(follow, ensure_ascii=False)[:300])
                assert follow["thread_id"] == thread_id
                assert follow["title"] == "黄金现在能买吗"
                assert follow["account"] == "金渐成"
                assert follow["answer"] == "白银同样分批配置。"
                assert follow["tool_calls"] == []

                assert len(llm.calls) == 4
                second_turn_agent = llm.calls[3]
                assert [type(item) for item in second_turn_agent] == [
                    SystemMessage,
                    HumanMessage,
                    AIMessage,
                    ToolMessage,
                    ToolMessage,
                    ToolMessage,
                    AIMessage,
                    HumanMessage,
                ]
                assert second_turn_agent[1].content == "现在还能买黄金吗？"
                assert isinstance(second_turn_agent[2], AIMessage)
                assert len(second_turn_agent[2].tool_calls) == 3
                assert [item.tool_call_id for item in second_turn_agent[3:6]] == [
                    call["id"] for call in second_turn_agent[2].tool_calls
                ]
                assert second_turn_agent[6].content == "黄金长期看多，但别追高，分批来。"
                assert second_turn_agent[7].content == "那白银呢？"

                resp = await client.post(
                    "/api/v1/chat",
                    json={"thread_id": thread_id, "account": "其他号", "input": "x"},
                    headers=headers,
                )
                assert resp.status_code == 400
                assert resp.json()["code"] == "account_mismatch"

                resp = await client.post(
                    "/api/v1/chat",
                    json={"account": "", "input": "x"},
                    headers=headers,
                )
                assert resp.status_code == 422
        finally:
            app.dependency_overrides.clear()
    finally:
        await engine.dispose()


def test_chat_api_endpoint() -> None:
    """校验对话接口首轮返回 thread_id 与标题并支持按 thread_id 续聊。"""
    asyncio.run(_api_flow())


async def _memory_flow() -> None:
    """校验 checkpoint 短期记忆：同 thread_id 续聊带历史、标题只生成一次、越权拒绝。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            session.add(_seed_style())
            await session.commit()

        saver = InMemorySaver()
        llm = FakeLLM(["第一轮回答", "黄金还能买吗", "白银也分批。"])
        service = _make_service(
            llm,
            style_service=StyleService(settings=Configuration(), llm=FakeLLM([])),
            article_service=FakeArticleService(),
            rag_service=FakeRagService(),
            web_search=FakeWebSearch(),
            checkpointer=saver,
        )
        user_id = uuid.uuid4()
        async with factory() as session:
            first = await service.answer(
                session,
                user_id=user_id,
                account="金渐成",
                input="现在还能买黄金吗？",
            )
            stored = await session.get(Conversation, first.thread_id)
            assert stored is not None
            assert stored.user_id == user_id and stored.account == "金渐成"
            assert stored.title == "黄金还能买吗"

            second = await service.answer(
                session,
                user_id=user_id,
                input="那白银呢？",
                thread_id=first.thread_id,
            )
            counts = (
                await session.execute(select(Conversation).where(Conversation.user_id == user_id))
            ).scalars().all()
            assert len(counts) == 1

            with pytest.raises(NotFoundError):
                await service.answer(
                    session,
                    user_id=uuid.uuid4(),
                    input="越权试试",
                    thread_id=first.thread_id,
                )
            with pytest.raises(BadRequestError):
                await service.answer(
                    session,
                    user_id=user_id,
                    account="其他号",
                    input="换个号",
                    thread_id=first.thread_id,
                )

        assert second.thread_id == first.thread_id
        assert second.title == first.title == "黄金还能买吗"
        assert second.account == "金渐成"
        assert second.answer == "白银也分批。"

        assert len(llm.calls) == 3
        first_agent, title_messages, second_agent = llm.calls
        assert [type(item) for item in first_agent] == [SystemMessage, HumanMessage]
        assert [type(item) for item in title_messages] == [SystemMessage, HumanMessage]
        print("第二轮消息类型:", [type(item).__name__ for item in second_agent])
        assert [type(item) for item in second_agent] == [
            SystemMessage,
            HumanMessage,
            AIMessage,
            HumanMessage,
        ]
        assert second_agent[1].content == "现在还能买黄金吗？"
        assert second_agent[2].content == "第一轮回答"
        assert "那白银呢？" in second_agent[3].content

        graph = build_chat_graph(saver)
        snapshot = await graph.aget_state({"configurable": {"thread_id": first.thread_id}})
        contents = [message.content for message in snapshot.values["messages"]]
        print("checkpoint 历史:", contents)
        assert contents == ["现在还能买黄金吗？", "第一轮回答", "那白银呢？", "白银也分批。"]
    finally:
        await engine.dispose()


def test_chat_checkpoint_memory_and_thread() -> None:
    """校验 LangGraph checkpoint 保存多轮消息、命名只做一次且校验会话归属。"""
    asyncio.run(_memory_flow())


async def _title_flow() -> None:
    """校验对话命名助手清洗模型输出，调用失败时回退为截断的用户输入。"""
    for raw, expected in [
        ("《黄金行情》\n补充说明", "黄金行情"),
        ("标题：今天聊聊黄金。", "今天聊聊黄金"),
        ('"美联储降息怎么看！"', "美联储降息怎么看"),
        ("   \n  ", ""),
    ]:
        if expected:
            assert normalize_title(raw, "现在还能买黄金吗？") == expected
    long_title = normalize_title("一二三四五六七八九十一二三四五六七八九十超出部分", "兜底")
    print("截断标题:", long_title, len(long_title))
    assert len(long_title) == 20
    assert normalize_title("   \n", "  白银现在还能不能买？ ") == "白银现在还能不能买？"[:20]

    namer = ConversationNamer(FakeLLM(["《黄金走势分析》\n这是标题。"]))
    assert await namer.name("分析一下黄金走势") == "黄金走势分析"

    class BrokenLLM:
        """调用即抛 LLMError 的模型替身，用于验证命名回退。"""

        async def ainvoke(self, messages: Sequence[BaseMessage], **kwargs: object) -> AIMessage:
            """固定抛出大模型错误。"""
            raise LLMError("模型不可用")

    fallback = await ConversationNamer(BrokenLLM()).name("现在还能买黄金吗？" * 5)
    print("命名回退:", fallback)
    assert fallback == ("现在还能买黄金吗？" * 5)[:20]


def test_conversation_namer_title_cleanup_and_fallback() -> None:
    """校验对话命名标题清洗、长度截断与失败回退。"""
    asyncio.run(_title_flow())


async def _checkpoint_config_flow() -> None:
    """校验 SQLAlchemy 连接串转换与 PostgreSQL 不可用时的明确报错。"""
    assert to_psycopg_dsn("postgresql+asyncpg://u:p@h:5432/db") == "postgresql://u:p@h:5432/db"
    assert to_psycopg_dsn("postgresql://u:p@h/db") == "postgresql://u:p@h/db"
    manager = PostgresCheckpointer(
        "postgresql://postgres:postgres@127.0.0.1:1/weclone",
        timeout=0.3,
    )
    with pytest.raises(CheckpointerError) as err:
        await manager.get()
    print("checkpoint 不可用:", err.value)
    assert "PostgreSQL 短期记忆初始化失败" in str(err.value)


def test_postgres_checkpointer_dsn_and_unavailable() -> None:
    """校验 checkpoint 连接串转换与数据库不可用时的异常信息。"""
    asyncio.run(_checkpoint_config_flow())
