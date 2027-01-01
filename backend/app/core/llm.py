"""腾讯云 TokenHub 对话接口客户端（OpenAI 兼容 /chat/completions）。

请求体为 ``{"model", "messages", "temperature"}``，鉴权用 Bearer LLM_API_KEY；
仅对网络错误与 408 / 429 / 5xx 重试，4xx 直接抛错并给出可读原因。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import httpx

from app.config import Configuration, get_configuration

__all__ = ["LLMClient", "LLMError"]


class LLMError(RuntimeError):
    """调用对话接口失败或返回结果不合法。"""


class LLMClient:
    """把消息列表发给大模型并返回文本回复，负责鉴权、重试与错误解析。"""

    def __init__(
        self,
        settings: Configuration | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """读取对话接口配置，准备地址、密钥、模型与重试参数。"""
        self.settings = settings or get_configuration()
        self.model = self.settings.llm_model
        self.temperature = self.settings.llm_temperature
        self._api_key = self.settings.llm_api_key.get_secret_value()
        self._url = self.settings.llm_base_url.rstrip("/") + "/chat/completions"
        self._timeout = self.settings.request_timeout
        self._max_retries = max(0, self.settings.max_retries)
        self._transport = transport

    async def achat(
        self,
        messages: Sequence[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
    ) -> str:
        """发送一轮对话消息，返回模型回复的文本内容。"""
        if not self._api_key:
            raise LLMError("LLM_API_KEY 未配置，请在 .env 中设置")
        payload = {
            "model": model or self.model,
            "messages": list(messages),
            "temperature": self.temperature if temperature is None else temperature,
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        last_error = ""
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            for attempt in range(self._max_retries + 1):
                try:
                    response = await client.post(self._url, json=payload, headers=headers)
                except httpx.HTTPError as exc:
                    last_error = str(exc)
                else:
                    if response.is_success:
                        try:
                            return self._parse_response(response.json())
                        except (KeyError, TypeError, ValueError) as exc:
                            last_error = f"对话接口响应解析失败: {exc}"
                    else:
                        last_error = self._describe_error(response)
                        if not self._is_retryable_status(response.status_code):
                            raise LLMError(last_error)
                if attempt < self._max_retries:
                    await asyncio.sleep(min(2.0, 0.5 * (attempt + 1)))
        raise LLMError(f"对话接口调用失败（已重试 {self._max_retries} 次）: {last_error}")

    @staticmethod
    def _is_retryable_status(status_code: int) -> bool:
        """判断 HTTP 状态码是否值得重试：仅超时、限流与服务端错误。"""
        return status_code in (408, 429) or status_code >= 500

    @staticmethod
    def _describe_error(response: httpx.Response) -> str:
        """从错误响应中提取可读原因，鉴权失败时给出明确提示。"""
        detail = ""
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict):
                detail = str(error.get("message_zh") or error.get("message") or "")
            elif isinstance(error, str):
                detail = error
            detail = detail or str(body.get("message") or "")
        detail = detail or response.text.strip()[:200] or response.reason_phrase
        if response.status_code in (401, 403):
            return (
                f"对话接口鉴权失败（{response.status_code}），"
                f"请检查 .env 中的 LLM_API_KEY 是否有效: {detail}"
            )
        return f"对话接口返回 {response.status_code}: {detail}"

    @staticmethod
    def _parse_response(body: dict) -> str:
        """解析响应体，返回 choices[0].message.content 文本。"""
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ValueError("响应缺少 choices")
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) for part in content if isinstance(part, dict)
            )
        if not isinstance(content, str):
            raise ValueError("响应缺少 message.content")
        return content
