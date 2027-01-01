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
RAG_HIT_TEMPLATE = "[{index}] {meta}\n{body}"
RAG_HIT_NO_META_TEMPLATE = "[{index}]\n{body}"
RAG_HIT_LINE_TEMPLATE = "【命中】{text}"
RAG_CONTEXT_TRUNCATED_TEMPLATE = "{text}…"
RAG_ACCOUNT_TEMPLATE = "公众号：{account}"
RAG_AUTHOR_TEMPLATE = "作者：{author}"
RAG_TIME_TEMPLATE = "时间：{time}"

ARTICLES_RESULT_PROMPT = """公众号「{account}」中标题为《{title}》的文章共 {count} 篇（完整全文）：

{items}"""
ARTICLES_EMPTY_PROMPT = "公众号「{account}」中没有找到标题为《{title}》的文章。请直接使用 RAG 检索到的片段作答，不要猜测或改写标题，也不要再反复尝试其他标题。"
ARTICLES_ERROR_PROMPT = "获取文章全文失败：{error}。请视为本次没有获取到全文，可直接使用 RAG 检索到的片段作答。"
ARTICLE_HIT_TEMPLATE = """[{index}]《{title}》{published}
{content}"""
ARTICLE_PUBLISHED_TEMPLATE = "（{time}）"

WEB_RESULT_PROMPT = """元宝搜索「{query}」返回 {count} 条结果：

{items}"""
WEB_EMPTY_PROMPT = "元宝搜索「{query}」没有返回结果。"
WEB_ERROR_PROMPT = "元宝搜索失败：{error}。请视为本次没有检索到外部信息。"
WEB_HIT_TEMPLATE = """[{index}] {title}{meta}{url}
{passage}"""
WEB_HIT_META_TEMPLATE = "（{meta}）"
WEB_HIT_URL_TEMPLATE = "\n链接：{url}"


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
    """把一条 RAG 命中格式化为带标题、作者、时间及上下各 N 行原文的片段，命中行以标记区分。"""
    title = str(hit.get("title") or "").strip()
    account = str(hit.get("account") or "").strip()
    author = str(hit.get("author") or "").strip()
    time = str(hit.get("time") or "").strip()
    meta_parts = [title]
    if account:
        meta_parts.append(RAG_ACCOUNT_TEMPLATE.format(account=account))
    if author:
        meta_parts.append(RAG_AUTHOR_TEMPLATE.format(author=author))
    if time:
        meta_parts.append(RAG_TIME_TEMPLATE.format(time=time))
    meta = " | ".join(part for part in meta_parts if part)
    lines = [
        _truncate_line(str(line), MAX_RAG_CONTEXT_CHARS)
        for line in hit.get("before") or ()
    ]
    lines.append(
        RAG_HIT_LINE_TEMPLATE.format(
            text=_truncate(str(hit.get("text") or ""), MAX_RAG_CHARS)
        )
    )
    lines.extend(
        _truncate_line(str(line), MAX_RAG_CONTEXT_CHARS)
        for line in hit.get("after") or ()
    )
    template = RAG_HIT_TEMPLATE if meta else RAG_HIT_NO_META_TEMPLATE
    return template.format(index=index, meta=meta, body="\n".join(lines))


def _format_article(article: dict[str, Any], index: int) -> str:
    """把一篇公众号文章格式化为带标题与时间的完整全文，不截断正文。"""
    title = str(article.get("title") or "").strip()
    time = str(article.get("time") or "").strip()
    return ARTICLE_HIT_TEMPLATE.format(
        index=index,
        title=title,
        published=ARTICLE_PUBLISHED_TEMPLATE.format(time=time) if time else "",
        content=str(article.get("content") or ""),
    )


def _format_web_result(item: dict[str, Any], index: int) -> str:
    """把一条元宝搜索结果格式化为带来源、时间与链接的摘要。"""
    title = str(item.get("title") or "").strip()
    site = str(item.get("site") or "").strip()
    date = str(item.get("date") or "").strip()
    url = str(item.get("url") or "").strip()
    meta = " | ".join(part for part in (site, date) if part)
    return WEB_HIT_TEMPLATE.format(
        index=index,
        title=title,
        meta=WEB_HIT_META_TEMPLATE.format(meta=meta) if meta else "",
        url=WEB_HIT_URL_TEMPLATE.format(url=url) if url else "",
        passage=_truncate(str(item.get("passage") or ""), MAX_WEB_CHARS),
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
    return RAG_CONTEXT_TRUNCATED_TEMPLATE.format(text=text[:limit].rstrip())
