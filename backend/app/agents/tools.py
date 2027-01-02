"""ReAct 工具：把 RAG 检索、按标题获取公众号文章全文与元宝搜索注册为模型可自主调用的工具。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from langchain_core.tools import tool
from langgraph.prebuilt import ToolRuntime

from app.agents.prompts.tools import (
    ARTICLES_ERROR_PROMPT,
    RAG_ERROR_PROMPT,
    WEB_ERROR_PROMPT,
    format_articles,
    format_rag_hits,
    format_web_results,
)
from app.agents.state import ChatContext
from app.core.logging import logger

__all__ = ["CHAT_TOOLS", "RAG_CONTEXT_LINES", "search_articles", "search_rag", "search_yuanbao"]

RAG_CONTEXT_LINES = 3


@tool
async def search_rag(query: str, runtime: ToolRuntime[ChatContext]) -> str:
    """检索当前公众号知识库（RAG）的零散片段，适合查具体观点、案例、金句与细节论据；每条命中会附带原文上下各 3 行上下文。query 为检索词或问句。"""
    context = runtime.context
    account = str(runtime.state.get("account") or "").strip()
    arguments: dict[str, Any] = {"query": query}
    record = context.trace.start_call("search_rag", arguments)
    logger.info("tools | search_rag 查询：{}（公众号={}）", query, account)
    await context.emit("status", stage="tool", tool="search_rag", message="正在检索知识库…")
    try:
        hits = await asyncio.wait_for(
            context.rag_service.asearch(
                query,
                top_k=context.rag_top_k,
                account=account,
                context_lines=RAG_CONTEXT_LINES,
            ),
            timeout=_tool_timeout(context),
        )
    except Exception as exc:
        error = _format_error(exc)
        context.trace.mark_failed(record)
        context.trace.add_error("search_rag", error)
        logger.warning("tools | search_rag 失败：{}", error)
        return RAG_ERROR_PROMPT.format(error=error)
    records = [hit.to_dict() for hit in hits]
    context.trace.rag_hits.extend(records)
    logger.info("tools | search_rag 返回 {} 条（每条附上下各 {} 行）", len(records), RAG_CONTEXT_LINES)
    await context.emit(
        "status",
        stage="tool_done",
        tool="search_rag",
        message="知识库检索完成",
        count=len(records),
    )
    return format_rag_hits(records)


@tool
async def search_articles(title: str, runtime: ToolRuntime[ChatContext]) -> str:
    """按文章标题获取当前公众号某篇文章的完整全文。仅在 RAG 检索到的片段不足以回答问题、确实需要阅读整篇原文时调用；title 必须原样使用 RAG 命中结果中给出的文章标题，不要自行改写，也不要用它当作搜索关键词。"""
    context = runtime.context
    account = str(runtime.state.get("account") or "").strip()
    arguments: dict[str, Any] = {"title": title}
    record = context.trace.start_call("search_articles", arguments)
    logger.info("tools | search_articles 获取文章标题：{}", title)
    await context.emit("status", stage="tool", tool="search_articles", message="正在获取公众号文章全文…")
    try:
        async with context.session_factory() as session:
            rows = await asyncio.wait_for(
                context.article_service.get_by_title(session, account, title),
                timeout=_tool_timeout(context),
            )
            articles = [{"title": row.title, "time": _format_time(row.published_at)} for row in rows]
            payloads = [
                {
                    "title": row.title,
                    "time": _format_time(row.published_at),
                    "link": row.link,
                    "content": _truncate_content(row.content, context.article_content_max_chars),
                }
                for row in rows
            ]
    except Exception as exc:
        error = _format_error(exc)
        context.trace.mark_failed(record)
        context.trace.add_error("search_articles", error)
        logger.warning("tools | search_articles 失败：{}", error)
        return ARTICLES_ERROR_PROMPT.format(error=error)
    context.trace.articles.extend(articles)
    logger.info("tools | search_articles 返回 {} 篇", len(payloads))
    await context.emit(
        "status",
        stage="tool_done",
        tool="search_articles",
        message="公众号文章获取完成",
        count=len(payloads),
    )
    return format_articles(account=account, title=title, articles=payloads)


@tool
async def search_yuanbao(query: str, runtime: ToolRuntime[ChatContext]) -> str:
    """调用元宝联网搜索获取实时或外部公开信息，适合新闻、行情、最新数据等知识库未覆盖的事实。"""
    context = runtime.context
    arguments: dict[str, Any] = {"query": query}
    record = context.trace.start_call("search_yuanbao", arguments)
    logger.info("tools | search_yuanbao 查询：{}", query)
    await context.emit("status", stage="tool", tool="search_yuanbao", message="正在联网搜索…")
    try:
        results = await asyncio.wait_for(
            context.web_search.search(query, count=context.web_count),
            timeout=_tool_timeout(context),
        )
    except Exception as exc:
        error = _format_error(exc)
        context.trace.mark_failed(record)
        context.trace.add_error("search_yuanbao", error)
        logger.warning("tools | search_yuanbao 失败：{}", error)
        return WEB_ERROR_PROMPT.format(error=error)
    records = [result.to_dict() for result in results]
    context.trace.web_results.extend(records)
    logger.info("tools | search_yuanbao 返回 {} 条", len(records))
    await context.emit(
        "status",
        stage="tool_done",
        tool="search_yuanbao",
        message="联网搜索完成",
        count=len(records),
    )
    return format_web_results(query=query, results=records)


CHAT_TOOLS = (search_rag, search_articles, search_yuanbao)


def _format_time(value: datetime | None) -> str:
    """把发布时间格式化成 YYYY-MM-DD HH:MM，空值返回空字符串。"""
    if value is None:
        return ""
    return value.strftime("%Y-%m-%d %H:%M")


def _tool_timeout(context: ChatContext) -> float:
    """返回单个工具执行的超时秒数，最小保留 0.1 秒。"""
    return max(0.1, float(context.tool_timeout_seconds))


def _truncate_content(content: str, max_chars: int) -> str:
    """截断过长的文章正文，保留前 max_chars 个字符并标注已截断。"""
    text = content or ""
    limit = int(max_chars)
    if limit <= 0 or len(text) <= limit:
        return text
    return f"{text[:limit]}…（原文共 {len(text)} 字，已截断）"


def _format_error(exc: Exception) -> str:
    """把工具执行异常格式化成简短的错误描述，超时给出可读提示。"""
    if isinstance(exc, TimeoutError):
        return "执行超时"
    return f"{type(exc).__name__}: {exc}"
