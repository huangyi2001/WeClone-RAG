"""博主对话接口的请求与响应模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

__all__ = [
    "AccountListResponse",
    "ArticleRefRead",
    "ChatRequest",
    "ChatResponse",
    "RagHitRead",
    "StreamStartResponse",
    "TokenUsageRead",
    "ToolCallRead",
    "WebResultRead",
]


class ChatRequest(BaseModel):
    """对话请求：所选公众号、用户输入与续聊 thread_id。"""

    account: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="选择的公众号名称，首轮必填，续聊时可省略",
    )
    input: str = Field(min_length=1, max_length=4000, description="用户输入内容")
    thread_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="续聊时传入首轮返回的 thread_id，不传则新建对话",
    )


class ToolCallRead(BaseModel):
    """一次工具调用记录：工具名、入参与是否成功。"""

    name: str
    arguments: dict[str, Any]
    success: bool


class RagHitRead(BaseModel):
    """一条 RAG 命中参考，before / after 为命中行上下各 N 行原文，link 为原文链接。"""

    id: str
    title: str
    author: str
    time: str
    text: str
    source: str
    chunk_index: int
    distance: float
    before: list[str] = Field(default_factory=list)
    after: list[str] = Field(default_factory=list)
    link: str = ""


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


class StreamStartResponse(BaseModel):
    """发起流式对话的响应：流 id、会话 thread_id 与公众号。"""

    stream_id: str
    thread_id: str
    account: str


class AccountListResponse(BaseModel):
    """可对话的公众号名称列表。"""

    accounts: list[str] = Field(default_factory=list)


class TokenUsageRead(BaseModel):
    """一次对话的 token 消耗：输入、输出与合计。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatResponse(BaseModel):
    """对话响应：会话信息、回答、风格提示词、工具调用轨迹、参考资料与错误。"""

    thread_id: str
    title: str
    account: str
    answer: str
    style_prompt: str
    tool_calls: list[ToolCallRead]
    rag_hits: list[RagHitRead]
    articles: list[ArticleRefRead]
    web_results: list[WebResultRead]
    errors: list[str]
    token_usage: TokenUsageRead
