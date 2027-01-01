"""chat 命令：以指定公众号博主的口吻回答用户输入，用于本地验证 LangGraph 编排。

用法::

    PYTHONPATH=backend python3 -m app.cli chat "金渐成" "你怎么看黄金？"
"""

from __future__ import annotations

import asyncio

import typer

from app.cli import cli
from app.core.db import ensure_tables, get_session_factory
from app.services.chat_service import ChatResult, ChatService


async def _run(account: str, user_input: str) -> ChatResult:
    """确保数据表存在后调用对话服务并返回结果。"""
    await ensure_tables()
    async with get_session_factory()() as session:
        return await ChatService().answer(session, account=account, input=user_input)


def _echo_result(result: ChatResult) -> None:
    """打印规划决策、检索结果数量、错误与最终回答。"""
    plan = result.plan
    typer.echo(f"公众号  : {result.account}")
    typer.echo(
        f"检索计划: RAG={plan.use_rag} 文章全文={plan.use_articles} 外网搜索={plan.use_web}"
    )
    if plan.use_rag:
        typer.echo(f"  RAG 检索词: {plan.rag_query}")
    if plan.use_articles:
        typer.echo(f"  文章检索词: {plan.article_query}")
    if plan.use_web:
        typer.echo(f"  外网搜索词: {plan.web_query}")
    typer.echo(
        f"参考资料: RAG {len(result.rag_hits)} 条 | 文章 {len(result.articles)} 篇 | "
        f"外网 {len(result.web_results)} 条"
    )
    for error in result.errors:
        typer.echo(f"检索降级: {error}", err=True)
    typer.echo("\n回答:")
    typer.echo(result.answer)


@cli.command("chat")
def chat(
    account: str = typer.Argument(..., help="选择对话的公众号名称"),
    user_input: str = typer.Argument(..., help="用户输入内容"),
) -> None:
    """按所选公众号博主的语气回答用户输入，自动规划并并行执行 RAG、文章全文与外网搜索。"""
    try:
        result = asyncio.run(_run(account, user_input))
    except Exception as exc:
        typer.echo(f"对话失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    _echo_result(result)
