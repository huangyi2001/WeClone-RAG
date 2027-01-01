"""博主对话风格的两个助手：一个生成详细提示词，一个对提示词打分。

``StylePromptGenerator`` 读取公众号最近文章生成风格提示词；
``StylePromptScorer`` 对生成的提示词按 100 分制打分并给出理由。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.output_parsers import JsonOutputParser

from app.agents.prompts.blogger_style import (
    StyleSourceArticle,
    build_generator_messages,
    build_scorer_messages,
)
from app.core.chat_model import LLMError, invoke_text

__all__ = ["StylePromptGenerator", "StylePromptScorer", "StyleScore", "parse_score"]

_JSON_PARSER = JsonOutputParser()


@dataclass(frozen=True, slots=True)
class StyleScore:
    """评分助手给出的分数与理由。"""

    score: int
    reason: str


class StylePromptGenerator:
    """生成助手：根据公众号文章撰写详细的对话风格提示词。"""

    def __init__(self, llm: BaseChatModel) -> None:
        """保存 LangChain 聊天模型对象。"""
        self.llm = llm

    async def generate(self, account: str, articles: Sequence[StyleSourceArticle]) -> str:
        """调用大模型生成风格提示词正文，空结果抛错。"""
        messages = build_generator_messages(account, articles)
        content = await invoke_text(self.llm, messages)
        prompt = content.strip()
        if not prompt:
            raise LLMError("风格提示词生成结果为空")
        return prompt


class StylePromptScorer:
    """评分助手：对生成的风格提示词按 100 分制打分。"""

    def __init__(self, llm: BaseChatModel) -> None:
        """保存 LangChain 聊天模型对象。"""
        self.llm = llm

    async def score(self, account: str, prompt: str) -> StyleScore:
        """调用大模型给提示词打分，解析 JSON 结果并校验分数范围。"""
        content = await invoke_text(self.llm, build_scorer_messages(account, prompt))
        return parse_score(content)


def parse_score(content: str) -> StyleScore:
    """用 LangChain 的 JsonOutputParser 解析评分文本，校验 0-100 的整数分数与理由。"""
    text = content.strip()
    try:
        data = _JSON_PARSER.parse(text)
    except OutputParserException as exc:
        raise LLMError(f"评分助手返回格式无法解析: {content[:200]}") from exc
    if not isinstance(data, dict) or "score" not in data:
        raise LLMError(f"评分助手返回缺少 score 字段: {content[:200]}")
    raw_score = data.get("score")
    reason = str(data.get("reason") or "").strip()
    score = _coerce_score(raw_score)
    if score is None or not 0 <= score <= 100:
        raise LLMError(f"评分助手返回的分数不合法: {raw_score!r}")
    return StyleScore(score=score, reason=reason)


def _coerce_score(value: object) -> int | None:
    """把模型返回的分数（数字或字符串）转成整数，无法转换返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except ValueError:
            return None
    return None
