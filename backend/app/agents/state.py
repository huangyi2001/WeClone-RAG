"""博主对话图的状态、运行时上下文与工具调用轨迹定义。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, ConfigDict, Field, SkipValidation
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.chat_model import TokenUsage
from app.core.web_search import WebSearcher
from app.services.article_service import ArticleService
from app.services.rag_service import RagService
from app.services.style_service import StyleService

__all__ = ["ChatContext", "ChatState", "DeltaCallback", "EventCallback", "ToolCallRecord", "ToolTrace"]

EventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
DeltaCallback = Callable[[str], Awaitable[None]]


@dataclass(slots=True)
class ToolCallRecord:
    """一次工具调用的轨迹记录：工具名、入参与是否成功。"""

    name: str
    arguments: dict[str, Any]
    success: bool = True


@dataclass(slots=True)
class ToolTrace:
    """单次对话运行期间的工具调用记录与检索结果，不进入 checkpoint。"""

    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    rag_hits: list[dict[str, Any]] = field(default_factory=list)
    articles: list[dict[str, Any]] = field(default_factory=list)
    web_results: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def start_call(self, name: str, arguments: dict[str, Any]) -> ToolCallRecord:
        """在工具开始执行时记录调用并返回记录，保证多工具并行时轨迹顺序稳定。"""
        record = ToolCallRecord(name=name, arguments=arguments)
        self.tool_calls.append(record)
        return record

    def mark_failed(self, record: ToolCallRecord) -> None:
        """把一次工具调用记录标记为失败。"""
        record.success = False

    def add_error(self, source: str, message: str) -> None:
        """记录一条工具错误，格式为「来源: 描述」。"""
        self.errors.append(f"{source}: {message}")

    def call_dicts(self) -> list[dict[str, Any]]:
        """把工具调用记录转换成可写入响应的字典列表。"""
        return [
            {"name": record.name, "arguments": record.arguments, "success": record.success}
            for record in self.tool_calls
        ]


class ChatState(TypedDict, total=False):
    """图状态：当前轮输入、风格提示词、对话消息与最终回答。"""

    account: str
    input: str
    messages: Annotated[list[AnyMessage], add_messages]
    style_prompt: str
    answer: str


class ChatContext(BaseModel):
    """单次对话运行上下文：短会话工厂、模型、各服务与工具轨迹，不参与状态持久化。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_factory: SkipValidation[async_sessionmaker[AsyncSession]]
    llm: SkipValidation[BaseChatModel]
    style_service: SkipValidation[StyleService]
    article_service: SkipValidation[ArticleService]
    rag_service: SkipValidation[RagService]
    web_search: SkipValidation[WebSearcher]
    trace: ToolTrace
    rag_top_k: int = 5
    web_count: int = 5
    tool_timeout_seconds: float = 30.0
    history_max_turns: int = 6
    article_content_max_chars: int = 15000
    on_event: SkipValidation[EventCallback | None] = None
    on_delta: SkipValidation[DeltaCallback | None] = None
    usage: TokenUsage = Field(default_factory=TokenUsage)

    async def emit(self, event_type: str, **data: Any) -> None:
        """向事件回调发送一条过程事件（供流式推送展示阶段进度），未接入时静默忽略。"""
        if self.on_event is not None:
            await self.on_event(event_type, data)

    async def emit_delta(self, text: str) -> None:
        """向事件回调发送一段回答文本增量，未接入时静默忽略。"""
        if self.on_delta is not None and text:
            await self.on_delta(text)
