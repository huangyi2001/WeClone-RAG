"""运行期并发控制：提供按事件循环隔离的异步并发闸门。"""

from __future__ import annotations

import asyncio
from types import TracebackType

__all__ = ["AsyncConcurrencyGate"]


class AsyncConcurrencyGate:
    """限制异步操作的最大并发数，按事件循环重建信号量以兼容多次 asyncio.run。"""

    def __init__(self, limit: int) -> None:
        """保存并发上限。"""
        self.limit = max(1, int(limit))
        self._loop: asyncio.AbstractEventLoop | None = None
        self._semaphore: asyncio.Semaphore | None = None

    def _get_semaphore(self) -> asyncio.Semaphore:
        """返回当前事件循环绑定的信号量。"""
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._loop is not loop or loop.is_closed():
            self._loop = loop
            self._semaphore = asyncio.Semaphore(self.limit)
        return self._semaphore

    async def __aenter__(self) -> "AsyncConcurrencyGate":
        """获取一个并发名额。"""
        await self._get_semaphore().acquire()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """释放并发名额。"""
        if self._semaphore is not None:
            self._semaphore.release()
