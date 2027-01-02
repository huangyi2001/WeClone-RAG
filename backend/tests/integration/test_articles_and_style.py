"""文章表导入查询与博主风格提示词生成流程测试（SQLite 内存库 + 替身 LLM）。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.agents.blogger_style import StylePromptScorer, StyleScore
from app.config import Configuration
from app.core.chat_model import LLMError, create_chat_model, invoke_structured, invoke_text
from app.core.exceptions import NotFoundError
from app.models import Article, Base, BloggerStyle
from app.services.article_service import ArticleService, parse_published_at
from app.utils import JsonlArticle, parse_jsonl_article
from app.services.style_service import StyleService

SYNTHETIC_RECORDS: list[dict[str, str]] = [
    {
        "md5": "md5-first",
        "title": "第一篇",
        "author": "金不换",
        "nickname": "金渐成",
        "link": "https://example.test/1",
        "publish_time": "2022年11月05日 21:42",
        "markdown": "# 第一篇\n\n*原创 金不换 金渐成 2022年11月05日 21:42*\n\n第一段正文\n第二段正文\n",
    },
    {
        "md5": "md5-second",
        "title": "第二篇",
        "author": "天玑",
        "nickname": "金渐成",
        "link": "https://example.test/2",
        "publish_time": "2024-10-22 21:12",
        "markdown": "# 第二篇\n\n*天玑 金渐成 2024-10-22 21:12*\n\n只有一段正文\n",
    },
    {
        "md5": "md5-third",
        "title": "第三篇",
        "author": "金渐成",
        "nickname": "金渐成",
        "link": "https://example.test/3",
        "publish_time": "2025年10月02日 07:27",
        "markdown": "# 第三篇\n\n*金渐成 2025年10月02日 07:27*\n\n第三篇正文\n",
    },
    {
        "md5": "md5-other",
        "title": "其他篇",
        "author": "甲",
        "nickname": "其他号",
        "link": "https://example.test/4",
        "publish_time": "2025年01月01日 10:00",
        "markdown": "# 其他篇\n\n*原创 甲 其他号 2025年01月01日 10:00*\n\n其他公众号正文\n",
    },
]


def _synthetic_articles() -> list[JsonlArticle]:
    """把合成 JSON 记录解析成文章对象列表。"""
    return [
        parse_jsonl_article(record, source="金渐成.jsonl") for record in SYNTHETIC_RECORDS
    ]


class FakeLLM:
    """记录消息并按队列返回文本或结构化结果的聊天模型替身。"""

    def __init__(self, responses: list[Any]) -> None:
        """设置预设回复队列与调用记录。"""
        self.responses = list(responses)
        self.calls: list[list[BaseMessage]] = []

    async def ainvoke(self, messages: Sequence[BaseMessage], **kwargs: object) -> AIMessage:
        """记录消息并弹出下一条预设回复，包装为 AIMessage 返回。"""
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


async def _create_factory() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """创建内存 SQLite 引擎并初始化数据表，返回引擎与会话工厂。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _article_flow() -> None:
    """跑通 JSONL 文章插入、按公众号与标题查询、重复插入跳过与元数据回填。"""
    engine, factory = await _create_factory()
    try:
        service = ArticleService()
        articles = _synthetic_articles()
        async with factory() as session:
            inserted = [
                await service.create_if_absent(session, article, source="金渐成.jsonl")
                for article in articles
            ]
            print("首次插入:", inserted)
            assert inserted == [True, True, True, True]
            assert await service.count(session) == 4

            rows = await service.search(session, account="金渐成")
            assert [row.title for row in rows] == ["第三篇", "第二篇", "第一篇"]
            assert all(row.account == "金渐成" for row in rows)
            by_title = await service.search(session, title="第二")
            assert [row.title for row in by_title] == ["第二篇"]

            first = next(row for row in rows if row.title == "第一篇")
            print("第一篇:", first.account, first.author, first.published_at, first.link, first.md5)
            assert first.account == "金渐成" and first.author == "金不换"
            assert first.content == "第一段正文\n第二段正文"
            assert first.link == "https://example.test/1" and first.md5 == "md5-first"
            assert first.published_at is not None
            assert first.published_at.strftime("%Y-%m-%d %H:%M") == "2022-11-05 21:42"

            recent = await service.list_recent(session, "金渐成", limit=2)
            assert [row.title for row in recent] == ["第三篇", "第二篇"]
            assert await service.count(session, account="金渐成") == 3
            assert await service.count(session, account="其他号") == 1
            assert await service.count(session, account="不存在的号") == 0

            again = [
                await service.create_if_absent(session, article, source="金渐成.jsonl")
                for article in articles
            ]
            print("重复插入:", again)
            assert again == [False, False, False, False]
            assert await service.count(session) == 4

            by_md5 = await service.find_existing(session, md5="md5-second")
            assert by_md5 is not None and by_md5.title == "第二篇"
            by_link = await service.find_existing(session, link="https://example.test/3")
            assert by_link is not None and by_link.title == "第三篇"
    finally:
        await engine.dispose()


def test_article_import_and_queries() -> None:
    """校验文章插入与判重、公众号与标题查询、最近文章排序及 md5/link 字段。"""
    asyncio.run(_article_flow())


async def _backfill_article_flow() -> None:
    """校验文章表按公众号标题时间回填 link 与 md5，且重复执行幂等。"""
    engine, factory = await _create_factory()
    try:
        service = ArticleService()
        article = _synthetic_articles()[0]
        async with factory() as session:
            session.add(
                Article(
                    account="金渐成",
                    title=article.title,
                    author=article.author,
                    published_at=parse_published_at(article.time),
                    content=article.content,
                    source="old.md",
                )
            )
            await session.commit()
            updated = await service.backfill_metadata(session, [article])
            assert updated == 1
            row = (await session.execute(select(Article))).scalars().one()
            assert row.link == article.link and row.md5 == article.md5
            assert await service.backfill_metadata(session, [article]) == 0
    finally:
        await engine.dispose()


def test_backfill_article_metadata() -> None:
    """校验已有文章回填 link 与 md5。"""
    asyncio.run(_backfill_article_flow())


def test_parse_published_at() -> None:
    """校验发布时间解析与非法值处理。"""
    parsed = parse_published_at("2026-01-02 08:05")
    assert parsed is not None and parsed.strftime("%Y-%m-%d %H:%M") == "2026-01-02 08:05"
    assert parse_published_at("") is None and parse_published_at("2026/01/02") is None


def test_style_score_schema_validation() -> None:
    """校验评分输出模型的字段约束、字符串数字转换与非法值报错。"""
    assert StyleScore.model_validate({"score": 86, "reason": "细节具体"}) == StyleScore(
        score=86,
        reason="细节具体",
    )
    assert StyleScore.model_validate({"score": "0", "reason": "空"}).score == 0
    assert StyleScore.model_validate({"score": 90.0, "reason": "完整"}).score == 90
    with pytest.raises(ValidationError):
        StyleScore.model_validate({"score": 120, "reason": "超范围"})
    with pytest.raises(ValidationError):
        StyleScore.model_validate({"score": "不是数字", "reason": "x"})
    with pytest.raises(ValidationError):
        StyleScore.model_validate({"reason": "缺分数"})


async def _scorer_structured_flow() -> None:
    """校验评分助手通过 with_structured_output 获取结构化结果并统一处理解析错误。"""
    fake = FakeLLM(
        [
            {"score": 88, "reason": "细节具体"},
            OutputParserException("模型没有返回合法 JSON"),
            {"score": 120, "reason": "超范围"},
        ]
    )
    scorer = StylePromptScorer(fake)
    result = await scorer.score("金渐成", "你是金渐成……")
    print("结构化评分:", result)
    assert result == StyleScore(score=88, reason="细节具体")
    assert [type(item) for item in fake.calls[0]] == [SystemMessage, HumanMessage]
    with pytest.raises(LLMError) as parse_err:
        await scorer.score("金渐成", "提示词")
    print("解析错误:", parse_err.value)
    assert "结构化输出解析失败" in str(parse_err.value)
    with pytest.raises(LLMError) as range_err:
        await scorer.score("金渐成", "提示词")
    assert "结构化输出解析失败" in str(range_err.value)


def test_style_scorer_with_structured_output() -> None:
    """校验评分助手结构化调用、输出模型校验与解析失败报错。"""
    asyncio.run(_scorer_structured_flow())


async def _llm_flow() -> None:
    """校验 ChatOpenAI 按配置创建、请求地址与鉴权头、文本提取及缺密钥提示。"""
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        """记录请求并返回 OpenAI 兼容对话响应。"""
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 1,
                "model": "hy4-flash",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "你好"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    settings = Configuration(
        llm_api_key="sk-test",
        llm_base_url="https://example.test/v1",
        llm_model="hy4-flash",
        llm_temperature=0.2,
        max_retries=0,
    )
    model = create_chat_model(settings)
    assert model.model_name == "hy4-flash"
    assert model.openai_api_base == "https://example.test/v1"
    assert model.temperature == 0.2
    assert model.openai_api_key.get_secret_value() == "sk-test"

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(ok_handler))
    try:
        mock_model = ChatOpenAI(
            model="hy4-flash",
            base_url="https://example.test/v1",
            api_key="sk-test",
            temperature=0.2,
            max_retries=0,
            http_async_client=async_client,
        )
        content = await invoke_text(mock_model, [HumanMessage(content="hi")])
    finally:
        await async_client.aclose()
    assert content == "你好"
    payload = json.loads(seen[0].content)
    assert seen[0].url.path == "/v1/chat/completions"
    assert payload["model"] == "hy4-flash" and payload["temperature"] == 0.2
    assert payload["messages"] == [{"role": "user", "content": "hi"}]
    assert seen[0].headers["authorization"] == "Bearer sk-test"

    def auth_handler(request: httpx.Request) -> httpx.Response:
        """返回 401 鉴权错误，验证错误提示包含 LLM_API_KEY。"""
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    async_auth = httpx.AsyncClient(transport=httpx.MockTransport(auth_handler))
    try:
        bad_model = ChatOpenAI(
            model="hy4-flash",
            base_url="https://example.test/v1",
            api_key="sk-bad",
            max_retries=0,
            http_async_client=async_auth,
        )
        with pytest.raises(LLMError) as err:
            await invoke_text(bad_model, [HumanMessage(content="x")])
    finally:
        await async_auth.aclose()
    print("401 错误:", err.value)
    assert "LLM_API_KEY" in str(err.value)

    with pytest.raises(LLMError, match="LLM_API_KEY"):
        create_chat_model(Configuration(llm_api_key=""))

    structured_seen: list[httpx.Request] = []

    def structured_handler(request: httpx.Request) -> httpx.Response:
        """记录结构化请求并返回评分 JSON。"""
        structured_seen.append(request)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-structured",
                "object": "chat.completion",
                "created": 1,
                "model": "hy4-flash",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": '{"score": 88, "reason": "结构化输出"}',
                        },
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    structured_client = httpx.AsyncClient(transport=httpx.MockTransport(structured_handler))
    try:
        structured_model = ChatOpenAI(
            model="hy4-flash",
            base_url="https://example.test/v1",
            api_key="sk-test",
            max_retries=0,
            http_async_client=structured_client,
        )
        score = await invoke_structured(
            structured_model,
            StyleScore,
            [SystemMessage(content="输出评分 JSON"), HumanMessage(content="待评分提示词")],
        )
    finally:
        await structured_client.aclose()
    print("真实 ChatOpenAI 结构化结果:", score)
    assert score == StyleScore(score=88, reason="结构化输出")
    structured_payload = json.loads(structured_seen[0].content)
    assert structured_payload["response_format"] == {"type": "json_object"}


def test_chat_openai_creation_and_request() -> None:
    """校验 ChatOpenAI 配置映射、请求构造、鉴权错误提示与未配置密钥报错。"""
    asyncio.run(_llm_flow())


async def _seed_articles(factory: async_sessionmaker[AsyncSession]) -> None:
    """写入两个公众号的文章，供风格提示词生成测试使用。"""
    base = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
    async with factory() as session:
        for index in range(1, 26):
            session.add(
                Article(
                    account="金渐成",
                    title=f"T{index:02d}",
                    author="金不换",
                    published_at=base + timedelta(days=index - 1),
                    content=f"第 {index} 篇正文内容",
                    source="seed.md",
                )
            )
        for index in range(1, 3):
            session.add(
                Article(
                    account="其他号",
                    title=f"O{index:02d}",
                    author="甲",
                    published_at=base + timedelta(days=index - 1),
                    content=f"其他号第 {index} 篇正文",
                    source="seed.md",
                )
            )
        await session.commit()


async def _style_flow() -> None:
    """校验风格提示词命中缓存、未命中生成打分落库、刷新与异常路径。"""
    engine, factory = await _create_factory()
    try:
        await _seed_articles(factory)
        fake = FakeLLM(
            [
                "你是公众号「金渐成」的模仿助手，语气冷静克制。",
                {"score": 88, "reason": "语气还原准确"},
            ]
        )
        settings = Configuration(llm_model="hy4-flash")
        service = StyleService(settings=settings, llm=fake)

        async with factory() as session:
            with pytest.raises(ValueError):
                await service.get_prompt(session, "   ")

            prompt = await service.get_prompt(session, "金渐成")
            print("生成提示词:", prompt)
            assert prompt == "你是公众号「金渐成」的模仿助手，语气冷静克制。"
            assert len(fake.calls) == 2

            generator_messages = fake.calls[0]
            assert isinstance(generator_messages[0], SystemMessage)
            assert isinstance(generator_messages[1], HumanMessage)
            generator_text = generator_messages[1].content
            print("生成助手文章条数标记: 文章 20 ->", "## 文章 20" in generator_text)
            assert "## 文章 20" in generator_text and "## 文章 21" not in generator_text
            assert "T25" in generator_text and "T06" in generator_text
            assert "T05" not in generator_text and "T01" not in generator_text
            assert "其他号" not in generator_text and "O01" not in generator_text

            scorer_messages = fake.calls[1]
            assert isinstance(scorer_messages[0], SystemMessage)
            assert isinstance(scorer_messages[1], HumanMessage)
            assert "打分" in scorer_messages[0].content
            assert prompt in scorer_messages[1].content

            record = (
                await session.execute(select(BloggerStyle).where(BloggerStyle.account == "金渐成"))
            ).scalar_one()
            print("落库记录:", record.score, record.article_count, record.model, record.score_reason)
            assert record.prompt == prompt
            assert record.score == 88 and record.score_reason == "语气还原准确"
            assert record.article_count == 20 and record.model == "hy4-flash"

            cached = await service.get_prompt(session, "金渐成")
            assert cached == prompt and len(fake.calls) == 2
            total = await session.scalar(select(func.count()).select_from(BloggerStyle))
            assert total == 1

            fake.responses.extend(
                ["更新后的风格提示词", {"score": 92, "reason": "更详细具体"}]
            )
            refreshed = await service.get_or_generate(session, "金渐成", refresh=True)
            assert refreshed.prompt == "更新后的风格提示词" and refreshed.score == 92
            assert len(fake.calls) == 4
            total = await session.scalar(select(func.count()).select_from(BloggerStyle))
            assert total == 1

            calls_before = len(fake.calls)
            with pytest.raises(NotFoundError) as err:
                await service.get_or_generate(session, "不存在的号")
            print("无文章错误:", err.value.code, err.value.message)
            assert err.value.code == "articles_not_found"
            assert len(fake.calls) == calls_before

            broken = StyleService(
                settings=settings,
                llm=FakeLLM(["一份待评分提示词", "这里没有可解析的评分"]),
            )
            with pytest.raises(LLMError):
                await broken.get_or_generate(session, "其他号")
            other_count = await session.scalar(
                select(func.count()).select_from(BloggerStyle).where(BloggerStyle.account == "其他号")
            )
            assert other_count == 0
    finally:
        await engine.dispose()


def test_style_service_generate_score_and_cache() -> None:
    """校验风格提示词生成、评分落库、缓存复用、刷新与错误处理。"""
    asyncio.run(_style_flow())
