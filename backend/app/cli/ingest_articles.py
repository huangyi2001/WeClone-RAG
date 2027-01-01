"""ingest_articles 命令：把 Markdown 中的完整文章导入数据库 articles 表。

用法::

    PYTHONPATH=backend python3 -m app.cli ingest_articles "/path/to/xxx.md"
    PYTHONPATH=backend python3 -m app.cli ingest_articles "/path/to/markdown_dir"
    PYTHONPATH=backend python3 -m app.cli ingest_articles "/path/to/markdown_dir" --success-dir /path/to/success_articles

参数 ``md_path`` 可传单个文件或目录。公众号名（account）直接取文件名去掉 ``.md`` 后缀，
不从作者行正则匹配。目录模式递归处理所有 ``.md`` 文件，
成功一个移动一个到 ``<目录>/success_articles``（可用 ``--success-dir`` 指定），
中断后重跑即可继续；失败文件留在原目录待重试。
执行前会确保数据表已存在（等价于自动执行一次 init_db）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import typer

from app.cli import cli
from app.core.db import ensure_tables, get_session_factory
from app.services.article_service import (
    ArticleDirectoryResult,
    ArticleImportResult,
    ArticleService,
    SUCCESS_DIR_NAME,
)
from app.utils import resolve_success_dir


def _echo_result(result: ArticleImportResult) -> None:
    """打印单文件文章导入结果摘要。"""
    typer.echo(f"来源文件 : {result.source}")
    typer.echo(f"解析文章 : {result.parsed}")
    typer.echo(f"新增文章 : {result.inserted}")
    typer.echo(f"更新文章 : {result.updated}")
    typer.echo(f"移除旧记录: {result.removed}")
    typer.echo(f"表内总数 : {result.total}")


def _echo_directory_result(result: ArticleDirectoryResult) -> None:
    """打印目录批量导入文章结果摘要。"""
    typer.echo(f"处理目录 : {result.directory}")
    typer.echo(
        f"待处理文件: {result.files_found} | 成功: {result.files_succeeded} | 失败: {len(result.failed)}"
    )
    typer.echo(f"成功文件目录: {result.success_dir}")
    typer.echo(f"新增文章 : {result.inserted}")
    typer.echo(f"更新文章 : {result.updated}")
    typer.echo(f"表内总数 : {result.total}")
    for relative, error in result.failed:
        typer.echo(f"失败文件保留在原目录待重试: {relative} -> {error}", err=True)


async def _run_file(service: ArticleService, md_path: Path) -> None:
    """在独立会话中导入单个 Markdown 文件并打印摘要。"""
    typer.echo(f"开始处理: {md_path}")
    factory = get_session_factory()
    async with factory() as session:
        result = await service.import_markdown(session, md_path)
    _echo_result(result)


async def _run_directory(
    service: ArticleService,
    directory: Path,
    success_dir: Path | None,
) -> None:
    """批量导入目录下的 Markdown，打印逐文件进度与汇总，有失败时非零退出。"""
    root = directory.expanduser().resolve()
    done_dir = resolve_success_dir(root, success_dir, default_name=SUCCESS_DIR_NAME)
    total_files = len(service.list_markdown_files(root, success_dir=done_dir))
    if total_files == 0:
        typer.echo(f"目录中没有待处理的 Markdown 文件: {root}")
        return

    def on_file_start(path: Path, index: int, total: int) -> None:
        """打印当前处理的文件序号与相对路径。"""
        typer.echo(f"[{index}/{total}] 处理文件: {path.relative_to(root)}")

    typer.echo(f"开始处理目录: {root}（共 {total_files} 个文件）")
    result = await service.import_directory(
        root,
        success_dir=done_dir,
        session_factory=get_session_factory(),
        on_file_start=on_file_start,
    )
    _echo_directory_result(result)
    if result.failed:
        raise typer.Exit(code=1)


async def _run(md_path: Path, success_dir: Path | None) -> None:
    """确保数据表存在后按文件或目录方式导入文章。"""
    await ensure_tables()
    service = ArticleService()
    if md_path.is_dir():
        await _run_directory(service, md_path, success_dir)
        return
    await _run_file(service, md_path)


@cli.command("ingest_articles")
def ingest_articles(
    md_path: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=True,
        dir_okay=True,
        readable=True,
        help="要导入文章表的 Markdown 文件或目录路径",
    ),
    success_dir: Path | None = typer.Option(
        None,
        "--success-dir",
        help="目录模式下成功文件移动到的目录，默认是 <目录>/success_articles",
    ),
) -> None:
    """把 Markdown 中的完整文章（标题、公众号、时间、正文）导入数据库 articles 表，支持文件或目录。"""
    if md_path.is_file() and success_dir is not None:
        typer.echo("--success-dir 仅支持目录模式", err=True)
        raise typer.Exit(code=1)
    try:
        asyncio.run(_run(md_path, success_dir))
    except typer.Exit:
        raise
    except Exception as exc:
        typer.echo(f"导入失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc
