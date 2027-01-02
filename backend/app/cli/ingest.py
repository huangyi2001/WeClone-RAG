"""ingest 命令：从 JSONL 导入文章到 articles 表并向量化写入 LanceDB。

用法::

    python3 -m app.cli ingest "/path/to/[nickname](20270102).jsonl"
    python3 -m app.cli ingest "/path/to/jsonl_dir"

一行 JSON 是一篇文章，公众号名取 nickname 字段，link 与 md5 同时写入文章表与向量 metadata。
导入前会检查文章表与向量库中是否已存在同一篇文章（按 md5、原文链接或公众号标题时间匹配），
已存在的文章不会重复插入，已有向量记录的文章不会重复向量化，可重复运行。
参数可传单个 JSONL 文件或目录（目录递归处理所有 .jsonl）。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import typer

from app.cli import cli
from app.core.db import ensure_tables
from app.services.ingest_service import IngestResult, IngestService
from app.utils import iter_jsonl_files


class _ProgressPrinter:
    """按时间节流打印导入进度，避免逐篇刷屏拖慢入库。"""

    def __init__(self, interval: float = 1.0) -> None:
        """记录最小输出间隔与上次输出时间。"""
        self.interval = interval
        self._last = 0.0

    def __call__(self, done: int, total: int) -> None:
        """距上次输出超过间隔或处理完成时打印当前进度。"""
        now = time.monotonic()
        if done < total and now - self._last < self.interval:
            return
        self._last = now
        typer.echo(f"  处理进度 {done}/{total}")


def _echo_result(result: IngestResult) -> None:
    """打印单个 JSONL 入库结果摘要。"""
    typer.echo(f"文件     : {result.file}")
    typer.echo(f"记录总数 : {result.total}")
    typer.echo(f"文章     : 新增 {result.inserted_articles} | 跳过 {result.skipped_articles}")
    typer.echo(
        f"向量     : 向量化 {result.vectorized_articles} 篇 | 跳过 {result.skipped_vector_articles} 篇"
    )
    typer.echo(f"新增向量块: {result.chunks} | 请求批次: {result.batches}")
    typer.echo(f"表内总数 : 向量 {result.table_total} | 文章 {result.article_total}")
    if result.failed:
        typer.echo(f"失败记录 : {len(result.failed)}")
        for line_no, title, error in result.failed:
            typer.echo(f"  第 {line_no} 行《{title}》: {error}", err=True)


async def _run_files(
    files: list[Path],
    batch_size: int | None,
    concurrency: int | None,
    rpm: int | None,
    tpm: int | None,
) -> bool:
    """依次导入所有 JSONL 文件，返回是否存在失败记录。"""
    await ensure_tables()
    service = IngestService(batch_size=batch_size, concurrency=concurrency, rpm=rpm, tpm=tpm)
    failed = 0
    for index, path in enumerate(files, start=1):
        if len(files) > 1:
            typer.echo(f"[{index}/{len(files)}] 开始导入: {path}")
        else:
            typer.echo(f"开始导入: {path}")
        result = await service.ingest_jsonl(path, progress=_ProgressPrinter())
        _echo_result(result)
        failed += len(result.failed)
    return failed > 0


@cli.command()
def ingest(
    jsonl_path: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=True,
        dir_okay=True,
        readable=True,
        help="要导入的 JSONL 文件或目录路径",
    ),
    batch_size: int | None = typer.Option(
        None, "--batch-size", min=1, help="每批请求向量接口的文本条数，默认取配置"
    ),
    concurrency: int | None = typer.Option(
        None,
        "--concurrency",
        "-c",
        min=1,
        help="并发向量化的文章数，默认取配置 EMBEDDING_CONCURRENCY",
    ),
    rpm: int | None = typer.Option(
        None,
        "--rpm",
        min=1,
        help="向量接口每分钟请求上限，默认取配置 EMBEDDING_RPM",
    ),
    tpm: int | None = typer.Option(
        None,
        "--tpm",
        min=1,
        help="向量接口每分钟估算 token 上限，默认取配置 EMBEDDING_TPM",
    ),
) -> None:
    """从 JSONL 导入文章（一行一篇）：缺失的写入文章表并向量化，已存在的跳过不重复处理。"""
    try:
        files = iter_jsonl_files(jsonl_path)
        if not files:
            typer.echo(f"目录中没有 JSONL 文件: {jsonl_path}")
            return
        has_failed = asyncio.run(_run_files(files, batch_size, concurrency, rpm, tpm))
    except typer.Exit:
        raise
    except Exception as exc:
        typer.echo(f"导入失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if has_failed:
        raise typer.Exit(code=1)
