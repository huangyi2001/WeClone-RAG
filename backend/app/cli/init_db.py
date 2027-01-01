"""init_db 命令：创建全部 ORM 数据表（已存在则跳过）。

用法::

    PYTHONPATH=backend python3 -m app.cli init_db

开发阶段用它代替数据库迁移脚本，创建 users / refresh_tokens / articles /
blogger_styles / conversations 等表以及 LangGraph checkpoint 相关表。
"""

from __future__ import annotations

import asyncio

import typer

from app.cli import cli
from app.core.checkpoint import setup_checkpoint
from app.core.db import ensure_tables
from app.models import Base


async def _init() -> list[str]:
    """创建全部 ORM 数据表并初始化 LangGraph checkpoint 表，返回 ORM 表名列表。"""
    await ensure_tables()
    await setup_checkpoint()
    return sorted(Base.metadata.tables)


@cli.command("init_db")
def init_db() -> None:
    """创建全部 ORM 数据表与 LangGraph checkpoint 表，已存在的表会跳过。"""
    try:
        tables = asyncio.run(_init())
    except Exception as exc:
        typer.echo(f"初始化数据表失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"数据表已就绪: {', '.join(tables)}")
