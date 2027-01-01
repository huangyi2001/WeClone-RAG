"""SSE 事件格式化与订阅转发：把事件总线里的流式事件转成 text/event-stream 文本。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from app.streaming.broker import StreamBroker, StreamEvent

__all__ = [
    "HEARTBEAT_COMMENT",
    "HEARTBEAT_INTERVAL",
    "SSE_HEADERS",
    "TERMINAL_EVENTS",
    "format_sse",
    "iter_sse",
]

HEARTBEAT_INTERVAL = 15.0
HEARTBEAT_COMMENT = ": ping\n\n"
TERMINAL_EVENTS = frozenset({"done", "error", "cancelled"})
SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def format_sse(event: StreamEvent) -> str:
    """把一条事件格式化为 SSE 报文：id、event 与 JSON data。"""
    payload = json.dumps(event.data, ensure_ascii=False, default=str)
    return f"id: {event.id}\nevent: {event.type}\ndata: {payload}\n\n"


async def iter_sse(
    broker: StreamBroker,
    stream_id: str,
    *,
    last_id: int = 0,
    heartbeat: float = HEARTBEAT_INTERVAL,
) -> AsyncIterator[str]:
    """从 last_id 之后持续读取并格式化 SSE 事件，空闲时发心跳注释，收到终止事件或流结束后退出。"""
    cursor = max(0, int(last_id))
    while True:
        try:
            event = await broker.next_event(stream_id, after_id=cursor, timeout=heartbeat)
        except StopAsyncIteration:
            break
        if event is None:
            yield HEARTBEAT_COMMENT
            continue
        cursor = event.id
        yield format_sse(event)
        if event.type in TERMINAL_EVENTS:
            break
