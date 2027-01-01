"""对话服务：把用户输入与所选公众号交给带 checkpoint 的 LangGraph 图，返回回答与检索轨迹。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.chat_assistant import ChatPlan, ConversationNamer, QueryPlanner, StyleImitator
from app.agents.graph import build_chat_graph
from app.agents.state import ChatContext
from app.config import Configuration, get_configuration
from app.core.chat_model import LLMError, create_chat_model
from app.core.checkpoint import CheckpointerError, get_postgres_checkpointer
from app.core.exceptions import AppError, BadRequestError, NotFoundError
from app.core.web_search import WebSearcher, YuanbaoSearchClient
from app.models import Conversation
from app.services.article_service import ArticleService
from app.services.rag_service import RagService
from app.services.style_service import StyleService

__all__ = ["ChatResult", "ChatService"]

DEFAULT_RAG_TOP_K = 5
DEFAULT_ARTICLE_LIMIT = 3


@dataclass(frozen=True, slots=True)
class ChatResult:
    """一次博主对话的结果：会话信息、回答、加载的风格提示词、检索计划与参考资料。"""

    thread_id: str
    title: str
    account: str
    answer: str
    style_prompt: str
    plan: ChatPlan
    rag_hits: list[dict[str, Any]]
    articles: list[dict[str, Any]]
    web_results: list[dict[str, Any]]
    errors: list[str]


class ChatService:
    """博主对话编排入口：管理会话与 thread_id，并调用带 checkpoint 的 LangGraph 图。"""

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
        planner: QueryPlanner | None = None,
        imitator: StyleImitator | None = None,
        namer: ConversationNamer | None = None,
        graph: Any | None = None,
        rag_top_k: int = DEFAULT_RAG_TOP_K,
        article_limit: int = DEFAULT_ARTICLE_LIMIT,
        web_count: int | None = None,
    ) -> None:
        """读取配置并装配默认服务，对话模型、助手与图延迟创建便于测试注入。"""
        self.settings = settings or get_configuration()
        self._llm = llm
        self._checkpointer = checkpointer
        self.style_service = style_service or StyleService(settings=self.settings, llm=llm)
        self.article_service = article_service or ArticleService(settings=self.settings)
        self.rag_service = rag_service or RagService(settings=self.settings)
        self.web_search = web_search or YuanbaoSearchClient(self.settings)
        self._planner = planner
        self._imitator = imitator
        self._namer = namer
        self._graph = graph
        self._compiled_graph: Any | None = None
        self._compiled_checkpointer: BaseCheckpointSaver | None = None
        self.rag_top_k = max(1, rag_top_k)
        self.article_limit = max(1, article_limit)
        self.web_count = max(1, web_count or self.settings.yuanbao_search_count)

    @property
    def llm(self) -> BaseChatModel:
        """返回注入的聊天模型，未注入时按配置创建 ChatOpenAI。"""
        if self._llm is None:
            self._llm = create_chat_model(self.settings)
        return self._llm

    @property
    def planner(self) -> QueryPlanner:
        """返回规划助手，未注入时绑定当前聊天模型创建。"""
        if self._planner is None:
            self._planner = QueryPlanner(self.llm)
        return self._planner

    @property
    def imitator(self) -> StyleImitator:
        """返回语气模仿助手，未注入时绑定当前聊天模型创建。"""
        if self._imitator is None:
            self._imitator = StyleImitator(self.llm)
        return self._imitator

    @property
    def namer(self) -> ConversationNamer:
        """返回对话命名助手，未注入时绑定当前聊天模型创建。"""
        if self._namer is None:
            self._namer = ConversationNamer(self.llm)
        return self._namer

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
        text = input.strip()
        if not text:
            raise BadRequestError("用户输入不能为空", code="input_required")
        name = (account or "").strip()
        thread = (thread_id or "").strip()
        if thread:
            conversation, is_new = await self._load_conversation(session, thread, user_id, name)
            name = conversation.account
        else:
            conversation, is_new = self._create_conversation(session, user_id, name)
            name = conversation.account

        context = ChatContext(
            session=session,
            style_service=self.style_service,
            article_service=self.article_service,
            rag_service=self.rag_service,
            web_search=self.web_search,
            planner=self.planner,
            imitator=self.imitator,
            rag_top_k=self.rag_top_k,
            article_limit=self.article_limit,
            web_count=self.web_count,
        )
        graph = await self._resolve_graph()
        config = self.settings.runnable_config(thread_id=conversation.thread_id)
        try:
            state = await graph.ainvoke(
                {"account": name, "input": text},
                config=config,
                context=context,
            )
        except LLMError as exc:
            raise AppError(f"大模型调用失败: {exc}", code="llm_error", status_code=502) from exc

        if is_new:
            conversation.title = await self.namer.name(text)
        await session.commit()
        return ChatResult(
            thread_id=conversation.thread_id,
            title=conversation.title,
            account=name,
            answer=str(state.get("answer", "")),
            style_prompt=str(state.get("style_prompt", "")),
            plan=ChatPlan.from_dict(state.get("plan", {})),
            rag_hits=list(state.get("rag_hits", [])),
            articles=list(state.get("articles", [])),
            web_results=list(state.get("web_results", [])),
            errors=_collect_errors(state),
        )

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

    async def _resolve_graph(self) -> Any:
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
        """返回注入的 checkpointer，未注入时使用 PostgreSQL 持久化实例。"""
        if self._checkpointer is not None:
            return self._checkpointer
        manager = get_postgres_checkpointer(self.settings)
        return await manager.get()


def _collect_errors(state: dict[str, Any]) -> list[str]:
    """汇总三路检索节点记录的错误信息。"""
    errors: list[str] = []
    for key in ("rag_error", "article_error", "web_error"):
        message = str(state.get(key) or "").strip()
        if message:
            errors.append(f"{key.removesuffix('_error')}: {message}")
    return errors
