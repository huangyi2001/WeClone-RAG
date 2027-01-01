"""博主对话风格的两个助手：一个生成详细提示词，一个用结构化输出对提示词打分。"""

from __future__ import annotations

from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from pydantic import BaseModel, Field, field_validator

from app.agents.prompts.blogger_style import (
    StyleSourceArticle,
    build_generator_messages,
    build_scorer_messages,
)
from app.core.chat_model import LLMError, invoke_structured, invoke_text

__all__ = ["StylePromptGenerator", "StylePromptScorer", "StyleScore"]


class StyleScore(BaseModel):
    """评分助手给出的分数与理由，同时作为 with_structured_output 的输出模型。"""

    score: int = Field(ge=0, le=100, description="0 到 100 的整数评分")
    reason: str = Field(default="", description="一句话说明打分理由")

    @field_validator("score", mode="before")
    @classmethod
    def _parse_score(cls, value: object) -> int:
        """把模型返回的数字或字符串分数转成整数，无法转换时抛校验错误。"""
        coerced = _coerce_score(value)
        if coerced is None:
            raise ValueError(f"分数不合法: {value!r}")
        return coerced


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
    """评分助手：通过 with_structured_output 对提示词按 100 分制打分。"""

    def __init__(self, llm: BaseChatModel) -> None:
        """保存 LangChain 聊天模型对象。"""
        self.llm = llm

    async def score(self, account: str, prompt: str) -> StyleScore:
        """调用大模型输出结构化分数与理由，解析或校验失败抛 StructuredOutputError。"""
        return await invoke_structured(
            self.llm,
            StyleScore,
            build_scorer_messages(account, prompt),
        )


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
