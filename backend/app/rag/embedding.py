"""腾讯云 TokenHub 向量接口客户端。

接口遵循 OpenAI 兼容协议：``POST {base_url}/embeddings``，请求体
``{"model": ..., "input": [...], "encoding_format": "float"}``（腾讯云网关要求显式指定
float），响应 ``data[].embedding``。文本按配置的批大小分批请求，并保持与输入一致的顺序；
每次请求（含重试）都先经过滑动窗口限速器，任意 60 秒内请求数不超过 ``EMBEDDING_RPM``、
估算输入 token 总量不超过 ``EMBEDDING_TPM``。
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Sequence

import httpx

from app.config import Configuration, get_configuration

__all__ = ["EmbeddingClient", "EmbeddingError", "RateLimiter", "estimate_batch_tokens", "estimate_tokens"]

_MESSAGE_OVERHEAD_TOKENS = 4
_ASCII_CHARS_PER_TOKEN = 4


class EmbeddingError(RuntimeError):
    """调用向量接口失败或返回结果不合法。"""


def estimate_tokens(text: str) -> int:
    """估算单条文本的输入 token 数：非 ASCII 字符按 1 token，ASCII 非空白字符每 4 个 1 token，另计消息开销。"""
    wide = 0
    narrow = 0
    for char in text:
        if ord(char) < 128:
            if not char.isspace():
                narrow += 1
        else:
            wide += 1
    return wide + (narrow + _ASCII_CHARS_PER_TOKEN - 1) // _ASCII_CHARS_PER_TOKEN + _MESSAGE_OVERHEAD_TOKENS


def estimate_batch_tokens(texts: Sequence[str]) -> int:
    """估算一批文本的输入 token 总数。"""
    return sum(estimate_tokens(text) for text in texts)


class RateLimiter:
    """线程安全的滑动窗口限速器：任意 window 秒内请求次数与 token 总量都不超过上限。"""

    def __init__(
        self,
        limit: int,
        *,
        token_limit: int | None = None,
        window: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """记录请求次数上限、token 上限、时间窗口与时钟注入（便于测试）。"""
        self.limit = max(1, limit)
        self.token_limit = token_limit if token_limit and token_limit > 0 else None
        self.window = window
        self._clock = clock
        self._sleep = sleep
        self._events: deque[tuple[float, int]] = deque()
        self._tokens = 0
        self._lock = threading.Lock()

    def acquire(self, tokens: int = 0) -> None:
        """阻塞直到窗口内请求次数与 token 预算都够用，并记录本次放行。"""
        weight = max(0, tokens)
        if self.token_limit is not None and weight > self.token_limit:
            raise ValueError(
                f"单次请求估算 {weight} tokens 超过窗口上限 {self.token_limit}，请减小批大小或调高上限"
            )
        while True:
            with self._lock:
                now = self._clock()
                while self._events and now - self._events[0][0] >= self.window:
                    _, expired = self._events.popleft()
                    self._tokens -= expired
                count_ok = len(self._events) < self.limit
                token_ok = self.token_limit is None or self._tokens + weight <= self.token_limit
                if count_ok and token_ok:
                    self._events.append((now, weight))
                    self._tokens += weight
                    return
                if not count_ok:
                    wait = self.window - (now - self._events[0][0])
                else:
                    assert self.token_limit is not None
                    need = self._tokens + weight - self.token_limit
                    wait = 0.001
                    freed = 0
                    for timestamp, event_tokens in self._events:
                        freed += event_tokens
                        if freed >= need:
                            wait = self.window - (now - timestamp)
                            break
            self._sleep(max(wait, 0.001))


class EmbeddingClient:
    """把文本批量转成向量，负责鉴权、限速、重试与维度校验。"""

    def __init__(
        self,
        settings: Configuration | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        rpm: int | None = None,
        tpm: int | None = None,
    ) -> None:
        """读取向量接口配置，准备地址、密钥、批大小、限速与重试参数。"""
        self.settings = settings or get_configuration()
        self.model = self.settings.embedding_model
        self.dimension = self.settings.embedding_dimension
        self.batch_size = max(1, self.settings.embedding_batch_size)
        self.rpm = max(1, rpm if rpm is not None else self.settings.embedding_rpm)
        self.tpm = max(1, tpm if tpm is not None else self.settings.embedding_tpm)
        self._limiter = RateLimiter(self.rpm, token_limit=self.tpm)
        self._api_key = self.settings.embedding_api_key.get_secret_value()
        self._url = self.settings.embedding_base_url.rstrip("/") + "/embeddings"
        self._timeout = self.settings.request_timeout
        self._max_retries = max(0, self.settings.max_retries)
        self._transport = transport

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """按批把文本转成向量，按输入顺序返回。"""
        if not texts:
            return []
        vectors: list[list[float]] = []
        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            for batch in self._build_batches(texts):
                vectors.extend(self._embed_batch(client, batch))
        return vectors

    def _build_batches(self, texts: Sequence[str]) -> list[list[str]]:
        """按批大小与单次 token 预算切分文本，保证单次请求估算 token 不超过 TPM 上限。"""
        batches: list[list[str]] = []
        current: list[str] = []
        current_tokens = 0
        for text in texts:
            tokens = estimate_tokens(text)
            if current and (
                len(current) >= self.batch_size or current_tokens + tokens > self.tpm
            ):
                batches.append(current)
                current = []
                current_tokens = 0
            current.append(text)
            current_tokens += tokens
        if current:
            batches.append(current)
        return batches

    def _embed_batch(self, client: httpx.Client, batch: list[str]) -> list[list[float]]:
        """请求单个批次并校验返回数量与维度，仅对网络错误与 408/429/5xx 重试。"""
        if not self._api_key:
            raise EmbeddingError("EMBEDDING_API_KEY 未配置，请在 .env 中设置")
        payload = {"model": self.model, "input": batch, "encoding_format": "float"}
        headers = {"Authorization": f"Bearer {self._api_key}"}
        tokens = estimate_batch_tokens(batch)
        last_error = ""
        for attempt in range(self._max_retries + 1):
            self._limiter.acquire(tokens)
            try:
                response = client.post(self._url, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                last_error = str(exc)
            else:
                if response.is_success:
                    try:
                        return self._parse_response(response.json(), len(batch))
                    except (KeyError, TypeError, ValueError) as exc:
                        last_error = f"向量接口响应解析失败: {exc}"
                else:
                    last_error = self._describe_error(response)
                    if not self._is_retryable_status(response.status_code):
                        raise EmbeddingError(last_error)
            if attempt < self._max_retries:
                time.sleep(min(2.0, 0.5 * (attempt + 1)))
        raise EmbeddingError(f"向量接口调用失败（已重试 {self._max_retries} 次）: {last_error}")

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
                f"向量接口鉴权失败（{response.status_code}），"
                f"请检查 .env 中的 EMBEDDING_API_KEY 是否有效: {detail}"
            )
        return f"向量接口返回 {response.status_code}: {detail}"

    def _parse_response(self, body: dict, expected: int) -> list[list[float]]:
        """解析响应体，按 index 排序并校验向量数量与维度。"""
        items = body["data"]
        if not isinstance(items, list) or len(items) != expected:
            raise EmbeddingError(f"向量接口返回数量不符: 期望 {expected}，实际 {len(items) if isinstance(items, list) else 0}")
        ordered = sorted(items, key=lambda item: item.get("index", 0))
        vectors: list[list[float]] = []
        for item in ordered:
            vector = item["embedding"]
            if len(vector) != self.dimension:
                raise EmbeddingError(
                    f"向量维度不符: 期望 {self.dimension}，实际 {len(vector)}，请检查 EMBEDDING_MODEL 与 EMBEDDING_DIMENSION"
                )
            vectors.append([float(value) for value in vector])
        return vectors
