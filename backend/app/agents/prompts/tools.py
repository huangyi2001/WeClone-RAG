"""工具结果模板与格式化：把 RAG、文章全文与元宝搜索结果转成给模型阅读的文本。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

__all__ = [
    "MAX_RAG_CHARS",
    "MAX_RAG_CONTEXT_CHARS",
    "MAX_WEB_CHARS",
    "format_articles",
    "format_rag_hits",
    "format_web_results",
]

MAX_RAG_CHARS = 800
MAX_RAG_CONTEXT_CHARS = 200
MAX_WEB_CHARS = 1000

RAG_RESULT_PROMPT = """RAG 知识库命中 {count} 条片段：

{items}"""
RAG_EMPTY_PROMPT = "RAG 知识库没有检索到相关内容。"
RAG_ERROR_PROMPT = "RAG 检索失败：{error}。请视为本次没有检索到内容，可以改用其他工具或直接回答。"
RAG_HIT_TEMPLATE = """[{index}] {title} | 公众号：{account} | 作者：{author} | 时间：{time}
链接：{link}
{before}【命中】{hit}{after}"""

ARTICLES_RESULT_PROMPT = """公众号「{account}」中标题为《{title}》的文章共 {count} 篇（完整全文）：

{items}"""
ARTICLES_EMPTY_PROMPT = "公众号「{account}」中没有找到标题为《{title}》的文章。请直接使用 RAG 检索到的片段作答，不要猜测或改写标题，也不要再反复尝试其他标题。"
ARTICLES_ERROR_PROMPT = "获取文章全文失败：{error}。请视为本次没有获取到全文，可直接使用 RAG 检索到的片段作答。"
ARTICLE_HIT_TEMPLATE = """[{index}]《{title}》（{time}）
链接：{link}
{content}"""

WEB_RESULT_PROMPT = """元宝搜索「{query}」返回 {count} 条结果：

{items}"""
WEB_EMPTY_PROMPT = "元宝搜索「{query}」没有返回结果。"
WEB_ERROR_PROMPT = "元宝搜索失败：{error}。请视为本次没有检索到外部信息。"
WEB_HIT_TEMPLATE = """[{index}] {title}（{site} {date}）
{passage}
链接：{url}"""


def format_rag_hits(rag_hits: Sequence[dict[str, Any]]) -> str:
    """把 RAG 命中格式化成编号片段文本，没有命中时返回空结果说明。"""
    if not rag_hits:
        return RAG_EMPTY_PROMPT
    items = [
        _format_rag_hit(hit, index) for index, hit in enumerate(rag_hits, start=1)
    ]
    return RAG_RESULT_PROMPT.format(count=len(rag_hits), items="\n\n".join(items))


def format_articles(
    *,
    account: str,
    title: str,
    articles: Sequence[dict[str, Any]],
) -> str:
    """把按标题获取到的文章格式化成带标题与完整全文的文本，没有命中时返回说明。"""
    if not articles:
        return ARTICLES_EMPTY_PROMPT.format(account=account, title=title)
    items = [
        _format_article(article, index) for index, article in enumerate(articles, start=1)
    ]
    return ARTICLES_RESULT_PROMPT.format(
        account=account,
        title=title,
        count=len(articles),
        items="\n\n".join(items),
    )


def format_web_results(query: str, results: Sequence[dict[str, Any]]) -> str:
    """把元宝搜索结果格式化成带来源、时间与链接的摘要文本，空结果给出说明。"""
    if not results:
        return WEB_EMPTY_PROMPT.format(query=query)
    items = [
        _format_web_result(item, index) for index, item in enumerate(results, start=1)
    ]
    return WEB_RESULT_PROMPT.format(
        query=query,
        count=len(results),
        items="\n\n".join(items),
    )


def _format_rag_hit(hit: dict[str, Any], index: int) -> str:
    """把一条 RAG 命中格式化为带标题、链接、公众号、作者、时间及上下各 N 行原文的片段，命中行以标记区分。"""
    before = "\n".join(
        _truncate_line(str(line), MAX_RAG_CONTEXT_CHARS)
        for line in hit.get("before") or ()
    )
    after = "\n".join(
        _truncate_line(str(line), MAX_RAG_CONTEXT_CHARS)
        for line in hit.get("after") or ()
    )
    return RAG_HIT_TEMPLATE.format(
        index=index,
        title=str(hit.get("title") or "").strip() or "（无标题）",
        account=str(hit.get("account") or "").strip() or "未标注",
        author=str(hit.get("author") or "").strip() or "未标注",
        time=str(hit.get("time") or "").strip() or "未知时间",
        link=str(hit.get("link") or "").strip() or "无链接",
        before=f"{before}\n" if before else "",
        hit=_truncate(str(hit.get("text") or ""), MAX_RAG_CHARS),
        after=f"\n{after}" if after else "",
    )


def _format_article(article: dict[str, Any], index: int) -> str:
    """把一篇公众号文章格式化为带标题、链接与时间的完整全文，不截断正文。"""
    return ARTICLE_HIT_TEMPLATE.format(
        index=index,
        title=str(article.get("title") or "").strip() or "（无标题）",
        time=str(article.get("time") or "").strip() or "未知时间",
        link=str(article.get("link") or "").strip() or "无链接",
        content=str(article.get("content") or ""),
    )


def _format_web_result(item: dict[str, Any], index: int) -> str:
    """把一条元宝搜索结果格式化为带来源、时间与链接的摘要。"""
    return WEB_HIT_TEMPLATE.format(
        index=index,
        title=str(item.get("title") or "").strip() or "（无标题）",
        site=str(item.get("site") or "").strip() or "未知来源",
        date=str(item.get("date") or "").strip() or "未知日期",
        passage=_truncate(str(item.get("passage") or ""), MAX_WEB_CHARS),
        url=str(item.get("url") or "").strip() or "无链接",
    )


def _truncate(text: str, limit: int) -> str:
    """截断过长文本，保留开头并标记省略。"""
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…（后文省略）"


def _truncate_line(text: str, limit: int) -> str:
    """截断过长的单行上下文，保持单行形式并标记省略。"""
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"
