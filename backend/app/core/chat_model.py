"""对话模型装配：从配置创建 LangChain ``ChatOpenAI``，统一文本与结构化输出调用。"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.runnables import Runnable
from langchain_openai import ChatOpenAI
from openai import OpenAIError
from pydantic import BaseModel, ValidationError

from app.config import Configuration, get_configuration

__all__ = [
    "CircuitBreaker",
    "LLMError",
    "STRUCTURED_OUTPUT_METHOD",
    "StructuredOutputError",
    "TokenUsage",
    "create_chat_model",
    "extract_token_usage",
    "get_circuit_breaker",
    "invoke_message",
    "invoke_structured",
    "invoke_text",
    "stream_message",
]

STRUCTURED_OUTPUT_METHOD = "json_mode"
ModelT = TypeVar("ModelT", bound=BaseModel)


class LLMError(RuntimeError):
    """对话模型未配置、调用失败或返回结果不合法。"""


class StructuredOutputError(LLMError):
    """结构化输出解析或 Pydantic 校验失败。"""


class CircuitBreaker:
    """简单熔断器：连续上游失败达到阈值后在冷却期内快速失败。"""

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """保存失败阈值、冷却时长与时钟注入（便于测试）。"""
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._clock = clock
        self._failures = 0
        self._opened_at = 0.0

    def allow(self) -> bool:
        """判断是否允许调用上游模型：未达阈值或冷却期结束后的探测请求放行。"""
        if self._failures < self.failure_threshold:
            return True
        return self._clock() - self._opened_at >= self.cooldown_seconds

    def record_success(self) -> None:
        """记录一次成功调用并清零连续失败计数。"""
        self._failures = 0
        self._opened_at = 0.0

    def record_failure(self) -> None:
        """记录一次上游失败，达到阈值时开始计算冷却时间。"""
        self._failures += 1
        if self._failures >= self.failure_threshold:
            self._opened_at = self._clock()


_BREAKER: CircuitBreaker | None = None
_BREAKER_KEY: tuple[int, float] | None = None


def get_circuit_breaker(settings: Configuration | None = None) -> CircuitBreaker:
    """按配置返回进程级熔断器，阈值变化时重建。"""
    global _BREAKER, _BREAKER_KEY
    settings = settings or get_configuration()
    key = (settings.llm_circuit_breaker_failures, settings.llm_circuit_breaker_cooldown_seconds)
    if _BREAKER is None or _BREAKER_KEY != key:
        _BREAKER = CircuitBreaker(failure_threshold=key[0], cooldown_seconds=key[1])
        _BREAKER_KEY = key
    return _BREAKER


def _breaker_allows() -> CircuitBreaker:
    """检查熔断器状态，熔断期间直接抛出 LLMError 快速失败。"""
    breaker = get_circuit_breaker()
    if not breaker.allow():
        raise LLMError("对话模型服务暂时不可用，请稍后重试")
    return breaker


@dataclass(slots=True)
class TokenUsage:
    """模型 token 用量：输入、输出与合计。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def add(self, other: "TokenUsage") -> None:
        """累加另一份 token 用量。"""
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens

    def as_dict(self) -> dict[str, int]:
        """转换成接口与统计表使用的字典。"""
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


def extract_token_usage(message: BaseMessage) -> TokenUsage:
    """从模型返回消息中读取 token 用量，兼容 usage_metadata 与 OpenAI 风格 token_usage。"""
    usage = getattr(message, "usage_metadata", None) or {}
    prompt = _int_or_zero(usage.get("input_tokens")) if isinstance(usage, dict) else 0
    completion = _int_or_zero(usage.get("output_tokens")) if isinstance(usage, dict) else 0
    total = _int_or_zero(usage.get("total_tokens")) if isinstance(usage, dict) else 0
    if not (prompt or completion or total):
        metadata = getattr(message, "response_metadata", None) or {}
        raw = metadata.get("token_usage") or metadata.get("usage") if isinstance(metadata, dict) else None
        if isinstance(raw, dict):
            prompt = _int_or_zero(raw.get("prompt_tokens") or raw.get("input_tokens"))
            completion = _int_or_zero(raw.get("completion_tokens") or raw.get("output_tokens"))
            total = _int_or_zero(raw.get("total_tokens"))
    if total == 0:
        total = prompt + completion
    return TokenUsage(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)


def _int_or_zero(value: Any) -> int:
    """把模型返回的 token 数值安全转换为非负整数。"""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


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
        max_retries=settings.llm_max_retries,
        stream_usage=True,
    )


async def invoke_text(model: BaseChatModel, messages: Sequence[BaseMessage]) -> str:
    """调用 ChatOpenAI 等聊天模型并返回文本回复，熔断或鉴权失败时给出明确提示。"""
    breaker = _breaker_allows()
    try:
        response = await model.ainvoke(messages)
    except OpenAIError as exc:
        breaker.record_failure()
        raise _translate_openai_error(exc) from exc
    breaker.record_success()
    return _message_text(response)


async def invoke_message(
    model: Runnable[Any, Any],
    messages: Sequence[BaseMessage],
) -> AIMessage:
    """调用绑定了工具的模型并返回完整 AIMessage（可能包含 tool_calls 或最终文本）。"""
    breaker = _breaker_allows()
    try:
        response = await model.ainvoke(messages)
    except OpenAIError as exc:
        breaker.record_failure()
        raise _translate_openai_error(exc) from exc
    breaker.record_success()
    if not isinstance(response, AIMessage):
        raise LLMError(f"对话模型返回了非 AI 消息: {type(response).__name__}")
    return response


async def stream_message(
    model: Runnable[Any, Any],
    messages: Sequence[BaseMessage],
    on_delta: Callable[[str], Awaitable[None]] | None = None,
) -> AIMessage:
    """流式调用模型并累积完整响应，同时把文本增量逐段回调给调用方。"""
    breaker = _breaker_allows()
    full: AIMessageChunk | None = None
    try:
        async for chunk in model.astream(messages):
            if not isinstance(chunk, AIMessageChunk):
                continue
            full = chunk if full is None else full + chunk
            if on_delta is not None and not chunk.tool_call_chunks:
                text = _message_text(chunk)
                if text:
                    await on_delta(text)
    except OpenAIError as exc:
        breaker.record_failure()
        raise _translate_openai_error(exc) from exc
    breaker.record_success()
    if full is None:
        raise LLMError("对话模型未返回内容")
    return full


async def invoke_structured(
    model: BaseChatModel,
    schema: type[ModelT],
    messages: Sequence[BaseMessage],
    *,
    method: str = STRUCTURED_OUTPUT_METHOD,
) -> ModelT:
    """通过 model.with_structured_output 调用模型并按 Pydantic 模型返回结构化结果。"""
    breaker = _breaker_allows()
    try:
        runnable = model.with_structured_output(schema, method=method)
        result = await runnable.ainvoke(messages)
    except OpenAIError as exc:
        breaker.record_failure()
        raise _translate_openai_error(exc) from exc
    except (OutputParserException, ValidationError) as exc:
        raise StructuredOutputError(
            f"结构化输出解析失败（{schema.__name__}）: {exc}"
        ) from exc
    breaker.record_success()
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
