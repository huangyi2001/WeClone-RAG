"""generate_style 命令：为有文章但没有风格提示词的公众号调用模型生成 BloggerStyle。

用法::

    python3 -m app.cli generate_style
    python3 -m app.cli generate_style --account 金渐成
"""

from __future__ import annotations

import asyncio

import typer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cli import cli
from app.core.db import ensure_tables, get_session_factory
from app.models import Article, BloggerStyle
from app.services.style_service import StyleService


async def _missing_accounts(session: AsyncSession, only: set[str] | None) -> list[str]:
    """列出有文章但还没有风格提示词记录的公众号，可按指定名称过滤。"""
    stmt = select(Article.account).where(Article.account != "").distinct().order_by(Article.account)
    accounts = [name for name in (await session.execute(stmt)).scalars().all() if name]
    styled = set((await session.execute(select(BloggerStyle.account))).scalars().all())
    return [name for name in accounts if name not in styled and (only is None or name in only)]


async def _generate(accounts: list[str] | None) -> tuple[int, list[tuple[str, str]]]:
    """逐个为缺少提示词的公众号生成风格，返回成功数与失败列表。"""
    await ensure_tables()
    service = StyleService()
    only = {name.strip() for name in accounts or [] if name.strip()} or None
    generated = 0
    failed: list[tuple[str, str]] = []
    async with get_session_factory()() as session:
        targets = await _missing_accounts(session, only)
        if not targets:
            typer.echo("没有需要生成风格提示词的公众号")
            return 0, failed
        total = len(targets)
        for index, name in enumerate(targets, start=1):
            try:
                record = await service.get_or_generate(session, name)
            except Exception as exc:
                await session.rollback()
                failed.append((name, f"{type(exc).__name__}: {exc}"))
                typer.echo(f"[{index}/{total}] {name}: 生成失败（{failed[-1][1]}）", err=True)
                continue
            generated += 1
            typer.echo(
                f"[{index}/{total}] {name}: 已生成（评分 {record.score}，使用文章 {record.article_count} 篇）"
            )
    return generated, failed


@cli.command("generate_style")
def generate_style(
    account: list[str] | None = typer.Option(
        None, "--account", "-a", help="只处理指定公众号，可重复传入；不传则处理全部缺失的公众号"
    ),
) -> None:
    """为有文章但还没有风格提示词的公众号调用大模型生成 BloggerStyle 记录。"""
    generated, failed = asyncio.run(_generate(account))
    typer.echo(f"完成：生成 {generated} 个，失败 {len(failed)} 个")
    if failed:
        raise typer.Exit(code=1)
