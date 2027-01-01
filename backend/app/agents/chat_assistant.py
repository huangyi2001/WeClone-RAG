"""博主对话的对话命名助手：根据首轮输入生成简短标题，失败时截断输入兜底。"""

from __future__ import annotations

from langchain_core.language_models import BaseChatModel

from app.agents.prompts.chat import MAX_TITLE_LENGTH, build_title_messages
from app.core.chat_model import LLMError, invoke_text

__all__ = ["ConversationNamer", "normalize_title", "shorten_title"]


class ConversationNamer:
    """对话命名助手：根据第一句用户输入生成简短的对话标题。"""

    def __init__(self, llm: BaseChatModel) -> None:
        """保存 LangChain 聊天模型对象。"""
        self.llm = llm

    async def name(self, user_input: str) -> str:
        """调用大模型生成简短标题，调用失败时回退为截断后的用户输入。"""
        try:
            content = await invoke_text(self.llm, build_title_messages(user_input))
        except LLMError:
            return shorten_title(user_input)
        return normalize_title(content, user_input)


def normalize_title(content: str, user_input: str) -> str:
    """清洗模型返回的标题：取首个非空行、去掉包裹符号与标点并限制长度。"""
    for line in content.splitlines():
        text = _clean_title_line(line)
        if text:
            return text[:MAX_TITLE_LENGTH].rstrip()
    return shorten_title(user_input)


def shorten_title(user_input: str) -> str:
    """生成兜底标题：合并空白后截取前若干字。"""
    text = " ".join(user_input.split()).strip()
    if not text:
        return "新对话"
    return text[:MAX_TITLE_LENGTH].rstrip()


def _clean_title_line(line: str) -> str:
    """去掉标题行两端的空白、引号书名号与常见前缀后缀标点。"""
    text = line.strip().strip("\"'“”‘’《》【】「」『』*# ")
    for prefix in ("对话标题：", "对话标题:", "标题：", "标题:"):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
            break
    text = text.strip("\"'“”‘’《》【】「」『』*# ")
    text = text.rstrip("。！？!?.,，;；:：~～ ")
    return " ".join(text.split())
