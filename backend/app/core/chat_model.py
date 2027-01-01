"""对话模型装配：从配置创建 LangChain ``ChatOpenAI`` 并统一提取回复文本。"""

from __future__ import annotations

from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_openai import ChatOpenAI
from openai import OpenAIError

from app.config import Configuration, get_configuration

__all__ = ["LLMError", "create_chat_model", "invoke_text"]

MessageLike = dict[str, str] | BaseMessage


class LLMError(RuntimeError):
    """对话模型未配置、调用失败或返回结果不合法。"""


def create_chat_model(settings: Configuration | None = None) -> ChatOpenAI:
    """按配置创建腾讯云 TokenHub 的 ChatOpenAI 对象，密钥缺失时给出明确提示。"""
    settings = settings or get_configuration()
    api_key = settings.llm_api_key.get_secret_value()
    if not api_key:
        raise LLMError("LLM_API_KEY 未配置，请在 .env 中设置")
    return ChatOpenAI(
        model=settings.llm_model,
        base_url=settings.llm_base_url,
        api_key=api_key,
        temperature=settings.llm_temperature,
        timeout=settings.request_timeout,
        max_retries=settings.max_retries,
    )


async def invoke_text(model: BaseChatModel, messages: Sequence[MessageLike]) -> str:
    """调用 ChatOpenAI 等聊天模型并返回文本回复，鉴权失败时提示检查配置。"""
    try:
        response = await model.ainvoke(messages)
    except OpenAIError as exc:
        status_code = getattr(exc, "status_code", None)
        if status_code in (401, 403):
            raise LLMError(
                f"对话模型鉴权失败（{status_code}），请检查 .env 中的 LLM_API_KEY: {exc}"
            ) from exc
        raise LLMError(f"对话模型调用失败: {exc}") from exc
    return _message_text(response)


def _message_text(response: AIMessage | BaseMessage) -> str:
    """从模型返回消息中提取纯文本，兼容字符串与分段内容。"""
    if isinstance(response, AIMessage):
        text = response.text
        if isinstance(text, str):
            return text
    content = response.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content
        )
    return str(content or "")
