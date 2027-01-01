"""博主对话 LangGraph 编排、元宝搜索客户端与对话接口测试（SQLite 内存库 + 替身模型）。"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.agents.chat_assistant import (
    ChatPlan,
    ConversationNamer,
    QueryPlanner,
    fallback_plan,
    normalize_title,
)
from app.agents.graph import build_chat_graph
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
    """记录消息并按队列返回文本或结构化结果的 LangChain 聊天模型替身。"""

    def __init__(self, responses: list[Any]) -> None:
        """设置预设回复队列与调用记录。"""
        self.responses = list(responses)
        self.calls: list[list[BaseMessage]] = []

    async def ainvoke(self, messages: Sequence[BaseMessage], **kwargs: object) -> AIMessage:
        """记录 LangChain 消息并弹出下一条预设回复，包装为 AIMessage 返回。"""
        self.calls.append(list(messages))
        if not self.responses:
            raise AssertionError("FakeLLM 预设回复已用完")
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return AIMessage(content=str(value))

    def with_structured_output(self, schema: type[Any], **kwargs: object) -> Any:
        """返回模拟 with_structured_output 的结构化调用对象。"""
        llm = self

        class _Structured:
            """按 schema 校验预设回复或抛出预设异常。"""

            async def ainvoke(
                self,
                messages: Sequence[BaseMessage],
                **call_kwargs: object,
            ) -> Any:
                """记录消息并弹出下一条回复，按目标 schema 校验后返回。"""
                llm.calls.append(list(messages))
                if not llm.responses:
                    raise AssertionError("FakeLLM 预设回复已用完")
                value = llm.responses.pop(0)
                if isinstance(value, Exception):
                    raise value
                if isinstance(value, schema):
                    return value
                return schema.model_validate(value)

        return _Structured()


class FakeRagService:
    """记录检索参数并返回预设命中的 RAG 服务替身，可用同步栅栏验证并行。"""

    def __init__(
        self,
        hits: list[RagHit] | None = None,
        *,
        probe: "_ParallelProbe | None" = None,
        error: Exception | None = None,
    ) -> None:
        """保存预设命中、并行探针与待抛出的异常。"""
        self.hits = hits or []
        self.calls: list[tuple[str, int]] = []
        self.probe = probe
        self.error = error

    def search(self, query: str, *, top_k: int = 5, where: str | None = None) -> list[RagHit]:
        """在线程中执行检索，先通过并行栅栏再返回命中。"""
        self.calls.append((query, top_k))
        if self.probe is not None:
            self.probe.arrive("rag")
        if self.error is not None:
            raise self.error
        return self.hits


class FakeWebSearch:
    """记录搜索参数并返回预设结果的元宝搜索替身。"""

    def __init__(
        self,
        results: list[WebSearchResult] | None = None,
        *,
        probe: "_ParallelProbe | None" = None,
        error: Exception | None = None,
    ) -> None:
        """保存预设结果、并行探针与待抛出的异常。"""
        self.results = results or []
        self.calls: list[tuple[str, int | None]] = []
        self.probe = probe
        self.error = error

    async def search(self, query: str, *, count: int | None = None) -> list[WebSearchResult]:
        """异步记录搜索词，通过并行栅栏后返回结果。"""
        self.calls.append((query, count))
        if self.probe is not None:
            await asyncio.to_thread(self.probe.arrive, "web")
        if self.error is not None:
            raise self.error
        return self.results


class FakeArticleService:
    """返回预设文章记录的 ArticleService 替身，用于隔离数据库并验证并行。"""

    def __init__(
        self,
        rows: list[Any] | None = None,
        *,
        probe: "_ParallelProbe | None" = None,
        error: Exception | None = None,
    ) -> None:
        """保存预设文章、并行探针与待抛出的异常。"""
        self.rows = rows or []
        self.calls: list[tuple[str, str, int]] = []
        self.probe = probe
        self.error = error

    async def search_relevant(
        self,
        session: AsyncSession,
        account: str,
        query: str,
        *,
        limit: int = 3,
    ) -> list[Any]:
        """记录参数并通过线程栅栏后返回文章列表。"""
        self.calls.append((account, query, limit))
        if self.probe is not None:
            await asyncio.to_thread(self.probe.arrive, "articles")
        if self.error is not None:
            raise self.error
        return self.rows


class _ParallelProbe:
    """三路检索共用的线程栅栏，三者都到达才放行，否则超时失败。"""

    def __init__(self, parties: int = 3, timeout: float = 2.0) -> None:
        """创建栅栏并记录到达顺序。"""
        self.barrier = threading.Barrier(parties)
        self.timeout = timeout
        self.arrived: list[str] = []
        self._lock = threading.Lock()

    def arrive(self, name: str) -> None:
        """记录节点到达并等待其余节点，验证三个节点确实并行。"""
        with self._lock:
            self.arrived.append(name)
        self.barrier.wait(timeout=self.timeout)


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


PLAN_ALL = {
    "use_rag": True,
    "rag_query": "黄金 长期 观点",
    "use_articles": True,
    "article_query": "黄金 逻辑",
    "use_web": True,
    "web_query": "今日金价 走势",
}

PLAN_NONE = {
    "use_rag": False,
    "rag_query": "",
    "use_articles": False,
    "article_query": "",
    "use_web": False,
    "web_query": "",
}


def _sample_rag_hits() -> list[RagHit]:
    """构造两条 RAG 命中结果。"""
    return [
        RagHit(
            id="a.md#1",
            text="黄金的长期逻辑是货币贬值与避险需求。",
            title="黄金的逻辑",
            author="金不换",
            time="2026-01-01 08:00",
            source="a.md",
            chunk_index=1,
            distance=0.12,
        ),
        RagHit(
            id="b.md#2",
            text="不要追高，分批建仓更稳妥。",
            title="如何配置",
            author="金不换",
            time="2026-01-02 08:00",
            source="b.md",
            chunk_index=2,
            distance=0.25,
        ),
    ]


def _sample_web_results() -> list[WebSearchResult]:
    """构造两条外网搜索结果。"""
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
        ),
        SimpleNamespace(
            title="如何配置",
            published_at=base + timedelta(days=1),
            content="分批建仓，不要追高。",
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
        article_limit=2,
        web_count=web_count,
    )


async def _parallel_flow() -> None:
    """校验三路检索并行执行、资料传给模仿助手并且回答与轨迹正确返回。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            session.add(_seed_style())
            await session.commit()

        probe = _ParallelProbe(parties=3, timeout=3.0)
        rag = FakeRagService(_sample_rag_hits(), probe=probe)
        articles = FakeArticleService(_sample_article_rows(), probe=probe)
        web = FakeWebSearch(_sample_web_results(), probe=probe)
        llm = FakeLLM([PLAN_ALL, "黄金长期看多，但别追高，分批来。", "黄金现在能买吗"])
        settings = Configuration(llm_model="hy4-flash")
        style_service = StyleService(settings=settings, llm=FakeLLM([]))
        service = _make_service(
            llm,
            style_service=style_service,
            article_service=articles,
            rag_service=rag,
            web_search=web,
        )
        user_id = uuid.uuid4()
        async with factory() as session:
            started = time.perf_counter()
            result = await service.answer(
                session,
                user_id=user_id,
                account="金渐成",
                input="现在还能买黄金吗？",
            )
            elapsed = time.perf_counter() - started

        print("并行到达顺序:", probe.arrived, f"耗时 {elapsed:.3f}s")
        assert sorted(probe.arrived) == ["articles", "rag", "web"]
        assert result.answer == "黄金长期看多，但别追高，分批来。"
        assert len(result.thread_id) == 32
        assert result.title == "黄金现在能买吗"
        assert result.style_prompt.startswith("你是金渐成")
        assert result.plan == ChatPlan(
            use_rag=True,
            rag_query="黄金 长期 观点",
            use_articles=True,
            article_query="黄金 逻辑",
            use_web=True,
            web_query="今日金价 走势",
        )
        assert len(result.rag_hits) == 2 and result.rag_hits[0]["id"] == "a.md#1"
        assert [item["title"] for item in result.articles] == ["黄金的逻辑", "如何配置"]
        assert result.web_results[0]["url"] == "https://example.com/gold"
        assert result.errors == []

        assert rag.calls == [("黄金 长期 观点", 4)]
        assert articles.calls == [("金渐成", "黄金 逻辑", 2)]
        assert web.calls == [("今日金价 走势", 3)]

        assert len(llm.calls) == 3
        planner_messages, imitator_messages, title_messages = llm.calls
        assert [type(item) for item in planner_messages] == [SystemMessage, HumanMessage]
        assert "前置规划器" in planner_messages[0].content
        assert "现在还能买黄金吗？" in planner_messages[1].content
        assert [type(item) for item in imitator_messages] == [SystemMessage, HumanMessage]
        system_text = imitator_messages[0].content
        user_text = imitator_messages[-1].content
        print("模仿助手用户消息长度:", len(user_text))
        assert "你是金渐成" in system_text
        assert "现在还能买黄金吗？" in user_text
        assert "黄金的长期逻辑是货币贬值与避险需求。" in user_text
        assert "黄金的长期逻辑是货币贬值与避险需求，短期波动不改长期趋势。" in user_text
        assert "国际金价昨日冲高后回落" in user_text
        assert "### RAG 知识片段" in user_text
        assert "### 公众号历史文章全文" in user_text
        assert "### 外网搜索结果" in user_text
        assert [type(item) for item in title_messages] == [SystemMessage, HumanMessage]
        assert "对话标题生成助手" in title_messages[0].content
        assert "现在还能买黄金吗？" in title_messages[1].content
    finally:
        await engine.dispose()


def test_chat_graph_runs_three_branches_in_parallel() -> None:
    """校验三路检索并行、资料注入模仿助手且回答正确。"""
    asyncio.run(_parallel_flow())


async def _skip_flow() -> None:
    """校验规划结果三项都为 false 时不调用检索服务，模仿助手收到无资料说明。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            session.add(_seed_style())
            await session.commit()

        rag = FakeRagService(_sample_rag_hits())
        articles = FakeArticleService(_sample_article_rows())
        web = FakeWebSearch(_sample_web_results())
        llm = FakeLLM([PLAN_NONE, "谢邀，今天不聊行情，喝茶。", "日常寒暄"])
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

        assert result.plan == ChatPlan()
        assert result.rag_hits == [] and result.articles == [] and result.web_results == []
        assert result.errors == []
        assert rag.calls == [] and articles.calls == [] and web.calls == []
        assert "没有可用参考资料" in llm.calls[1][-1].content
        assert "### RAG 知识片段" not in llm.calls[1][-1].content
    finally:
        await engine.dispose()


def test_chat_graph_skips_disabled_branches() -> None:
    """校验不需要检索时三路服务都不被调用。"""
    asyncio.run(_skip_flow())


async def _degrade_flow() -> None:
    """校验三路检索失败时分别记录错误并继续生成回答。"""
    engine, factory = await _create_factory()
    try:
        async with factory() as session:
            session.add(_seed_style())
            await session.commit()

        rag = FakeRagService(error=RuntimeError("向量库未入库"))
        articles = FakeArticleService(error=RuntimeError("数据库连接失败"))
        web = FakeWebSearch(error=YuanbaoSearchError("YUANBAO_SEARCH_API_KEY 未配置"))
        llm = FakeLLM([PLAN_ALL, "没有资料我也能聊两句。", "黄金怎么样"])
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

        print("降级错误:", result.errors)
        assert result.answer == "没有资料我也能聊两句。"
        assert len(result.errors) == 3
        assert any("向量库未入库" in item for item in result.errors)
        assert any("数据库连接失败" in item for item in result.errors)
        assert any("YUANBAO_SEARCH_API_KEY" in item for item in result.errors)
        assert result.rag_hits == [] and result.articles == [] and result.web_results == []
    finally:
        await engine.dispose()


def test_chat_graph_degrades_on_branch_errors() -> None:
    """校验检索分支异常不会中断回答并汇总错误。"""
    asyncio.run(_degrade_flow())


async def _planner_structured_flow() -> None:
    """校验规划助手结构化输出：布尔归一、空检索词回退与解析失败兜底。"""
    fake = FakeLLM(
        [
            {"use_rag": "是", "rag_query": "", "use_web": 1, "web_query": "最新金价"},
            OutputParserException("模型没有返回合法 JSON"),
        ]
    )
    planner = QueryPlanner(fake)
    plan = await planner.plan("黄金还能买吗", "金渐成")
    print("结构化规划结果:", plan)
    assert plan.use_rag and plan.rag_query == "黄金还能买吗"
    assert plan.use_web and plan.web_query == "最新金价"
    assert not plan.use_articles
    assert [type(item) for item in fake.calls[0]] == [SystemMessage, HumanMessage]

    broken = await planner.plan("美股怎么看", "金渐成")
    assert broken == fallback_plan("美股怎么看") == ChatPlan(
        use_rag=True,
        rag_query="美股怎么看",
    )


def test_planner_structured_output_and_fallback() -> None:
    """校验规划助手结构化输出、字段归一化与解析失败回退 RAG。"""
    asyncio.run(_planner_structured_flow())


async def _article_search_flow() -> None:
    """校验文章相关性检索按关键词命中并排序、无命中回退最近文章。"""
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
                    title="黄金",
                    author="甲",
                    published_at=base,
                    content="其他号的黄金文章",
                    source="seed.md",
                )
            )
            await session.commit()

            service = ArticleService()
            rows = await service.search_relevant(session, "金渐成", "黄金 逻辑", limit=2)
            print("相关性命中:", [row.title for row in rows])
            assert [row.title for row in rows] == ["黄金的逻辑", "黄金的逻辑续"]
            assert all(row.account == "金渐成" for row in rows)
            assert "货币贬值" in rows[0].content

            fallback = await service.search_relevant(session, "金渐成", "完全无关的词", limit=3)
            print("回退最近文章:", [row.title for row in fallback])
            assert [row.title for row in fallback] == ["日常随笔", "黄金的逻辑续", "黄金的逻辑"]
            assert await service.search_relevant(session, "  ", "黄金") == []
    finally:
        await engine.dispose()


def test_article_search_relevant() -> None:
    """校验文章全文按关键词检索、排序与最近文章回退。"""
    asyncio.run(_article_search_flow())


async def _yuanbao_flow() -> None:
    """校验元宝搜索客户端请求构造、结果切片、鉴权错误与缺密钥提示。"""
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        """记录请求并返回两条 Pages 字符串结果。"""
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
        return httpx.Response(401, json={"Error": {"Code": "UnauthorizedOperation", "Message": "未授权"}})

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
    """校验对话接口鉴权、返回结构以及通过依赖注入使用替身服务。"""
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
                PLAN_ALL,
                "黄金长期看多，但别追高，分批来。",
                "黄金现在能买吗",
                PLAN_NONE,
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
                assert body["plan"]["use_rag"] and body["plan"]["use_web"]
                assert len(body["rag_hits"]) == 2
                assert [item["title"] for item in body["articles"]] == ["黄金的逻辑", "如何配置"]
                assert "content" not in body["articles"][0]
                assert body["web_results"][0]["site"] == "财经网"
                assert body["errors"] == []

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
        llm = FakeLLM(
            [
                PLAN_NONE,
                "第一轮回答",
                "黄金还能买吗",
                PLAN_NONE,
                "白银也分批。",
            ]
        )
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

        assert len(llm.calls) == 5
        second_planner, second_imitator = llm.calls[3], llm.calls[4]
        print("第二轮规划消息类型:", [type(item).__name__ for item in second_planner])
        expected_types = [SystemMessage, HumanMessage, AIMessage, HumanMessage]
        assert [type(item) for item in second_planner] == expected_types
        assert second_planner[1].content == "现在还能买黄金吗？"
        assert second_planner[2].content == "第一轮回答"
        assert "那白银呢？" in second_planner[3].content
        assert [type(item) for item in second_imitator] == expected_types
        assert second_imitator[1].content == "现在还能买黄金吗？"
        assert second_imitator[2].content == "第一轮回答"
        assert "那白银呢？" in second_imitator[-1].content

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
