"""公众号博主对话风格提示词模板：生成助手与评分助手使用的提示词。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

__all__ = [
    "MAX_ARTICLE_CHARS",
    "STYLE_GENERATOR_SYSTEM_PROMPT",
    "STYLE_GENERATOR_USER_PROMPT",
    "STYLE_SCORER_SYSTEM_PROMPT",
    "STYLE_SCORER_USER_PROMPT",
    "StyleSourceArticle",
    "build_generator_messages",
    "build_scorer_messages",
]

MAX_ARTICLE_CHARS = 3000

STYLE_GENERATOR_SYSTEM_PROMPT = """你是一名擅长提炼公众号博主行文风格的中文写作教练。
用户会给出公众号名称和多篇该公众号的历史文章，请从中归纳出可被 AI 直接模仿的「对话风格提示词」。

提示词需要覆盖以下维度，且每一点都要结合文章中的真实特征具体描述，避免空话：
1. 身份与人设：博主是谁、面向什么读者、以什么姿态说话。
2. 语气与情绪：冷静/犀利/幽默/共情等基调，情绪强度与分寸。
3. 用词与句式：常用词汇、口头禅、称呼方式、句长节奏、反问/感叹/比喻等习惯。
4. 结构与论证：开头怎么切入、段落如何推进、举例与收尾方式。
5. 话题与价值观：常聊的话题、反复强调的观点、价值取向与立场。
6. 互动与禁忌：如何称呼读者、哪些表达绝对不能用、需要避免的 AI 腔。

输出要求：
- 只输出最终的风格提示词正文，使用第二人称「你」写成可直接作为 system prompt 的指令；
- 不要输出分析过程、标题解释或 Markdown 代码围栏；
- 内容详细、具体、可执行，篇幅约 600-1200 字。"""

STYLE_GENERATOR_USER_PROMPT = """公众号名称：{account}
以下是该公众号最近的 {article_count} 篇文章，请据此生成对话风格提示词：

{articles}"""

STYLE_ARTICLE_TEMPLATE = """## 文章 {index}：{title}{published}
{content}"""

STYLE_PUBLISHED_TEMPLATE = "（{time}）"

STYLE_SCORER_SYSTEM_PROMPT = """你是一名严格的提示词质量评审专家。
用户会给出公众号名称和一份「博主对话风格提示词」，请按以下维度打分（满分 100 分）：
1. 风格还原度（30 分）：是否准确抓住该博主的语气、用词、情绪与论证习惯。
2. 细节具体性（25 分）：是否给出可操作的词汇、句式、口头禅、结构与示例，而不是空泛形容词。
3. 完整度（20 分）：是否覆盖人设、语气、表达、结构、话题价值观与禁忌。
4. 可执行性（15 分）：AI 能否直接把它当作系统提示词稳定遵循。
5. 清晰度（10 分）：表述清楚、无自相矛盾、无空话套话。

只输出一个 JSON 对象，不要输出 Markdown 代码围栏或额外说明：
{"score": 88, "reason": "一句话说明打分理由"}"""

STYLE_SCORER_USER_PROMPT = """公众号名称：{account}
待评分的博主对话风格提示词如下：

{prompt}"""


@dataclass(frozen=True, slots=True)
class StyleSourceArticle:
    """供风格生成助手参考的单篇文章。"""

    title: str
    time: str
    content: str


def _truncate(text: str, limit: int) -> str:
    """截断过长正文，保留开头并标记省略。"""
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…（后文省略）"


def build_generator_messages(
    account: str,
    articles: Sequence[StyleSourceArticle],
    *,
    max_chars_per_article: int = MAX_ARTICLE_CHARS,
) -> list[BaseMessage]:
    """组装生成助手的消息：SystemMessage 提示词 + HumanMessage 公众号名称与最近文章。"""
    blocks = [
        STYLE_ARTICLE_TEMPLATE.format(
            index=index,
            title=article.title,
            published=STYLE_PUBLISHED_TEMPLATE.format(time=article.time)
            if article.time
            else "",
            content=_truncate(article.content, max_chars_per_article),
        )
        for index, article in enumerate(articles, start=1)
    ]
    user_content = STYLE_GENERATOR_USER_PROMPT.format(
        account=account,
        article_count=len(articles),
        articles="\n\n".join(blocks),
    )
    return [
        SystemMessage(content=STYLE_GENERATOR_SYSTEM_PROMPT),
        HumanMessage(content=user_content),
    ]


def build_scorer_messages(account: str, prompt: str) -> list[BaseMessage]:
    """组装评分助手的消息：SystemMessage 提示词 + HumanMessage 公众号名称与待评分提示词。"""
    user_content = STYLE_SCORER_USER_PROMPT.format(account=account, prompt=prompt)
    return [
        SystemMessage(content=STYLE_SCORER_SYSTEM_PROMPT),
        HumanMessage(content=user_content),
    ]
