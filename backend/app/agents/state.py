"""博主对话图的状态与运行时上下文定义。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from app.agents.chat_assistant import QueryPlanner, StyleImitator
    from app.core.web_search import WebSearcher
    from app.services.article_service import ArticleService
    from app.services.rag_service import RagService
    from app.services.style_service import StyleService

__all__ = ["ChatContext", "ChatState"]


class ChatState(TypedDict, total=False):
    """图状态：输入、风格提示词、检索计划、三路检索结果、历史消息与最终回答。"""

    account: str
    input: str
    messages: Annotated[list[AnyMessage], add_messages]
    style_prompt: str
    plan: dict[str, Any]
    rag_hits: list[dict[str, Any]]
    rag_error: str
    articles: list[dict[str, Any]]
    article_error: str
    web_results: list[dict[str, Any]]
    web_error: str
    answer: str


@dataclass(slots=True)
class ChatContext:
    """单次对话运行上下文：数据库会话、各服务与检索参数，不参与状态持久化。"""

    session: AsyncSession
    style_service: StyleService
    article_service: ArticleService
    rag_service: RagService
    web_search: WebSearcher
    planner: QueryPlanner
    imitator: StyleImitator
    rag_top_k: int = 5
    article_limit: int = 3
    web_count: int = 5
