"""博主对话风格的两个助手：一个生成详细提示词，一个对提示词打分。

``StylePromptGenerator`` 读取公众号最近文章生成风格提示词；
``StylePromptScorer`` 对生成的提示词按 100 分制打分并给出理由。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.agents.prompts.blogger_style import (
    StyleSourceArticle,
    build_generator_messages,
    build_scorer_messages,
)
from app.core.llm import LLMClient, LLMError

__all__ = ["StylePromptGenerator", "StylePromptScorer", "StyleScore"]


@dataclass(frozen=True, slots=True)
class StyleScore:
    """评分助手给出的分数与理由。"""

    score: int
    reason: str


class StylePromptGenerator:
    """生成助手：根据公众号文章撰写详细的对话风格提示词。"""

    def __init__(self, llm: LLMClient) -> None:
        """保存对话客户端。"""
        self.llm = llm

    async def generate(self, account: str, articles: Sequence[StyleSourceArticle]) -> str:
        """调用大模型生成风格提示词正文，空结果抛错。"""
        messages = build_generator_messages(account, articles)
        content = await self.llm.achat(messages)
        prompt = content.strip()
        if not prompt:
            raise LLMError("风格提示词生成结果为空")
        return prompt


class StylePromptScorer:
    """评分助手：对生成的风格提示词按 100 分制打分。"""

    def __init__(self, llm: LLMClient) -> None:
        """保存对话客户端。"""
        self.llm = llm

    async def score(self, account: str, prompt: str) -> StyleScore:
        """调用大模型给提示词打分，解析 JSON 结果并校验分数范围。"""
        content = await self.llm.achat(build_scorer_messages(account, prompt))
        return parse_score(content)


def parse_score(content: str) -> StyleScore:
    """解析评分助手返回的文本，提取 0-100 的整数分数与理由。"""
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    data: object = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        matched = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if matched is not None:
            try:
                data = json.loads(matched.group(0))
            except json.JSONDecodeError:
                data = None

    if isinstance(data, dict) and "score" in data:
        raw_score = data.get("score")
        reason = str(data.get("reason") or "").strip()
    else:
        matched = re.search(r"(?:score|分数|评分)\s*[\"']?\s*[:：]?\s*(\d{1,3})", text, re.IGNORECASE)
        if matched is None:
            matched = re.search(r"(\d{1,3})\s*分", text)
        if matched is None:
            raise LLMError(f"评分助手返回格式无法解析: {content[:200]}")
        raw_score = matched.group(1)
        reason = text[:200]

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
