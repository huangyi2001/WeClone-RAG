"""内存事件总线测试：已关闭流超过保留时间后在下一次创建时被清理。"""

from __future__ import annotations

import asyncio

from app.streaming.broker import InMemoryStreamBroker


def test_broker_purges_expired_closed_streams() -> None:
    """校验已关闭且超过保留时间的流会被清理，未过期的流保留。"""

    async def _flow() -> None:
        """用可控时钟验证过期清理。"""
        now = 0.0

        def clock() -> float:
            """返回当前模拟时间。"""
            return now

        broker = InMemoryStreamBroker(max_streams=10, retention_seconds=10, clock=clock)
        await broker.create("old", "u1")
        await broker.close("old")
        await broker.create("live", "u2")
        now = 11.0
        await broker.create("new", "u3")
        assert not await broker.is_owner("old", "u1")
        assert await broker.is_owner("live", "u2")
        assert await broker.is_owner("new", "u3")

    asyncio.run(_flow())
