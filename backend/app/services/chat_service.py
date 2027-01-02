"""对话服务：把用户输入与所选公众号交给带 checkpoint 的 ReAct 图，返回回答与工具轨迹。"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.chat_assistant import ConversationNamer
from app.agents.graph import build_chat_graph
from app.agents.state import ChatContext, DeltaCallback, EventCallback, ToolTrace
from app.config import Configuration, get_configuration
from app.core.chat_model import LLMError, TokenUsage, create_chat_model
from app.core.checkpoint import CheckpointerError, get_checkpointer
from app.core.db import get_session_factory
from app.core.exceptions import AppError, BadRequestError, NotFoundError
from app.core.logging import logger
from app.core.web_search import WebSearcher, YuanbaoSearchClient
from app.models import Conversation
from app.services.article_service import ArticleService
from app.services.rag_service import RagService
from app.services.style_service import StyleService
from app.services.usage_service import UsageService

__all__ = ["ChatResult", "ChatService"]

DEFAULT_RAG_TOP_K = 5


@dataclass(frozen=True, slots=True)
class ChatResult:
    """一次博主对话的结果：会话信息、回答、风格提示词、工具调用轨迹与参考资料。"""

    thread_id: str
    title: str
    account: str
    answer: str
    style_prompt: str
    tool_calls: list[dict[str, Any]]
    rag_hits: list[dict[str, Any]]
    articles: list[dict[str, Any]]
    web_results: list[dict[str, Any]]
    errors: list[str]
    token_usage: TokenUsage

    def to_dict(self) -> dict[str, Any]:
        """转成与对话接口响应一致的字典，供非流式接口使用。"""
        return {
            "thread_id": self.thread_id,
            "title": self.title,
            "account": self.account,
            "answer": self.answer,
            "style_prompt": self.style_prompt,
            "tool_calls": self.tool_calls,
            "rag_hits": self.rag_hits,
            "articles": self.articles,
            "web_results": self.web_results,
            "errors": self.errors,
            "token_usage": self.token_usage.as_dict(),
        }

    def to_stream_dict(self) -> dict[str, Any]:
        """转成流式 done 事件的轻量字典，省略风格提示词与检索明细等大字段。"""
        return {
            "thread_id": self.thread_id,
            "title": self.title,
            "account": self.account,
            "answer": self.answer,
            "tool_calls": self.tool_calls,
            "rag_count": len(self.rag_hits),
            "article_count": len(self.articles),
            "web_count": len(self.web_results),
            "errors": self.errors,
            "token_usage": self.token_usage.as_dict(),
        }


class ChatService:
    """博主对话编排入口：管理会话与 thread_id，并调用带 checkpoint 的 ReAct 图。"""

    def __init__(
        self,
        *,
        settings: Configuration | None = None,
        llm: BaseChatModel | None = None,
        checkpointer: BaseCheckpointSaver | None = None,
        style_service: StyleService | None = None,
        article_service: ArticleService | None = None,
        rag_service: RagService | None = None,
        web_search: WebSearcher | None = None,
        namer: ConversationNamer | None = None,
        usage_service: UsageService | None = None,
        graph: Any | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        rag_top_k: int = DEFAULT_RAG_TOP_K,
        web_count: int | None = None,
    ) -> None:
        """读取配置并装配默认服务，对话模型、命名助手、图与会话工厂便于测试注入。"""
        self.settings = settings or get_configuration()
        self._llm = llm
        self._checkpointer = checkpointer
        self.style_service = style_service or StyleService(settings=self.settings, llm=llm)
        self.article_service = article_service or ArticleService(settings=self.settings)
        self.rag_service = rag_service or RagService(settings=self.settings)
        self.web_search = web_search or YuanbaoSearchClient(self.settings)
        self.usage_service = usage_service or UsageService()
        self._namer = namer
        self._graph = graph
        self._compiled_graph: Any | None = None
        self._compiled_checkpointer: BaseCheckpointSaver | None = None
        self._session_factory = session_factory
        self.rag_top_k = max(1, rag_top_k)
        self.web_count = max(1, web_count or self.settings.yuanbao_search_count)

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """返回对话过程使用的短会话工厂，未注入时取项目默认工厂。"""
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
    def namer(self) -> ConversationNamer:
        """返回对话命名助手，未注入时绑定当前聊天模型创建。"""
        if self._namer is None:
            self._namer = ConversationNamer(self.llm)
        return self._namer

    async def prepare_conversation(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        input: str,
        account: str | None = None,
        thread_id: str | None = None,
    ) -> tuple[Conversation, bool]:
        """校验输入与会话归属：首轮新建会话，续聊按 thread_id 加载并校验公众号，返回会话与是否新建。"""
        text = input.strip()
        if not text:
            raise BadRequestError("用户输入不能为空", code="input_required")
        name = (account or "").strip()
        thread = (thread_id or "").strip()
        if thread:
            conversation, is_new = await self._load_conversation(session, thread, user_id, name)
            return conversation, is_new
        conversation, is_new = self._create_conversation(session, user_id, name)
        return conversation, is_new

    async def run_conversation(
        self,
        *,
        thread_id: str,
        user_id: uuid.UUID,
        account: str,
        is_new: bool,
        text: str,
        initial_title: str = "",
        on_event: EventCallback | None = None,
        on_delta: DeltaCallback | None = None,
    ) -> ChatResult:
        """在指定会话上执行一轮对话并限制整轮耗时，超时返回 504 turn_timeout。"""
        timeout = max(1.0, float(self.settings.chat_turn_timeout_seconds))
        try:
            return await asyncio.wait_for(
                self._execute_conversation(
                    thread_id=thread_id,
                    user_id=user_id,
                    account=account,
                    is_new=is_new,
                    text=text,
                    initial_title=initial_title,
                    on_event=on_event,
                    on_delta=on_delta,
                ),
                timeout=timeout,
            )
        except asyncio.TimeoutError as exc:
            logger.warning("chat | 生成超时 thread_id={}，限制 {} 秒", thread_id, timeout)
            raise AppError("生成超时，请稍后重试", code="turn_timeout", status_code=504) from exc

    async def _execute_conversation(
        self,
        *,
        thread_id: str,
        user_id: uuid.UUID,
        account: str,
        is_new: bool,
        text: str,
        initial_title: str = "",
        on_event: EventCallback | None = None,
        on_delta: DeltaCallback | None = None,
    ) -> ChatResult:
        """执行一轮对话的完整流程：跑 ReAct 图、首轮生成标题、用短会话记录用量并刷新会话。"""
        logger.info(
            "chat | {}会话 thread_id={}，公众号={}",
            "新建" if is_new else "续聊",
            thread_id,
            account,
        )
        trace = ToolTrace()
        context = ChatContext(
            session_factory=self.session_factory,
            llm=self.llm,
            style_service=self.style_service,
            article_service=self.article_service,
            rag_service=self.rag_service,
            web_search=self.web_search,
            trace=trace,
            rag_top_k=self.rag_top_k,
            web_count=self.web_count,
            tool_timeout_seconds=self.settings.chat_tool_timeout_seconds,
            history_max_turns=self.settings.chat_history_max_turns,
            article_content_max_chars=self.settings.article_content_max_chars,
            on_event=on_event,
            on_delta=on_delta,
        )
        graph = await self.resolve_graph()
        logger.info("chat | 对话图就绪，开始执行")
        config = self.settings.runnable_config(thread_id=thread_id)
        try:
            state = await graph.ainvoke(
                {"account": account, "input": text},
                config=config,
                context=context,
            )
        except LLMError as exc:
            raise AppError(f"大模型调用失败: {exc}", code="llm_error", status_code=502) from exc

        title = initial_title
        if is_new:
            title = await self.namer.name(text)
            logger.info("chat | 对话标题：{}", title)
        logger.info(
            "chat | token 消耗 总计={}（输入={}，输出={}）",
            context.usage.total_tokens,
            context.usage.prompt_tokens,
            context.usage.completion_tokens,
        )
        async with self.session_factory() as session:
            await self.usage_service.record(
                session,
                user_id=user_id,
                thread_id=thread_id,
                account=account,
                usage=context.usage,
            )
            stored = await session.get(Conversation, thread_id)
            if stored is not None:
                stored.title = title
                stored.updated_at = datetime.now(timezone.utc)
            await session.commit()
        return ChatResult(
            thread_id=thread_id,
            title=title,
            account=account,
            answer=str(state.get("answer", "")),
            style_prompt=str(state.get("style_prompt", "")),
            tool_calls=trace.call_dicts(),
            rag_hits=trace.rag_hits,
            articles=trace.articles,
            web_results=trace.web_results,
            errors=trace.errors,
            token_usage=context.usage,
        )

    async def answer(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        input: str,
        account: str | None = None,
        thread_id: str | None = None,
    ) -> ChatResult:
        """首轮新建会话并生成标题，后续按 thread_id 续聊并复用 checkpoint 中的历史消息。"""
        conversation, is_new = await self.prepare_conversation(
            session,
            user_id=user_id,
            input=input,
            account=account,
            thread_id=thread_id,
        )
        target_thread = conversation.thread_id
        owner_id = conversation.user_id
        name = conversation.account
        initial_title = conversation.title
        await session.commit()
        return await self.run_conversation(
            thread_id=target_thread,
            user_id=owner_id,
            account=name,
            is_new=is_new,
            text=input.strip(),
            initial_title=initial_title,
        )

    async def delete_thread_state(self, thread_id: str) -> None:
        """删除某个对话在 checkpointer 中的短期记忆，存储不可用时只记录警告。"""
        try:
            graph = await self.resolve_graph()
        except AppError as exc:
            logger.warning("checkpoint | 删除对话 {} 的短期记忆跳过：{}", thread_id, exc.message)
            return
        checkpointer = (
            self._compiled_checkpointer
            or getattr(graph, "checkpointer", None)
            or self._checkpointer
        )
        if checkpointer is None or not hasattr(checkpointer, "adelete_thread"):
            return
        try:
            await checkpointer.adelete_thread(thread_id)
        except Exception as exc:
            logger.warning("checkpoint | 删除对话 {} 的短期记忆失败：{}", thread_id, exc)

    def _create_conversation(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        account: str,
    ) -> tuple[Conversation, bool]:
        """为首次对话新建会话记录并生成供前端续聊的 thread_id。"""
        if not account:
            raise BadRequestError("公众号名称不能为空", code="account_required")
        conversation = Conversation(
            thread_id=uuid.uuid4().hex,
            user_id=user_id,
            account=account,
            title="",
        )
        session.add(conversation)
        return conversation, True

    async def _load_conversation(
        self,
        session: AsyncSession,
        thread_id: str,
        user_id: uuid.UUID,
        account: str,
    ) -> tuple[Conversation, bool]:
        """按 thread_id 加载当前用户拥有的会话，校验归属与所选公众号。"""
        conversation = await session.get(Conversation, thread_id)
        if conversation is None or conversation.user_id != user_id:
            raise NotFoundError("对话不存在", code="conversation_not_found")
        if account and account != conversation.account:
            raise BadRequestError("公众号与当前对话不一致", code="account_mismatch")
        return conversation, False

    async def resolve_graph(self) -> Any:
        """返回带 checkpoint 的编译图，按 checkpointer 实例缓存避免重复编译。"""
        if self._graph is not None:
            return self._graph
        try:
            checkpointer = await self._resolve_checkpointer()
        except CheckpointerError as exc:
            raise AppError(
                f"短期记忆存储不可用: {exc}",
                code="checkpoint_unavailable",
                status_code=503,
            ) from exc
        if self._compiled_graph is None or self._compiled_checkpointer is not checkpointer:
            self._compiled_graph = build_chat_graph(checkpointer)
            self._compiled_checkpointer = checkpointer
        return self._compiled_graph

    async def _resolve_checkpointer(self) -> BaseCheckpointSaver:
        """返回注入的 checkpointer，未注入时按 DATABASE_URL 使用对应的持久化实例。"""
        if self._checkpointer is not None:
            return self._checkpointer
        manager = get_checkpointer(self.settings)
        return await manager.get()
