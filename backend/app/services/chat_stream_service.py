"""流式对话服务：后台任务运行对话图，把阶段事件与回答分片写入事件总线，SSE 接口只负责转发。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Configuration, get_configuration
from app.core.db import get_session_factory
from app.core.exceptions import AppError, NotFoundError
from app.core.logging import logger
from app.models import Conversation
from app.services.chat_admission import ChatAdmissionController, Reservation
from app.services.chat_service import ChatService
from app.streaming import StreamBroker

__all__ = ["ChatStreamService", "StreamStartResult"]


@dataclass(frozen=True, slots=True)
class StreamStartResult:
    """发起流式对话的结果：流 id、会话 thread_id 与公众号。"""

    stream_id: str
    thread_id: str
    account: str


class ChatStreamService:
    """流式对话编排：准备会话、启动后台生成任务、管理取消与订阅权限。"""

    def __init__(
        self,
        *,
        chat_service: ChatService,
        broker: StreamBroker,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        settings: Configuration | None = None,
        admission: ChatAdmissionController | None = None,
    ) -> None:
        """注入对话服务、事件总线、会话工厂与准入控制器。"""
        self.chat_service = chat_service
        self.broker = broker
        self._session_factory = session_factory
        self.settings = settings or get_configuration()
        self.admission = admission or ChatAdmissionController.from_settings(self.settings)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._meta: dict[str, tuple[str, bool]] = {}

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """后台任务使用的会话工厂，未注入时取项目默认工厂。"""
        if self._session_factory is None:
            self._session_factory = get_session_factory()
        return self._session_factory

    async def start(
        self,
        *,
        user_id: uuid.UUID,
        input: str,
        account: str | None = None,
        thread_id: str | None = None,
    ) -> StreamStartResult:
        """校验会话并落库、申请并发名额、创建流并启动后台任务，立即返回 stream_id 与 thread_id。"""
        await self.chat_service.resolve_graph()
        reservation = self.admission.reserve(user_id)
        try:
            async with self.session_factory() as session:
                conversation, is_new = await self.chat_service.prepare_conversation(
                    session,
                    user_id=user_id,
                    input=input,
                    account=account,
                    thread_id=thread_id,
                )
                await session.commit()
                target_thread = conversation.thread_id
                name = conversation.account
            text = input.strip()
            stream_id = uuid.uuid4().hex
            await self.broker.create(stream_id, str(user_id))
            task = asyncio.create_task(
                self._run(
                    stream_id=stream_id,
                    user_id=user_id,
                    thread_id=target_thread,
                    text=text,
                    is_new=is_new,
                    reservation=reservation,
                ),
                name=f"chat-stream-{stream_id}",
            )
            self._tasks[stream_id] = task
            self._meta[stream_id] = (target_thread, is_new)
            task.add_done_callback(self._task_done_callback(stream_id))
        except BaseException:
            self.admission.release(reservation)
            raise
        await asyncio.sleep(0)
        logger.info(
            "stream | 发起流式对话 stream_id={} thread_id={}，公众号={}，排队={}",
            stream_id,
            target_thread,
            name,
            reservation.queued,
        )
        return StreamStartResult(stream_id=stream_id, thread_id=target_thread, account=name)

    async def ensure_subscriber(self, stream_id: str, *, user_id: str) -> None:
        """校验当前用户拥有该流，否则抛出 404。"""
        if not await self.broker.is_owner(stream_id, user_id):
            raise NotFoundError("对话流不存在或已过期", code="stream_not_found")

    async def cancel(self, stream_id: str, *, user_id: str) -> bool:
        """取消后台生成任务并等待其收尾，首轮新建会话在取消后清理，正在运行返回 True。"""
        await self.ensure_subscriber(stream_id, user_id=user_id)
        task = self._tasks.get(stream_id)
        if task is None or task.done():
            return False
        meta = self._meta.get(stream_id)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if meta is not None and meta[1]:
            await self._drop_conversation(meta[0])
        return True

    async def _run(
        self,
        *,
        stream_id: str,
        user_id: uuid.UUID,
        thread_id: str,
        text: str,
        is_new: bool,
        reservation: Reservation,
    ) -> None:
        """后台任务：排队等待名额、运行对话图、实时推送回答增量并发送终止事件。"""
        generating = False

        async def emit(event_type: str, data: dict[str, Any]) -> None:
            """把对话图节点发出的事件转发到当前流。"""
            await self._publish(stream_id, event_type, data)

        async def emit_delta(text: str) -> None:
            """把模型输出的文本增量立即写入当前流，首次输出前补发阶段事件。"""
            nonlocal generating
            if not text:
                return
            if not generating:
                generating = True
                await self._publish(
                    stream_id,
                    "status",
                    {"stage": "generating", "message": "正在输出回答…"},
                )
            await self._publish(stream_id, "delta", {"text": text})

        async def queue_status(position: int, wait_seconds: float) -> None:
            """把排队位置与预计等待时间推送给前端。"""
            await self._publish(
                stream_id,
                "status",
                {
                    "stage": "queued",
                    "message": f"当前排队第 {position} 位，预计等待约 {int(wait_seconds)} 秒",
                    "position": position,
                    "wait_seconds": wait_seconds,
                },
            )

        try:
            await self._publish(
                stream_id,
                "status",
                {"stage": "start", "message": "正在连接对话服务…"},
            )
            if reservation.queued:
                await self.admission.wait(reservation, on_status=queue_status)
                await self._publish(
                    stream_id,
                    "status",
                    {"stage": "admitted", "message": "已获得生成名额，正在准备对话…"},
                )
            async with self.session_factory() as session:
                conversation = await session.get(Conversation, thread_id)
                if conversation is None or conversation.user_id != user_id:
                    raise NotFoundError("对话不存在", code="conversation_not_found")
                account = conversation.account
                initial_title = conversation.title
            result = await self.chat_service.run_conversation(
                thread_id=thread_id,
                user_id=user_id,
                account=account,
                is_new=is_new,
                text=text,
                initial_title=initial_title,
                on_event=emit,
                on_delta=emit_delta,
            )
            await self._publish(stream_id, "done", result.to_stream_dict())
            logger.info("stream | 流式对话完成 stream_id={} thread_id={}", stream_id, thread_id)
        except asyncio.CancelledError:
            logger.info("stream | 生成已取消 stream_id={} thread_id={}", stream_id, thread_id)
            await self._publish(stream_id, "cancelled", {"message": "已停止生成"})
            raise
        except AppError as exc:
            logger.warning("stream | 生成失败 stream_id={}：{}", stream_id, exc.message)
            await self._publish(
                stream_id,
                "error",
                {"code": exc.code, "message": exc.message},
            )
            if is_new:
                await self._drop_conversation(thread_id)
        except Exception as exc:
            logger.warning("stream | 生成异常 stream_id={}：{}", stream_id, exc)
            await self._publish(
                stream_id,
                "error",
                {
                    "code": "internal_error",
                    "message": f"生成失败: {type(exc).__name__}: {exc}",
                },
            )
            if is_new:
                await self._drop_conversation(thread_id)
        finally:
            self.admission.release(reservation)
            await self._close(stream_id)

    async def _publish(self, stream_id: str, event_type: str, data: dict[str, Any]) -> None:
        """向事件总线发布事件，推送失败只记警告，不影响对话流程本身。"""
        try:
            await self.broker.publish(stream_id, event_type, data)
        except Exception as exc:
            logger.warning("stream | 事件推送失败 stream_id={} type={}：{}", stream_id, event_type, exc)

    async def _close(self, stream_id: str) -> None:
        """关闭事件流，失败只记警告。"""
        try:
            await self.broker.close(stream_id)
        except Exception as exc:
            logger.warning("stream | 关闭流失败 stream_id={}：{}", stream_id, exc)

    async def _drop_conversation(self, thread_id: str) -> None:
        """取消首轮生成后清理刚创建的会话记录与 checkpoint，避免留下空会话。"""
        try:
            async with self.session_factory() as session:
                conversation = await session.get(Conversation, thread_id)
                if conversation is not None:
                    await session.delete(conversation)
                    await session.commit()
            await self.chat_service.delete_thread_state(thread_id)
        except Exception as exc:
            logger.warning("stream | 清理取消会话失败 thread_id={}：{}", thread_id, exc)

    def _task_done_callback(self, stream_id: str) -> Callable[[asyncio.Task[None]], None]:
        """生成后台任务结束回调，用于从运行表中移除任务。"""

        def _remove(task: asyncio.Task[None]) -> None:
            """任务结束后清理运行表与元信息，并记录未预期异常。"""
            self._tasks.pop(stream_id, None)
            self._meta.pop(stream_id, None)
            if task.cancelled():
                return
            error = task.exception()
            if error is not None:
                logger.warning("stream | 后台任务异常 stream_id={}：{}", stream_id, error)

        return _remove
