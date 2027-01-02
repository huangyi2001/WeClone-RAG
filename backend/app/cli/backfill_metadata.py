"""backfill_metadata 命令：按 JSONL 为已有向量与文章记录补齐 link、md5，不重新向量化。

用法::

    python3 -m app.cli backfill_metadata "/path/to/[金渐成](20270102).jsonl"
    python3 -m app.cli backfill_metadata "/path/to/jsonl_dir"

按公众号（JSONL 的 nickname）、标题、发布时间匹配已有的向量记录与 articles 记录，
只更新 link 与 md5（向量记录为空账号时一并补上账号），不会调用向量接口。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import typer

from app.cli import cli
from app.core.db import ensure_tables, get_session_factory
from app.rag.vector_store import LanceVectorStore
from app.services.article_service import ArticleService
from app.utils import iter_jsonl_articles, iter_jsonl_files


async def _backfill_files(files: list[Path]) -> tuple[int, int, int]:
    """逐文件回填向量与文章 metadata，返回 (处理记录数, 向量命中行数, 文章更新数)。"""
    await ensure_tables()
    store = LanceVectorStore()
    article_service = ArticleService()
    factory = get_session_factory()
    records_total = 0
    vector_rows = 0
    article_rows = 0
    for index, path in enumerate(files, start=1):
        if len(files) > 1:
            typer.echo(f"[{index}/{len(files)}] 处理文件: {path}")
        else:
            typer.echo(f"处理文件: {path}")
        records = [article for _, article in iter_jsonl_articles(path)]
        records_total += len(records)
        for article in records:
            vector_rows += store.backfill_article_metadata(
                md5=article.md5,
                link=article.link,
                account=article.account,
                title=article.title,
                time=article.time,
            )
        async with factory() as session:
            article_rows += await article_service.backfill_metadata(session, records)
        typer.echo(f"  已处理 {len(records)} 条记录")
    return records_total, vector_rows, article_rows


@cli.command("backfill_metadata")
def backfill_metadata(
    jsonl_path: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=True,
        dir_okay=True,
        readable=True,
        help="提供 link 与 md5 的 JSONL 文件或目录路径",
    ),
) -> None:
    """按 JSONL 为已有向量与文章记录回填 link、md5，不重新向量化。"""
    try:
        files = iter_jsonl_files(jsonl_path)
        if not files:
            typer.echo(f"目录中没有 JSONL 文件: {jsonl_path}")
            return
        records_total, vector_rows, article_rows = asyncio.run(_backfill_files(files))
    except typer.Exit:
        raise
    except Exception as exc:
        typer.echo(f"回填失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"处理记录 : {records_total}")
    typer.echo(f"向量更新 : {vector_rows} 行")
    typer.echo(f"文章更新 : {article_rows} 篇")
