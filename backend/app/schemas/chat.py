"""博主对话接口的请求与响应模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field

__all__ = [
    "ArticleRefRead",
    "ChatPlanRead",
    "ChatRequest",
    "ChatResponse",
    "RagHitRead",
    "WebResultRead",
]


class ChatRequest(BaseModel):
    """对话请求：所选公众号与用户输入。"""

    account: str = Field(min_length=1, max_length=128, description="选择的公众号名称")
    input: str = Field(min_length=1, max_length=4000, description="用户输入内容")


class ChatPlanRead(BaseModel):
    """规划助手给出的检索决策。"""

    use_rag: bool
    rag_query: str
    use_articles: bool
    article_query: str
    use_web: bool
    web_query: str


class RagHitRead(BaseModel):
    """一条 RAG 命中参考。"""

    id: str
    title: str
    author: str
    time: str
    text: str
    source: str
    chunk_index: int
    distance: float


class ArticleRefRead(BaseModel):
    """一篇被引用的公众号文章信息。"""

    title: str
    time: str


class WebResultRead(BaseModel):
    """一条外网搜索结果。"""

    title: str
    url: str
    site: str
    date: str
    passage: str


class ChatResponse(BaseModel):
    """对话响应：回答、风格提示词、检索计划、参考资料与降级错误。"""

    account: str
    answer: str
    style_prompt: str
    plan: ChatPlanRead
    rag_hits: list[RagHitRead]
    articles: list[ArticleRefRead]
    web_results: list[WebResultRead]
    errors: list[str]
