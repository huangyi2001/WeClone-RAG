"""博主对话风格提示词服务：缓存命中直接复用，未命中则调大模型生成并评分后落库。

对话指定公众号博主时调用 ``get_prompt(session, account)``：先查 blogger_styles 表，
没有记录就取该公众号最近 20 篇文章交给生成助手写提示词，再由评分助手打分（满分 100），
生成结果与分数一并写入 blogger_styles。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime

from langchain_core.language_models import BaseChatModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.blogger_style import StylePromptGenerator, StylePromptScorer
from app.agents.prompts.blogger_style import StyleSourceArticle
from app.config import Configuration, get_configuration
from app.core.chat_model import create_chat_model
from app.core.db import get_session_factory
from app.core.exceptions import NotFoundError
from app.models import Article, BloggerStyle
from app.services.article_service import ArticleService

__all__ = ["StyleService"]

DEFAULT_ARTICLE_LIMIT = 20


class StyleService:
    """公众号博主风格提示词：按需生成、评分并缓存。"""

    def __init__(
        self,
        *,
        settings: Configuration | None = None,
        llm: BaseChatModel | None = None,
        generator: StylePromptGenerator | None = None,
        scorer: StylePromptScorer | None = None,
        articles: ArticleService | None = None,
        article_limit: int = DEFAULT_ARTICLE_LIMIT,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        """装配配置、两个助手、文章服务与短会话工厂，对话模型延迟到需要生成时创建。"""
        self.settings = settings or get_configuration()
        self._llm = llm
        self._generator = generator
        self._scorer = scorer
        self.articles = articles or ArticleService(settings=self.settings)
        self.article_limit = max(1, article_limit)
        self._session_factory = session_factory
        self._inflight: dict[str, asyncio.Task[BloggerStyle]] = {}

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """返回短会话工厂，未注入时取项目默认工厂。"""
        if self._session_factory is None:
            self._session_factory = get_session_factory()
        return self._session_factory

    @property
    def llm(self) -> BaseChatModel:
        """返回注入的聊天模型，未注入时按配置创建 ChatOpenAI。"""
        if self._llm is None:
            self._llm = create_chat_model(self.settings)
        return self._llm

    @property
    def generator(self) -> StylePromptGenerator:
        """返回生成助手，未注入时绑定当前聊天模型创建。"""
        if self._generator is None:
            self._generator = StylePromptGenerator(self.llm)
        return self._generator

    @property
    def scorer(self) -> StylePromptScorer:
        """返回评分助手，未注入时绑定当前聊天模型创建。"""
        if self._scorer is None:
            self._scorer = StylePromptScorer(self.llm)
        return self._scorer

    async def get_prompt(self, account: str) -> str:
        """对话前获取公众号博主的风格提示词，缓存优先，未命中自动生成。"""
        return (await self.get_or_generate(account)).prompt

    async def get_or_generate(
        self,
        account: str,
        *,
        refresh: bool = False,
    ) -> BloggerStyle:
        """返回某公众号的风格提示词记录，没有记录或 refresh 为真时生成；同账号并发只生成一次。"""
        name = account.strip()
        if not name:
            raise ValueError("公众号名称不能为空")
        if refresh:
            return await self._generate(name, refresh=True)
        task = self._inflight.get(name)
        if task is None:
            task = asyncio.create_task(self._generate(name, refresh=False))
            self._inflight[name] = task
            task.add_done_callback(lambda done, key=name: self._finish_inflight(key, done))
        return await asyncio.shield(task)

    def _finish_inflight(self, name: str, task: asyncio.Task[BloggerStyle]) -> None:
        """共享生成任务完成后移出进行中表并读取异常，避免未消费异常告警。"""
        if self._inflight.get(name) is task:
            self._inflight.pop(name, None)
        if not task.cancelled():
            task.exception()

    async def _generate(self, name: str, *, refresh: bool) -> BloggerStyle:
        """用短会话读取缓存与文章，在会话外调用模型生成评分，再用短会话落库。"""
        async with self.session_factory() as session:
            existing = await self._get_style(session, name)
        if existing is not None and not refresh:
            return existing

        async with self.session_factory() as session:
            recent = await self.articles.list_recent(session, name, limit=self.article_limit)
            sources = _to_sources(recent)
        if not sources:
            raise NotFoundError(
                f"文章表中没有公众号「{name}」的文章，无法生成风格提示词",
                code="articles_not_found",
            )

        prompt = await self.generator.generate(name, sources)
        evaluation = await self.scorer.score(name, prompt)

        async with self.session_factory() as session:
            record = await self._get_style(session, name)
            if record is None:
                record = BloggerStyle(
                    account=name,
                    prompt=prompt,
                    score=evaluation.score,
                    score_reason=evaluation.reason,
                    article_count=len(sources),
                    model=self.settings.llm_model,
                )
                session.add(record)
            else:
                record.prompt = prompt
                record.score = evaluation.score
                record.score_reason = evaluation.reason
                record.article_count = len(sources)
                record.model = self.settings.llm_model
            await session.commit()
            await session.refresh(record)
            return record

    @staticmethod
    async def _get_style(session: AsyncSession, account: str) -> BloggerStyle | None:
        """按公众号名称查询已缓存的风格提示词记录。"""
        stmt = select(BloggerStyle).where(BloggerStyle.account == account)
        return (await session.execute(stmt)).scalars().first()


def _to_sources(articles: Sequence[Article]) -> list[StyleSourceArticle]:
    """把文章表记录转换成提示词模板使用的文章结构。"""
    return [
        StyleSourceArticle(
            title=article.title,
            time=_format_time(article.published_at),
            content=article.content,
        )
        for article in articles
    ]


def _format_time(value: datetime | None) -> str:
    """把发布时间格式化成 YYYY-MM-DD HH:MM，空值返回空字符串。"""
    if value is None:
        return ""
    return value.strftime("%Y-%m-%d %H:%M")
