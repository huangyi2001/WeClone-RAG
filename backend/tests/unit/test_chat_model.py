"""对话模型流式接口测试：文本增量逐段回调且完整响应拼接一致。"""

from __future__ import annotations

import asyncio

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage

from app.core.chat_model import stream_message


def test_stream_message_emits_deltas_and_accumulates() -> None:
    """校验流式调用按片段回调文本增量并返回累积后的完整消息。"""

    async def _flow() -> None:
        """用假聊天模型执行一次流式调用。"""
        model = GenericFakeChatModel(messages=iter([AIMessage(content="你好 世界 abc")]))
        pieces: list[str] = []

        async def on_delta(text: str) -> None:
            """收集每次文本增量。"""
            pieces.append(text)

        response = await stream_message(model, [HumanMessage(content="hi")], on_delta)
        assert response.content == "你好 世界 abc"
        assert "".join(pieces) == "你好 世界 abc"

    asyncio.run(_flow())
