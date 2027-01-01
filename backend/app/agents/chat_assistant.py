"""博主对话的助手：规划助手输出结构化检索决策，模仿助手作答，命名助手生成标题。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agents.prompts.chat import (
    MAX_TITLE_LENGTH,
    build_imitator_messages,
    build_planner_messages,
    build_title_messages,
)
from app.core.chat_model import (
    LLMError,
    StructuredOutputError,
    invoke_structured,
    invoke_text,
)

__all__ = [
    "ChatPlan",
    "ConversationNamer",
    "QueryPlanner",
    "StyleImitator",
    "fallback_plan",
    "normalize_title",
    "shorten_title",
]


class ChatPlan(BaseModel):
    """规划助手给出的检索决策，同时作为 with_structured_output 的输出模型。"""

    model_config = ConfigDict(extra="ignore")

    use_rag: bool = Field(default=False, description="是否需要 RAG 知识库检索")
    rag_query: str = Field(default="", description="RAG 检索词，未启用时留空")
    use_articles: bool = Field(default=False, description="是否需要公众号文章全文")
    article_query: str = Field(default="", description="文章全文检索词，未启用时留空")
    use_web: bool = Field(default=False, description="是否需要外网搜索")
    web_query: str = Field(default="", description="外网搜索词，未启用时留空")

    @field_validator("use_rag", "use_articles", "use_web", mode="before")
    @classmethod
    def _parse_bool(cls, value: object) -> bool:
        """把模型返回的布尔值（含常见中英文写法）转成 bool。"""
        return _coerce_bool(value)

    @field_validator("rag_query", "article_query", "web_query", mode="before")
    @classmethod
    def _parse_query(cls, value: object) -> str:
        """把空值归一化为空字符串，其余检索词转成字符串。"""
        return "" if value is None else str(value)

    def to_dict(self) -> dict[str, Any]:
        """转成可写入图状态的字典。"""
        return self.model_dump()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChatPlan":
        """从图状态字典还原检索决策。"""
        return cls.model_validate(data)


class QueryPlanner:
    """规划助手：通过结构化输出判断是否需要 RAG、文章全文或外网搜索。"""

    def __init__(self, llm: BaseChatModel) -> None:
        """保存 LangChain 聊天模型对象。"""
        self.llm = llm

    async def plan(
        self,
        user_input: str,
        account: str,
        history: Sequence[BaseMessage] = (),
    ) -> ChatPlan:
        """调用大模型输出结构化检索规划，解析失败时回退为只用 RAG。"""
        try:
            plan = await invoke_structured(
                self.llm,
                ChatPlan,
                build_planner_messages(account, user_input, history),
            )
        except StructuredOutputError:
            return fallback_plan(user_input)
        return _normalize_plan(plan, user_input)


class StyleImitator:
    """语气模仿助手：按博主风格提示词整合用户问题与参考资料生成回答。"""

    def __init__(self, llm: BaseChatModel) -> None:
        """保存 LangChain 聊天模型对象。"""
        self.llm = llm

    async def answer(
        self,
        *,
        account: str,
        style_prompt: str,
        user_input: str,
        rag_hits: Sequence[dict[str, Any]] = (),
        articles: Sequence[dict[str, Any]] = (),
        web_results: Sequence[dict[str, Any]] = (),
        history: Sequence[BaseMessage] = (),
    ) -> str:
        """调用大模型生成模仿博主语气的最终回答，空结果抛错。"""
        messages = build_imitator_messages(
            account=account,
            style_prompt=style_prompt,
            user_input=user_input,
            rag_hits=rag_hits,
            articles=articles,
            web_results=web_results,
            history=history,
        )
        content = await invoke_text(self.llm, messages)
        reply = content.strip()
        if not reply:
            raise LLMError("模仿助手回复结果为空")
        return reply


class ConversationNamer:
    """对话命名助手：根据第一句用户输入生成简短的对话标题。"""

    def __init__(self, llm: BaseChatModel) -> None:
        """保存 LangChain 聊天模型对象。"""
        self.llm = llm

    async def name(self, user_input: str) -> str:
        """调用大模型生成简短标题，调用失败时回退为截断后的用户输入。"""
        try:
            content = await invoke_text(self.llm, build_title_messages(user_input))
        except LLMError:
            return shorten_title(user_input)
        return normalize_title(content, user_input)


def fallback_plan(user_input: str) -> ChatPlan:
    """规划结果无法解析时的兜底方案：用用户输入做一次 RAG 检索。"""
    return ChatPlan(use_rag=True, rag_query=user_input.strip())


def normalize_title(content: str, user_input: str) -> str:
    """清洗模型返回的标题：取首个非空行、去掉包裹符号与标点并限制长度。"""
    for line in content.splitlines():
        text = _clean_title_line(line)
        if text:
            return text[:MAX_TITLE_LENGTH].rstrip()
    return shorten_title(user_input)


def shorten_title(user_input: str) -> str:
    """生成兜底标题：合并空白后截取前若干字。"""
    text = " ".join(user_input.split()).strip()
    if not text:
        return "新对话"
    return text[:MAX_TITLE_LENGTH].rstrip()


def _normalize_plan(plan: ChatPlan, user_input: str) -> ChatPlan:
    """按用户输入补全启用能力的检索词，并清空未启用能力的检索词。"""
    fallback = user_input.strip()
    return ChatPlan(
        use_rag=plan.use_rag,
        rag_query=_query_or_default(plan.rag_query, fallback) if plan.use_rag else "",
        use_articles=plan.use_articles,
        article_query=_query_or_default(plan.article_query, fallback)
        if plan.use_articles
        else "",
        use_web=plan.use_web,
        web_query=_query_or_default(plan.web_query, fallback) if plan.use_web else "",
    )


def _coerce_bool(value: object) -> bool:
    """把模型返回的布尔值（含常见中英文写法）转成 bool。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "y", "是", "需要"}
    return False


def _query_or_default(value: object, default: str) -> str:
    """读取检索词，为空时回退到用户输入。"""
    text = str(value or "").strip()
    return text or default


def _clean_title_line(line: str) -> str:
    """去掉标题行两端的空白、引号书名号与常见前缀后缀标点。"""
    text = line.strip().strip("\"'“”‘’《》【】「」『』*# ")
    for prefix in ("对话标题：", "对话标题:", "标题：", "标题:"):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
            break
    text = text.strip("\"'“”‘’《》【】「」『』*# ")
    text = text.rstrip("。！？!?.,，;；:：~～ ")
    return " ".join(text.split())
