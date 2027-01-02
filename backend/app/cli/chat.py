"""chat 命令：以指定公众号博主的口吻回答用户输入，支持按 thread_id 续聊。

用法::

    PYTHONPATH=backend python3 -m app.cli chat --user demo "nickname" "你怎么看黄金？"
    PYTHONPATH=backend python3 -m app.cli chat --user demo --thread-id <thread_id> "nickname" "那白银呢？"
"""

from __future__ import annotations

import asyncio
import json

import typer
from sqlalchemy import select

from app.cli import cli
from app.core.db import ensure_tables, get_session_factory
from app.models import User
from app.services.chat_service import ChatResult, ChatService


async def _run(
    username: str,
    account: str,
    user_input: str,
    thread_id: str | None,
) -> ChatResult:
    """确保数据表存在后按用户名加载用户并调用对话服务，返回结果。"""
    await ensure_tables()
    async with get_session_factory()() as session:
        user = (
            await session.execute(select(User).where(User.username == username))
        ).scalars().first()
        if user is None:
            raise ValueError(f"用户不存在: {username}")
        return await ChatService().answer(
            session,
            user_id=user.id,
            account=account,
            input=user_input,
            thread_id=thread_id,
        )


def _echo_result(result: ChatResult) -> None:
    """打印会话信息、模型触发的工具调用、参考资料数量、错误与最终回答。"""
    typer.echo(f"thread_id: {result.thread_id}")
    typer.echo(f"对话标题 : {result.title}")
    typer.echo(f"公众号   : {result.account}")
    if result.tool_calls:
        for call in result.tool_calls:
            status = "成功" if call["success"] else "失败"
            arguments = json.dumps(call["arguments"], ensure_ascii=False)
            typer.echo(f"工具调用 : {call['name']}({arguments}) [{status}]")
    else:
        typer.echo("工具调用 : 无（模型直接回答）")
    typer.echo(
        f"参考资料: RAG {len(result.rag_hits)} 条 | 文章 {len(result.articles)} 篇 | "
        f"外网 {len(result.web_results)} 条"
    )
    for error in result.errors:
        typer.echo(f"工具降级: {error}", err=True)
    typer.echo("\n回答:")
    typer.echo(result.answer)


@cli.command("chat")
def chat(
    account: str = typer.Argument(..., help="选择对话的公众号名称"),
    user_input: str = typer.Argument(..., help="用户输入内容"),
    user: str = typer.Option(..., "--user", "-u", help="对话归属的登录用户名"),
    thread_id: str | None = typer.Option(None, "--thread-id", help="续聊时传入已有 thread_id"),
) -> None:
    """按所选公众号博主的语气回答用户输入，模型自主调用 RAG、文章全文与元宝搜索工具。"""
    try:
        result = asyncio.run(_run(user, account, user_input, thread_id))
    except Exception as exc:
        typer.echo(f"对话失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    _echo_result(result)
