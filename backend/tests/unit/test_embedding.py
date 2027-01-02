"""向量客户端限速测试：滑动窗口内请求数不超过阈值，窗口滑过后继续放行。"""

from __future__ import annotations

from app.config import Configuration
from app.rag.embedding import EmbeddingClient, RateLimiter


def test_rate_limiter_blocks_when_window_full() -> None:
    """校验窗口内达到上限后阻塞等待，窗口滑过后再放行且不额外等待。"""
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


def test_embedding_client_reads_rpm_from_settings() -> None:
    """校验客户端默认取配置中的 EMBEDDING_RPM，并支持显式覆盖。"""
    settings = Configuration(embedding_rpm=120)
    assert EmbeddingClient(settings).rpm == 120
    assert EmbeddingClient(settings, rpm=50).rpm == 50
