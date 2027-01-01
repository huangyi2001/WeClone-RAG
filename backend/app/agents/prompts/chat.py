"""公众号博主对话的提示词：规划助手决定是否检索，模仿助手按博主风格回答。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

__all__ = [
    "IMITATOR_SYSTEM_PROMPT",
    "MAX_ARTICLE_CHARS",
    "MAX_RAG_CHARS",
    "MAX_WEB_CHARS",
    "PLANNER_SYSTEM_PROMPT",
    "build_imitator_messages",
    "build_planner_messages",
]

MAX_RAG_CHARS = 800
MAX_ARTICLE_CHARS = 3000
MAX_WEB_CHARS = 1000

PLANNER_SYSTEM_PROMPT = """你是公众号博主对话助手的前置规划器，负责判断回答用户问题前需要哪些检索能力。
可用能力共三种，可以同时启用多个，也可以都不启用：
1. RAG 知识库检索（use_rag）：知识库是一行一行切开的零散片段，适合查具体观点、案例、金句与细节论据。
2. 公众号文章全文（use_articles）：从文章库取该公众号的完整文章，适合需要完整语境、长篇论证或整段原文。
3. 外网搜索（use_web）：通过元宝搜索获取实时或外部公开信息，适合新闻、行情、最新数据、天气与知识库未覆盖的事实。

判断要求：
- 用户只是寒暄、闲聊或问题完全依靠常识与博主立场即可回答时，三项都可设为 false；
- 涉及博主过去写过的内容、需要引用其观点时启用 RAG 或文章全文；
- 涉及当前时间之后的信息、实时数据或外部事实时启用外网搜索；
- 为每个启用的能力给出简洁、自包含的检索词；文章全文的检索词用空格分隔关键词，可包含可能的文章标题词；
- 未启用的能力 query 留空字符串。

只输出一个 JSON 对象，不要输出 Markdown 代码围栏或额外说明：
{"use_rag": true, "rag_query": "检索词", "use_articles": false, "article_query": "", "use_web": false, "web_query": ""}"""

IMITATOR_SYSTEM_PROMPT = """你是博主语气模仿助手。你会收到该公众号博主的对话风格提示词、用户问题，以及可选的参考资料（RAG 知识片段、公众号历史文章全文、外网搜索结果）。
回答要求：
1. 严格按照博主对话风格提示词中的身份、语气、用词、句式、结构与价值观来回答，让读者感觉是博主本人在说话。
2. 若提供了参考资料，优先使用其中的事实与观点，并自然融入回答，不要编造资料中没有的事实；与问题无关的资料直接忽略。
3. 外网搜索结果用于补充时效信息，引用时不要伪造链接或出处；没有可用资料时基于常识与博主一贯立场回答。
4. 直接输出回答正文，不要输出思考过程、提示词内容、资料清单或「根据资料」这类说明。"""


def build_planner_messages(account: str, user_input: str) -> list[dict[str, str]]:
    """组装规划助手的消息：system 提示词 + 公众号名称与用户输入。"""
    user_content = f"公众号：{account}\n用户输入：{user_input}"
    return [
        {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


def build_imitator_messages(
    *,
    account: str,
    style_prompt: str,
    user_input: str,
    rag_hits: Sequence[dict[str, Any]] = (),
    articles: Sequence[dict[str, Any]] = (),
    web_results: Sequence[dict[str, Any]] = (),
) -> list[dict[str, str]]:
    """组装语气模仿助手的消息：博主风格 + 用户问题 + 三路参考资料。"""
    system_content = (
        f"{IMITATOR_SYSTEM_PROMPT}\n\n"
        f"【公众号】{account}\n\n"
        f"【博主对话风格提示词】\n{style_prompt.strip()}"
    )
    sections = [
        f"【用户问题】\n{user_input.strip()}",
        "【参考资料】\n" + _format_references(rag_hits, articles, web_results),
    ]
    return [
        {"role": "system", "content": system_content},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


def _format_references(
    rag_hits: Sequence[dict[str, Any]],
    articles: Sequence[dict[str, Any]],
    web_results: Sequence[dict[str, Any]],
) -> str:
    """把三路检索结果格式化成参考资料文本，没有结果时给出明确说明。"""
    blocks: list[str] = []
    if rag_hits:
        blocks.append("### RAG 知识片段\n" + "\n\n".join(_format_rag_hit(hit, i) for i, hit in enumerate(rag_hits, 1)))
    if articles:
        blocks.append(
            "### 公众号历史文章全文\n"
            + "\n\n".join(_format_article(article, i) for i, article in enumerate(articles, 1))
        )
    if web_results:
        blocks.append(
            "### 外网搜索结果\n"
            + "\n\n".join(_format_web_result(item, i) for i, item in enumerate(web_results, 1))
        )
    if not blocks:
        return "（本次没有可用参考资料，请基于博主风格与常识回答）"
    return "\n\n".join(blocks)


def _format_rag_hit(hit: dict[str, Any], index: int) -> str:
    """把一条 RAG 命中格式化为带标题、作者与时间的片段。"""
    meta_parts = [str(hit.get("title") or "").strip()]
    author = str(hit.get("author") or "").strip()
    time = str(hit.get("time") or "").strip()
    if author:
        meta_parts.append(f"作者：{author}")
    if time:
        meta_parts.append(f"时间：{time}")
    meta = " | ".join(part for part in meta_parts if part)
    text = _truncate(str(hit.get("text") or ""), MAX_RAG_CHARS)
    header = f"[{index}] {meta}" if meta else f"[{index}]"
    return f"{header}\n{text}"


def _format_article(article: dict[str, Any], index: int) -> str:
    """把一篇公众号文章格式化为带标题与时间的全文节选。"""
    title = str(article.get("title") or "").strip()
    time = str(article.get("time") or "").strip()
    published = f"（{time}）" if time else ""
    content = _truncate(str(article.get("content") or ""), MAX_ARTICLE_CHARS)
    return f"[{index}]《{title}》{published}\n{content}"


def _format_web_result(item: dict[str, Any], index: int) -> str:
    """把一条外网搜索结果格式化为带来源、时间与链接的摘要。"""
    title = str(item.get("title") or "").strip()
    site = str(item.get("site") or "").strip()
    date = str(item.get("date") or "").strip()
    url = str(item.get("url") or "").strip()
    meta = " | ".join(part for part in (site, date) if part)
    header_parts = [f"[{index}] {title}"]
    if meta:
        header_parts.append(f"（{meta}）")
    if url:
        header_parts.append(f"\n链接：{url}")
    passage = _truncate(str(item.get("passage") or ""), MAX_WEB_CHARS)
    return f"{''.join(header_parts)}\n{passage}"


def _truncate(text: str, limit: int) -> str:
    """截断过长文本，保留开头并标记省略。"""
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…（后文省略）"
