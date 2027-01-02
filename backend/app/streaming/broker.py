"""流式事件总线：定义推送协议与内存实现，后续可无缝替换为 Redis Streams。

协议按「stream_id + 递增事件 id」组织事件：

- ``create``：新建一个流并记录归属用户；
- ``publish``：追加事件、唤醒等待者并返回事件 id；
- ``next_event``：按游标读取下一条事件，无新事件时最多等待 ``timeout`` 秒，
  超时返回 ``None``；流已关闭且无剩余事件时抛出 ``StopAsyncIteration``；
- ``close``：标记流结束，等待者读完剩余事件后退出；
- ``is_owner``：校验流归属，避免越权订阅或取消。

内存实现只保留最近的若干流（已完成或最旧的会被淘汰），生产环境切换 Redis Streams 时
只需新增一个实现同样协议的 Broker 并在依赖注入处替换。
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

__all__ = ["InMemoryStreamBroker", "StreamBroker", "StreamEvent"]

MAX_RETAINED_STREAMS = 200
DEFAULT_RETENTION_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """一条流式事件：递增 id、事件类型与 JSON 可序列化的数据。"""

    id: int
    type: str
    data: dict[str, Any]


class StreamBroker(Protocol):
    """流式事件总线协议，内存与 Redis 实现保持一致的行为契约。"""

    async def create(self, stream_id: str, owner_id: str) -> None:
        """新建一个流并记录归属用户。"""
        ...

    async def publish(self, stream_id: str, event_type: str, data: dict[str, Any]) -> int:
        """向流追加一条事件并返回事件 id。"""
        ...

    async def next_event(
        self,
        stream_id: str,
        *,
        after_id: int = 0,
        timeout: float = 15.0,
    ) -> StreamEvent | None:
        """读取 id 大于 after_id 的下一条事件，超时返回 None，流已结束抛出 StopAsyncIteration。"""
        ...

    async def close(self, stream_id: str) -> None:
        """标记流已结束，唤醒等待中的订阅者。"""
        ...

    async def is_owner(self, stream_id: str, owner_id: str) -> bool:
        """判断流是否存在且归属指定用户。"""
        ...


@dataclass(slots=True)
class _Channel:
    """内存中的单个流：归属用户、事件列表、关闭标记、关闭时间与等待通知条件。"""

    owner_id: str
    events: list[StreamEvent] = field(default_factory=list)
    closed: bool = False
    closed_at: float | None = None
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)


class InMemoryStreamBroker:
    """进程内事件总线：按 stream_id 保存事件历史，支持游标续传、关闭通知与过期清理。"""

    def __init__(
        self,
        *,
        max_streams: int = MAX_RETAINED_STREAMS,
        retention_seconds: float = DEFAULT_RETENTION_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """设置最多保留的流数量与已关闭流的保留时长，超出或过期时清理旧流。"""
        self._channels: OrderedDict[str, _Channel] = OrderedDict()
        self._max_streams = max(1, max_streams)
        self._retention_seconds = max(0.0, retention_seconds)
        self._clock = clock

    async def create(self, stream_id: str, owner_id: str) -> None:
        """新建流；先清理过期的已关闭流，流数量超限时再淘汰旧流。"""
        self._purge_expired()
        self._evict_if_needed(stream_id)
        self._channels[stream_id] = _Channel(owner_id=owner_id)
        self._channels.move_to_end(stream_id)

    async def publish(self, stream_id: str, event_type: str, data: dict[str, Any]) -> int:
        """追加事件并唤醒等待者，返回从 1 递增的事件 id。"""
        channel = self._require(stream_id)
        async with channel.condition:
            event_id = len(channel.events) + 1
            channel.events.append(StreamEvent(id=event_id, type=event_type, data=dict(data)))
            channel.condition.notify_all()
        return event_id

    async def next_event(
        self,
        stream_id: str,
        *,
        after_id: int = 0,
        timeout: float = 15.0,
    ) -> StreamEvent | None:
        """按游标返回下一事件；等待超时返回 None，流结束且无新事件时抛出 StopAsyncIteration。"""
        channel = self._require(stream_id)
        cursor = max(0, int(after_id))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        async with channel.condition:
            while True:
                if cursor < len(channel.events):
                    return channel.events[cursor]
                if channel.closed:
                    raise StopAsyncIteration
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return None
                try:
                    await asyncio.wait_for(channel.condition.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    return None

    async def close(self, stream_id: str) -> None:
        """标记流结束并唤醒等待者；流不存在时静默忽略。"""
        channel = self._channels.get(stream_id)
        if channel is None:
            return
        async with channel.condition:
            channel.closed = True
            if channel.closed_at is None:
                channel.closed_at = self._clock()
            channel.condition.notify_all()

    async def is_owner(self, stream_id: str, owner_id: str) -> bool:
        """流存在且归属用户一致时返回 True。"""
        channel = self._channels.get(stream_id)
        return channel is not None and channel.owner_id == owner_id

    def _require(self, stream_id: str) -> _Channel:
        """取出流对象，不存在时抛出 KeyError。"""
        channel = self._channels.get(stream_id)
        if channel is None:
            raise KeyError(f"流不存在: {stream_id}")
        return channel

    def _purge_expired(self) -> None:
        """清理已关闭且超过保留时间的流，释放内存。"""
        if self._retention_seconds <= 0:
            return
        now = self._clock()
        expired = [
            key
            for key, channel in self._channels.items()
            if channel.closed
            and channel.closed_at is not None
            and now - channel.closed_at >= self._retention_seconds
        ]
        for key in expired:
            del self._channels[key]

    def _evict_if_needed(self, incoming: str) -> None:
        """流数量达到上限时淘汰旧流：优先删除已关闭的，再删除最旧的。"""
        if incoming in self._channels or len(self._channels) < self._max_streams:
            return
        for key in list(self._channels):
            if self._channels[key].closed:
                del self._channels[key]
                if len(self._channels) < self._max_streams:
                    return
        while len(self._channels) >= self._max_streams:
            self._channels.popitem(last=False)
