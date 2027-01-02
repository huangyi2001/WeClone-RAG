"""流式对话准入控制：限制全局并发生成数、排队长度与单用户占用，并回报排队位置。"""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.core.exceptions import AppError

if TYPE_CHECKING:
    from app.config import Configuration

__all__ = ["ChatAdmissionController", "QueueStatusCallback", "Reservation"]

QueueStatusCallback = Callable[[int, float], Awaitable[None]]


def _server_busy() -> AppError:
    """构造并发或排队已满时的 429 异常。"""
    return AppError("当前对话人数较多，请稍后重试", code="server_busy", status_code=429)


@dataclass(slots=True)
class Reservation:
    """一次已受理请求的占位：立即运行或排队等待，结束生成后必须释放。"""

    user_id: uuid.UUID
    waiter: "_Waiter | None" = None
    holds_slot: bool = False
    released: bool = False

    @property
    def queued(self) -> bool:
        """是否经历了排队等待。"""
        return self.waiter is not None


@dataclass(slots=True, eq=False)
class _Waiter:
    """排队中的请求：占位、唤醒 future、入队时间与状态回调。"""

    reservation: Reservation
    future: asyncio.Future[None]
    enqueued_at: float
    notify: QueueStatusCallback | None = None


class ChatAdmissionController:
    """对话准入控制器：管理全局并发、排队队列与单用户并发上限。"""

    def __init__(
        self,
        *,
        max_concurrent: int = 16,
        queue_size: int = 80,
        queue_timeout_seconds: float = 120.0,
        user_max_concurrent: int = 1,
        user_max_queued: int = 1,
        estimate_seconds: float = 15.0,
    ) -> None:
        """保存各项阈值并初始化计数与队列。"""
        self.max_concurrent = max(1, int(max_concurrent))
        self.queue_size = max(0, int(queue_size))
        self.queue_timeout_seconds = max(0.0, float(queue_timeout_seconds))
        self.user_max_concurrent = max(1, int(user_max_concurrent))
        self.user_max_queued = max(0, int(user_max_queued))
        self.estimate_seconds = max(1.0, float(estimate_seconds))
        self._active = 0
        self._active_by_user: dict[uuid.UUID, int] = {}
        self._waiters: deque[_Waiter] = deque()
        self._waiting_by_user: dict[uuid.UUID, int] = {}

    @classmethod
    def from_settings(cls, settings: "Configuration") -> "ChatAdmissionController":
        """按配置构造准入控制器。"""
        return cls(
            max_concurrent=settings.chat_max_concurrent,
            queue_size=settings.chat_queue_size,
            queue_timeout_seconds=settings.chat_queue_timeout_seconds,
            user_max_concurrent=settings.chat_user_max_concurrent,
            user_max_queued=settings.chat_user_max_queued,
            estimate_seconds=settings.chat_queue_estimate_seconds,
        )

    @property
    def active(self) -> int:
        """当前正在生成的请求数。"""
        return self._active

    @property
    def queued(self) -> int:
        """当前排队中的请求数。"""
        return len(self._waiters)

    def reserve(self, user_id: uuid.UUID) -> Reservation:
        """占位：有空闲名额立即运行，否则排队；全局或单用户超限时抛 429。"""
        active_user = self._active_by_user.get(user_id, 0)
        if self._active < self.max_concurrent and active_user < self.user_max_concurrent:
            self._active += 1
            self._active_by_user[user_id] = active_user + 1
            return Reservation(user_id=user_id, holds_slot=True)
        if len(self._waiters) >= self.queue_size:
            raise _server_busy()
        queued_user = self._waiting_by_user.get(user_id, 0)
        if queued_user >= self.user_max_queued:
            raise _server_busy()
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] = loop.create_future()
        reservation = Reservation(user_id=user_id)
        waiter = _Waiter(reservation=reservation, future=future, enqueued_at=time.monotonic())
        reservation.waiter = waiter
        self._waiters.append(waiter)
        self._waiting_by_user[user_id] = queued_user + 1
        self._notify_waiters()
        return reservation

    async def wait(
        self,
        reservation: Reservation,
        on_status: QueueStatusCallback | None = None,
    ) -> None:
        """等待排队名额；已立即准入直接返回，排队超时或被取消时清理队列并抛错。"""
        waiter = reservation.waiter
        if waiter is None:
            return
        waiter.notify = on_status
        position, wait_seconds = self._position_of(waiter)
        if on_status is not None and position > 0:
            await on_status(position, wait_seconds)
        try:
            await asyncio.wait_for(asyncio.shield(waiter.future), timeout=self.queue_timeout_seconds)
        except asyncio.TimeoutError as exc:
            self._abandon(reservation)
            raise AppError("排队等待超时，请稍后重试", code="queue_timeout", status_code=429) from exc
        except asyncio.CancelledError:
            self._abandon(reservation)
            raise

    def release(self, reservation: Reservation) -> None:
        """释放已占用名额并放行队首可执行的等待者，重复调用无副作用。"""
        if not reservation.holds_slot or reservation.released:
            return
        reservation.released = True
        self._drop_slot(reservation.user_id)

    def _abandon(self, reservation: Reservation) -> None:
        """放弃排队：尚在队列则移除并刷新位置，若已获名额则立即释放。"""
        waiter = reservation.waiter
        if waiter is not None and waiter in self._waiters:
            self._drop_waiter(waiter)
            self._notify_waiters()
        if reservation.holds_slot:
            self.release(reservation)

    def _drop_waiter(self, waiter: _Waiter) -> None:
        """把等待者从队列移除并减少其用户的排队计数。"""
        try:
            self._waiters.remove(waiter)
        except ValueError:
            return
        user_id = waiter.reservation.user_id
        remaining = self._waiting_by_user.get(user_id, 0) - 1
        if remaining > 0:
            self._waiting_by_user[user_id] = remaining
        else:
            self._waiting_by_user.pop(user_id, None)

    def _grant(self, waiter: _Waiter) -> None:
        """把排队等待者转为运行状态并唤醒其等待协程。"""
        self._drop_waiter(waiter)
        reservation = waiter.reservation
        self._active += 1
        self._active_by_user[reservation.user_id] = (
            self._active_by_user.get(reservation.user_id, 0) + 1
        )
        reservation.holds_slot = True
        if not waiter.future.done():
            waiter.future.set_result(None)
        else:
            self.release(reservation)

    def _drop_slot(self, user_id: uuid.UUID) -> None:
        """减少用户与全局活跃计数，并尝试放行后续等待者。"""
        self._active = max(0, self._active - 1)
        remaining = self._active_by_user.get(user_id, 0) - 1
        if remaining > 0:
            self._active_by_user[user_id] = remaining
        else:
            self._active_by_user.pop(user_id, None)
        self._dispatch()

    def _dispatch(self) -> None:
        """按入队顺序放行可立即执行的等待者，直到名额用满或均被单用户上限阻塞。"""
        granted = False
        while self._active < self.max_concurrent:
            chosen = next(
                (
                    waiter
                    for waiter in self._waiters
                    if self._active_by_user.get(waiter.reservation.user_id, 0)
                    < self.user_max_concurrent
                ),
                None,
            )
            if chosen is None:
                break
            self._grant(chosen)
            granted = True
        if granted:
            self._notify_waiters()

    def _notify_waiters(self) -> None:
        """把最新排队位置与预计等待时间异步推送给所有排队者。"""
        if not self._waiters:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        for index, waiter in enumerate(self._waiters, start=1):
            if waiter.notify is None or waiter.future.done():
                continue
            loop.create_task(self._safe_notify(waiter, index, self._estimate(index)))

    @staticmethod
    async def _safe_notify(waiter: _Waiter, position: int, wait_seconds: float) -> None:
        """执行状态回调，回调异常或等待者已获名额时不影响队列调度。"""
        if waiter.future.done() or waiter.notify is None:
            return
        try:
            await waiter.notify(position, wait_seconds)
        except Exception:
            pass

    def _position_of(self, waiter: _Waiter) -> tuple[int, float]:
        """返回等待者的当前位置（从 1 开始）与预计等待秒数，不在队列中返回 (0, 0)。"""
        for index, item in enumerate(self._waiters, start=1):
            if item is waiter:
                return index, self._estimate(index)
        return 0, 0.0

    def _estimate(self, position: int) -> float:
        """按排队位置、并发上限与单轮预计耗时估算等待秒数。"""
        batches = math.ceil(position / self.max_concurrent)
        return float(max(1, round(batches * self.estimate_seconds)))
