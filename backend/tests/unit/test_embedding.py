"""向量客户端限速测试：滑动窗口内的请求数与 token 预算限制及批次切分。"""

from __future__ import annotations

import json

import httpx

from app.config import Configuration
from app.rag.embedding import (
    EmbeddingClient,
    RateLimiter,
    estimate_batch_tokens,
    estimate_tokens,
)


def test_rate_limiter_blocks_when_window_full() -> None:
    """校验窗口内达到请求上限后阻塞等待，窗口滑过后再放行且不额外等待。"""
    now = [0.0]
    sleeps: list[float] = []

    def clock() -> float:
        """返回模拟当前时间。"""
        return now[0]

    def sleep(seconds: float) -> None:
        """推进模拟时间并记录等待时长。"""
        sleeps.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(3, window=60.0, clock=clock, sleep=sleep)
    for _ in range(3):
        limiter.acquire()
    assert sleeps == []

    limiter.acquire()
    assert sleeps == [60.0]
    assert now[0] == 60.0

    for _ in range(2):
        limiter.acquire()
    assert sleeps == [60.0]


def test_rate_limiter_blocks_when_token_budget_full() -> None:
    """校验 token 预算耗尽后等待最早的请求滑出窗口，再放行后续请求。"""
    now = [0.0]
    sleeps: list[float] = []

    def clock() -> float:
        """返回模拟当前时间。"""
        return now[0]

    def sleep(seconds: float) -> None:
        """推进模拟时间并记录等待时长。"""
        sleeps.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(10, token_limit=100, window=60.0, clock=clock, sleep=sleep)
    limiter.acquire(60)
    limiter.acquire(40)
    assert sleeps == []

    limiter.acquire(50)
    assert sleeps == [60.0]
    assert now[0] == 60.0


def test_estimate_tokens_counts_wide_and_narrow_chars() -> None:
    """校验估算规则：非 ASCII 字符按 1 token，ASCII 非空白每 4 个 1 token，另加消息开销。"""
    assert estimate_tokens("") == 4
    assert estimate_tokens("你好") == 6
    assert estimate_tokens("abcd") == 5
    assert estimate_tokens("ab cde") == 6
    assert estimate_batch_tokens(["你好", "abcd"]) == 11


def test_embedding_client_reads_rpm_and_tpm_from_settings() -> None:
    """校验客户端默认取配置中的 EMBEDDING_RPM / EMBEDDING_TPM，并支持显式覆盖。"""
    settings = Configuration(embedding_rpm=120, embedding_tpm=5000)
    client = EmbeddingClient(settings)
    assert client.rpm == 120
    assert client.tpm == 5000
    override = EmbeddingClient(settings, rpm=50, tpm=3000)
    assert override.rpm == 50
    assert override.tpm == 3000


def test_embedding_client_splits_batches_by_tpm_and_records_tokens() -> None:
    """校验按请求上限与 token 预算切分批次，并把每批估算 token 传给限速器。"""
    requests: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """记录请求输入并按顺序返回对应数量的假向量。"""
        inputs = json.loads(request.content)["input"]
        requests.append(inputs)
        data = [{"index": index, "embedding": [0.1, 0.2]} for index in range(len(inputs))]
        return httpx.Response(200, json={"data": data})

    class _Recorder:
        """替身限速器：记录每次放行携带的 token 数。"""

        def __init__(self) -> None:
            """初始化调用记录。"""
            self.calls: list[int] = []

        def acquire(self, tokens: int = 0) -> None:
            """记录本次放行的 token 数。"""
            self.calls.append(tokens)

    settings = Configuration(
        embedding_model="fake",
        embedding_dimension=2,
        embedding_api_key="key",
        embedding_batch_size=8,
        embedding_tpm=10,
    )
    client = EmbeddingClient(settings, transport=httpx.MockTransport(handler))
    recorder = _Recorder()
    client._limiter = recorder
    vectors = client.embed_texts(["你好", "世界", "abcd"])
    assert len(vectors) == 3
    assert requests == [["你好"], ["世界"], ["abcd"]]
    assert recorder.calls == [6, 6, 5]
