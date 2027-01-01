"""对话模型装配：从配置创建 LangChain ``ChatOpenAI``，统一文本与结构化输出调用。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, TypeVar

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.runnables import Runnable
from langchain_openai import ChatOpenAI
from openai import OpenAIError
from pydantic import BaseModel, ValidationError

from app.config import Configuration, get_configuration

__all__ = [
    "LLMError",
    "STRUCTURED_OUTPUT_METHOD",
    "StructuredOutputError",
    "create_chat_model",
    "invoke_message",
    "invoke_structured",
    "invoke_text",
]

STRUCTURED_OUTPUT_METHOD = "json_mode"
ModelT = TypeVar("ModelT", bound=BaseModel)


class LLMError(RuntimeError):
    """对话模型未配置、调用失败或返回结果不合法。"""


class StructuredOutputError(LLMError):
    """结构化输出解析或 Pydantic 校验失败。"""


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


async def invoke_text(model: BaseChatModel, messages: Sequence[BaseMessage]) -> str:
    """调用 ChatOpenAI 等聊天模型并返回文本回复，鉴权失败时提示检查配置。"""
    try:
        response = await model.ainvoke(messages)
    except OpenAIError as exc:
        raise _translate_openai_error(exc) from exc
    return _message_text(response)


async def invoke_message(
    model: Runnable[Any, Any],
    messages: Sequence[BaseMessage],
) -> AIMessage:
    """调用绑定了工具的模型并返回完整 AIMessage（可能包含 tool_calls 或最终文本）。"""
    try:
        response = await model.ainvoke(messages)
    except OpenAIError as exc:
        raise _translate_openai_error(exc) from exc
    if not isinstance(response, AIMessage):
        raise LLMError(f"对话模型返回了非 AI 消息: {type(response).__name__}")
    return response


async def invoke_structured(
    model: BaseChatModel,
    schema: type[ModelT],
    messages: Sequence[BaseMessage],
    *,
    method: str = STRUCTURED_OUTPUT_METHOD,
) -> ModelT:
    """通过 model.with_structured_output 调用模型并按 Pydantic 模型返回结构化结果。"""
    try:
        runnable = model.with_structured_output(schema, method=method)
        result = await runnable.ainvoke(messages)
    except OpenAIError as exc:
        raise _translate_openai_error(exc) from exc
    except (OutputParserException, ValidationError) as exc:
        raise StructuredOutputError(
            f"结构化输出解析失败（{schema.__name__}）: {exc}"
        ) from exc
    if isinstance(result, schema):
        return result
    try:
        return schema.model_validate(result)
    except ValidationError as exc:
        raise StructuredOutputError(
            f"结构化输出校验失败（{schema.__name__}）: {exc}"
        ) from exc


def _translate_openai_error(exc: OpenAIError) -> LLMError:
    """把 OpenAI SDK 异常转换成带配置提示的 LLMError。"""
    status_code = getattr(exc, "status_code", None)
    if status_code in (401, 403):
        return LLMError(
            f"对话模型鉴权失败（{status_code}），请检查 .env 中的 LLM_API_KEY: {exc}"
        )
    return LLMError(f"对话模型调用失败: {exc}")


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
