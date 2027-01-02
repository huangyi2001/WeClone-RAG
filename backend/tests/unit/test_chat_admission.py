"""流式对话准入控制测试：并发上限、排队、单用户限制、超时与取消。"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from app.core.exceptions import AppError
from app.services.chat_admission import ChatAdmissionController


def _user() -> uuid.UUID:
    """生成随机用户 ID。"""
    return uuid.uuid4()


def test_admission_limits_and_queue_release() -> None:
    """校验全局并发上限、排队放行顺序、队列上限与单用户限制。"""

    async def _flow() -> None:
        """在单个事件循环内验证准入控制行为。"""
        controller = ChatAdmissionController(
            max_concurrent=1,
            queue_size=2,
            queue_timeout_seconds=5,
            user_max_concurrent=1,
            user_max_queued=1,
        )
        user_a, user_b, user_c = _user(), _user(), _user()
        first = controller.reserve(user_a)
        assert first.holds_slot and not first.queued

        second = controller.reserve(user_b)
        assert second.queued and not second.holds_slot
        position_called: list[tuple[int, float]] = []

        async def on_status(position: int, wait_seconds: float) -> None:
            """记录排队位置回调。"""
            position_called.append((position, wait_seconds))

        waiter_task = asyncio.create_task(controller.wait(second, on_status=on_status))
        await asyncio.sleep(0)
        assert position_called and position_called[0][0] == 1
        assert position_called[0][1] == 15.0

        third = controller.reserve(user_c)
        assert third.queued
        with pytest.raises(AppError) as full:
            controller.reserve(_user())
        assert full.value.status_code == 429
        assert full.value.code == "server_busy"

        with pytest.raises(AppError) as same_user:
            controller.reserve(user_b)
        assert same_user.value.code == "server_busy"

        controller.release(first)
        await asyncio.wait_for(waiter_task, timeout=1)
        assert second.holds_slot
        assert controller.active == 1 and controller.queued == 1

        controller.release(second)
        await controller.wait(third)
        assert third.holds_slot
        controller.release(third)
        assert controller.active == 0 and controller.queued == 0

    asyncio.run(_flow())


def test_admission_queue_timeout_and_cancel() -> None:
    """校验排队超时与取消都会移除等待者并清理队列。"""

    async def _flow() -> None:
        """验证超时与取消的队列清理。"""
        controller = ChatAdmissionController(
            max_concurrent=1,
            queue_size=2,
            queue_timeout_seconds=0.05,
            user_max_concurrent=1,
            user_max_queued=1,
        )
        holder = controller.reserve(_user())
        timed_out = controller.reserve(_user())
        with pytest.raises(AppError) as exc:
            await controller.wait(timed_out)
        assert exc.value.code == "queue_timeout"
        assert controller.queued == 0

        waiting = controller.reserve(_user())

        async def _wait() -> None:
            """执行会被取消的排队等待。"""
            await controller.wait(waiting)

        task = asyncio.create_task(_wait())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert controller.queued == 0
        controller.release(holder)
        assert controller.active == 0

    asyncio.run(_flow())
