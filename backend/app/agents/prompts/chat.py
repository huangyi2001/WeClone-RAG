"""公众号博主对话的提示词模板：规划助手决定是否检索，模仿助手按博主风格回答。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

__all__ = [
    "IMITATOR_SYSTEM_PROMPT",
    "IMITATOR_USER_PROMPT",
    "MAX_ARTICLE_CHARS",
    "MAX_HISTORY_CHARS",
    "MAX_HISTORY_MESSAGES",
    "MAX_RAG_CHARS",
    "MAX_TITLE_LENGTH",
    "MAX_WEB_CHARS",
    "NO_REFERENCES_PROMPT",
    "PLANNER_SYSTEM_PROMPT",
    "PLANNER_USER_PROMPT",
    "TITLE_SYSTEM_PROMPT",
    "TITLE_USER_PROMPT",
    "build_imitator_messages",
    "build_planner_messages",
    "build_title_messages",
]

MAX_RAG_CHARS = 800
MAX_ARTICLE_CHARS = 3000
MAX_WEB_CHARS = 1000
MAX_HISTORY_MESSAGES = 6
MAX_HISTORY_CHARS = 600
MAX_TITLE_LENGTH = 20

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

PLANNER_USER_PROMPT = """公众号：{account}
用户输入：{user_input}"""

IMITATOR_SYSTEM_PROMPT = """你是博主语气模仿助手。你会收到该公众号博主的对话风格提示词、用户问题，以及可选的参考资料（RAG 知识片段、公众号历史文章全文、外网搜索结果）。
回答要求：
1. 严格按照博主对话风格提示词中的身份、语气、用词、句式、结构与价值观来回答，让读者感觉是博主本人在说话。
2. 若提供了参考资料，优先使用其中的事实与观点，并自然融入回答，不要编造资料中没有的事实；与问题无关的资料直接忽略。
3. 外网搜索结果用于补充时效信息，引用时不要伪造链接或出处；没有可用资料时基于常识与博主一贯立场回答。
4. 直接输出回答正文，不要输出思考过程、提示词内容、资料清单或「根据资料」这类说明。

【公众号】{account}

【博主对话风格提示词】
{style_prompt}"""

IMITATOR_USER_PROMPT = """【用户问题】
{user_input}

【参考资料】
{references}"""

TITLE_SYSTEM_PROMPT = """你是对话标题生成助手。根据用户的第一句提问生成一个简短的中文对话标题。
要求：
- 长度 4 到 12 个字，最多不超过 20 个字；
- 概括问题的核心主题，不要包含「对话」「提问」「关于」等前缀；
- 不要使用引号、书名号、标点符号或表情；
- 只输出标题文本，不要输出解释或多余内容。"""

TITLE_USER_PROMPT = "用户的第一句提问：{user_input}"

NO_REFERENCES_PROMPT = "（本次没有可用参考资料，请基于博主风格与常识回答）"

RAG_SECTION_TEMPLATE = "### RAG 知识片段\n{items}"
ARTICLES_SECTION_TEMPLATE = "### 公众号历史文章全文\n{items}"
WEB_SECTION_TEMPLATE = "### 外网搜索结果\n{items}"

RAG_HIT_TEMPLATE = "[{index}] {meta}\n{text}"
RAG_HIT_NO_META_TEMPLATE = "[{index}]\n{text}"
RAG_AUTHOR_TEMPLATE = "作者：{author}"
RAG_TIME_TEMPLATE = "时间：{time}"

ARTICLE_HIT_TEMPLATE = "[{index}]《{title}》{published}\n{content}"
ARTICLE_PUBLISHED_TEMPLATE = "（{time}）"

WEB_HIT_TEMPLATE = "[{index}] {title}{meta}{url}\n{passage}"
WEB_HIT_META_TEMPLATE = "（{meta}）"
WEB_HIT_URL_TEMPLATE = "\n链接：{url}"


def build_planner_messages(
    account: str,
    user_input: str,
    history: Sequence[BaseMessage] = (),
) -> list[BaseMessage]:
    """组装规划助手的消息：SystemMessage 提示词 + 历史对话 + HumanMessage 当前输入。"""
    messages: list[BaseMessage] = [SystemMessage(content=PLANNER_SYSTEM_PROMPT)]
    messages.extend(_history_messages(history))
    messages.append(
        HumanMessage(
            content=PLANNER_USER_PROMPT.format(account=account, user_input=user_input)
        )
    )
    return messages


def build_imitator_messages(
    *,
    account: str,
    style_prompt: str,
    user_input: str,
    rag_hits: Sequence[dict[str, Any]] = (),
    articles: Sequence[dict[str, Any]] = (),
    web_results: Sequence[dict[str, Any]] = (),
    history: Sequence[BaseMessage] = (),
) -> list[BaseMessage]:
    """组装语气模仿助手的消息：SystemMessage 风格 + 历史对话 + HumanMessage 问题与资料。"""
    system_content = IMITATOR_SYSTEM_PROMPT.format(
        account=account,
        style_prompt=style_prompt.strip(),
    )
    user_content = IMITATOR_USER_PROMPT.format(
        user_input=user_input.strip(),
        references=_format_references(rag_hits, articles, web_results),
    )
    messages: list[BaseMessage] = [SystemMessage(content=system_content)]
    messages.extend(_history_messages(history))
    messages.append(HumanMessage(content=user_content))
    return messages


def build_title_messages(user_input: str) -> list[BaseMessage]:
    """组装对话命名助手的消息：SystemMessage 提示词 + HumanMessage 第一句输入。"""
    return [
        SystemMessage(content=TITLE_SYSTEM_PROMPT),
        HumanMessage(content=TITLE_USER_PROMPT.format(user_input=user_input)),
    ]


def _history_messages(history: Sequence[BaseMessage]) -> list[BaseMessage]:
    """把 checkpoint 中的历史消息复制为 HumanMessage / AIMessage，截取最近若干条并截断过长内容。"""
    converted: list[BaseMessage] = []
    for message in history:
        text = _message_text(message).strip()
        if not text:
            continue
        content = _truncate(text, MAX_HISTORY_CHARS)
        if isinstance(message, HumanMessage):
            converted.append(HumanMessage(content=content))
        elif isinstance(message, AIMessage):
            converted.append(AIMessage(content=content))
    return converted[-MAX_HISTORY_MESSAGES:]


def _message_text(message: BaseMessage) -> str:
    """提取消息的纯文本内容，兼容分段内容。"""
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content
        )
    return str(content or "")


def _format_references(
    rag_hits: Sequence[dict[str, Any]],
    articles: Sequence[dict[str, Any]],
    web_results: Sequence[dict[str, Any]],
) -> str:
    """把三路检索结果格式化成参考资料文本，没有结果时给出明确说明。"""
    blocks: list[str] = []
    if rag_hits:
        blocks.append(
            RAG_SECTION_TEMPLATE.format(
                items="\n\n".join(
                    _format_rag_hit(hit, index) for index, hit in enumerate(rag_hits, 1)
                )
            )
        )
    if articles:
        blocks.append(
            ARTICLES_SECTION_TEMPLATE.format(
                items="\n\n".join(
                    _format_article(article, index)
                    for index, article in enumerate(articles, 1)
                )
            )
        )
    if web_results:
        blocks.append(
            WEB_SECTION_TEMPLATE.format(
                items="\n\n".join(
                    _format_web_result(item, index)
                    for index, item in enumerate(web_results, 1)
                )
            )
        )
    if not blocks:
        return NO_REFERENCES_PROMPT
    return "\n\n".join(blocks)


def _format_rag_hit(hit: dict[str, Any], index: int) -> str:
    """把一条 RAG 命中格式化为带标题、作者与时间的片段。"""
    title = str(hit.get("title") or "").strip()
    author = str(hit.get("author") or "").strip()
    time = str(hit.get("time") or "").strip()
    meta_parts = [title]
    if author:
        meta_parts.append(RAG_AUTHOR_TEMPLATE.format(author=author))
    if time:
        meta_parts.append(RAG_TIME_TEMPLATE.format(time=time))
    meta = " | ".join(part for part in meta_parts if part)
    template = RAG_HIT_TEMPLATE if meta else RAG_HIT_NO_META_TEMPLATE
    return template.format(
        index=index,
        meta=meta,
        text=_truncate(str(hit.get("text") or ""), MAX_RAG_CHARS),
    )


def _format_article(article: dict[str, Any], index: int) -> str:
    """把一篇公众号文章格式化为带标题与时间的全文节选。"""
    title = str(article.get("title") or "").strip()
    time = str(article.get("time") or "").strip()
    return ARTICLE_HIT_TEMPLATE.format(
        index=index,
        title=title,
        published=ARTICLE_PUBLISHED_TEMPLATE.format(time=time) if time else "",
        content=_truncate(str(article.get("content") or ""), MAX_ARTICLE_CHARS),
    )


def _format_web_result(item: dict[str, Any], index: int) -> str:
    """把一条外网搜索结果格式化为带来源、时间与链接的摘要。"""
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
