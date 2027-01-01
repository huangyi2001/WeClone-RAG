"""对话服务：把用户输入与所选公众号交给 LangGraph 图，返回模仿博主的回答与检索轨迹。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from langchain_core.language_models import BaseChatModel

from app.agents.chat_assistant import ChatPlan, QueryPlanner, StyleImitator
from app.agents.graph import get_chat_graph
from app.agents.state import ChatContext
from app.config import Configuration, get_configuration
from app.core.chat_model import LLMError, create_chat_model
from app.core.exceptions import AppError, BadRequestError
from app.core.web_search import WebSearcher, YuanbaoSearchClient
from app.services.article_service import ArticleService
from app.services.rag_service import RagService
from app.services.style_service import StyleService

__all__ = ["ChatResult", "ChatService"]

DEFAULT_RAG_TOP_K = 5
DEFAULT_ARTICLE_LIMIT = 3


@dataclass(frozen=True, slots=True)
class ChatResult:
    """一次博主对话的结果：回答、加载的风格提示词、检索计划与三路参考资料。"""

    account: str
    answer: str
    style_prompt: str
    plan: ChatPlan
    rag_hits: list[dict[str, Any]]
    articles: list[dict[str, Any]]
    web_results: list[dict[str, Any]]
    errors: list[str]


class ChatService:
    """博主对话编排入口：装配各项服务并调用编译后的 LangGraph 图。"""

    def __init__(
        self,
        *,
        settings: Configuration | None = None,
        llm: BaseChatModel | None = None,
        style_service: StyleService | None = None,
        article_service: ArticleService | None = None,
        rag_service: RagService | None = None,
        web_search: WebSearcher | None = None,
        planner: QueryPlanner | None = None,
        imitator: StyleImitator | None = None,
        graph: Any | None = None,
        rag_top_k: int = DEFAULT_RAG_TOP_K,
        article_limit: int = DEFAULT_ARTICLE_LIMIT,
        web_count: int | None = None,
    ) -> None:
        """读取配置并装配默认服务，对话模型与助手延迟创建便于测试注入。"""
        self.settings = settings or get_configuration()
        self._llm = llm
        self.style_service = style_service or StyleService(settings=self.settings, llm=llm)
        self.article_service = article_service or ArticleService(settings=self.settings)
        self.rag_service = rag_service or RagService(settings=self.settings)
        self.web_search = web_search or YuanbaoSearchClient(self.settings)
        self._planner = planner
        self._imitator = imitator
        self.graph = graph or get_chat_graph()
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

    async def answer(
        self,
        session: AsyncSession,
        *,
        account: str,
        input: str,
    ) -> ChatResult:
        """加载所选公众号风格、规划并行检索并由模仿助手生成回答。"""
        name = account.strip()
        text = input.strip()
        if not name:
            raise BadRequestError("公众号名称不能为空", code="account_required")
        if not text:
            raise BadRequestError("用户输入不能为空", code="input_required")

        try:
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
            state = await self.graph.ainvoke({"account": name, "input": text}, context=context)
        except LLMError as exc:
            raise AppError(f"大模型调用失败: {exc}", code="llm_error", status_code=502) from exc

        return ChatResult(
            account=name,
            answer=str(state.get("answer", "")),
            style_prompt=str(state.get("style_prompt", "")),
            plan=ChatPlan.from_dict(state.get("plan", {})),
            rag_hits=list(state.get("rag_hits", [])),
            articles=list(state.get("articles", [])),
            web_results=list(state.get("web_results", [])),
            errors=_collect_errors(state),
        )


def _collect_errors(state: dict[str, Any]) -> list[str]:
    """汇总三路检索节点记录的错误信息。"""
    errors: list[str] = []
    for key in ("rag_error", "article_error", "web_error"):
        message = str(state.get(key) or "").strip()
        if message:
            errors.append(f"{key.removesuffix('_error')}: {message}")
    return errors
