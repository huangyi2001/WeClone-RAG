"""博主对话的两个助手：规划助手判断是否检索，语气模仿助手汇总资料后作答。"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.agents.prompts.chat import build_imitator_messages, build_planner_messages
from app.core.llm import LLMClient, LLMError

__all__ = ["ChatPlan", "QueryPlanner", "StyleImitator", "fallback_plan", "parse_plan"]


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

    def __init__(self, llm: LLMClient) -> None:
        """保存对话客户端。"""
        self.llm = llm

    async def plan(self, user_input: str, account: str) -> ChatPlan:
        """调用大模型生成检索规划，返回解析后的三项决策。"""
        content = await self.llm.achat(build_planner_messages(account, user_input))
        return parse_plan(content, user_input)


class StyleImitator:
    """语气模仿助手：按博主风格提示词整合用户问题与参考资料生成回答。"""

    def __init__(self, llm: LLMClient) -> None:
        """保存对话客户端。"""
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
    ) -> str:
        """调用大模型生成模仿博主语气的最终回答，空结果抛错。"""
        messages = build_imitator_messages(
            account=account,
            style_prompt=style_prompt,
            user_input=user_input,
            rag_hits=rag_hits,
            articles=articles,
            web_results=web_results,
        )
        content = await self.llm.achat(messages)
        reply = content.strip()
        if not reply:
            raise LLMError("模仿助手回复结果为空")
        return reply


def parse_plan(content: str, user_input: str) -> ChatPlan:
    """解析规划助手返回的 JSON，失败时回退为只用 RAG 检索用户输入。"""
    text = _strip_code_fence(content)
    data = _load_json_object(text)
    if data is None:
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


def _strip_code_fence(content: str) -> str:
    """去掉 Markdown 代码围栏，返回内部文本。"""
    text = content.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _load_json_object(text: str) -> dict[str, Any] | None:
    """从文本中解析 JSON 对象，失败时尝试提取第一个花括号块。"""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        matched = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if matched is None:
            return None
        try:
            data = json.loads(matched.group(0))
        except json.JSONDecodeError:
            return None
    return data if isinstance(data, dict) else None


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
