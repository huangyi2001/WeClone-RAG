"""博主对话的两个助手：规划助手判断是否检索，语气模仿助手汇总资料后作答。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.output_parsers import JsonOutputParser

from app.agents.prompts.chat import (
    MAX_TITLE_LENGTH,
    build_imitator_messages,
    build_planner_messages,
    build_title_messages,
)
from app.core.chat_model import LLMError, invoke_text

__all__ = [
    "ChatPlan",
    "ConversationNamer",
    "QueryPlanner",
    "StyleImitator",
    "fallback_plan",
    "normalize_title",
    "parse_plan",
    "shorten_title",
]

_JSON_PARSER = JsonOutputParser()


@dataclass(frozen=True, slots=True)
class ChatPlan:
    """规划助手给出的检索决策：是否启用三路能力及对应检索词。"""

    use_rag: bool = False
    rag_query: str = ""
    use_articles: bool = False
    article_query: str = ""
    use_web: bool = False
    web_query: str = ""

    def to_dict(self) -> dict[str, Any]:
        """转成可写入图状态的字典。"""
        return {
            "use_rag": self.use_rag,
            "rag_query": self.rag_query,
            "use_articles": self.use_articles,
            "article_query": self.article_query,
            "use_web": self.use_web,
            "web_query": self.web_query,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChatPlan":
        """从图状态字典还原检索决策。"""
        return cls(
            use_rag=bool(data.get("use_rag", False)),
            rag_query=str(data.get("rag_query") or ""),
            use_articles=bool(data.get("use_articles", False)),
            article_query=str(data.get("article_query") or ""),
            use_web=bool(data.get("use_web", False)),
            web_query=str(data.get("web_query") or ""),
        )


class QueryPlanner:
    """规划助手：根据公众号与用户输入判断是否需要 RAG、文章全文或外网搜索。"""

    def __init__(self, llm: BaseChatModel) -> None:
        """保存 LangChain 聊天模型对象。"""
        self.llm = llm

    async def plan(
        self,
        user_input: str,
        account: str,
        history: Sequence[BaseMessage] = (),
    ) -> ChatPlan:
        """调用大模型生成检索规划，结合历史对话解析指代并返回三项决策。"""
        content = await invoke_text(self.llm, build_planner_messages(account, user_input, history))
        return parse_plan(content, user_input)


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


def parse_plan(content: str, user_input: str) -> ChatPlan:
    """用 LangChain 的 JsonOutputParser 解析规划结果，失败时回退为只用 RAG。"""
    text = content.strip()
    try:
        data = _JSON_PARSER.parse(text)
    except OutputParserException:
        return fallback_plan(user_input)
    if not isinstance(data, dict):
        return fallback_plan(user_input)
    use_rag = _coerce_bool(data.get("use_rag"))
    use_articles = _coerce_bool(data.get("use_articles"))
    use_web = _coerce_bool(data.get("use_web"))
    fallback_query = user_input.strip()
    return ChatPlan(
        use_rag=use_rag,
        rag_query=_query_or_default(data.get("rag_query"), fallback_query) if use_rag else "",
        use_articles=use_articles,
        article_query=_query_or_default(data.get("article_query"), fallback_query)
        if use_articles
        else "",
        use_web=use_web,
        web_query=_query_or_default(data.get("web_query"), fallback_query) if use_web else "",
    )


def fallback_plan(user_input: str) -> ChatPlan:
    """规划结果无法解析时的兜底方案：用用户输入做一次 RAG 检索。"""
    return ChatPlan(use_rag=True, rag_query=user_input.strip())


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
