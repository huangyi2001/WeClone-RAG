"""命令行工具：把 Markdown 切片向量化并写入 LanceDB。

用法::

    python3 backend/app/cli.py ingest "/path/to/xxx.md"
    python3 backend/app/cli.py ingest "/path/to/markdown_dir"
    python3 backend/app/cli.py rag_query "金渐成怎么看财富"
    python3 backend/app/cli.py stats
    python3 backend/app/cli.py optimize

目录模式会递归处理所有 ``.md`` 文件，成功一个移动一个到
``<目录>/success``（可用 ``--success-dir`` 指定），中断后重跑即可继续。
也可以安装项目后使用 ``weclone`` 命令（见 pyproject.toml 的 scripts）。
"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import typer

from app.rag.embedding import EmbeddingError
from app.rag.vector_store import LanceVectorStore, OptimizeResult
from app.services.ingest_service import DirectoryIngestResult, IngestResult, IngestService
from app.services.rag_service import RagHit, RagService

cli = typer.Typer(add_completion=False, help="WeClone-RAG 命令行工具")


def _echo_progress(done: int, total: int) -> None:
    """打印当前文件的向量化进度。"""
    typer.echo(f"  向量化进度 {done}/{total}")


def _echo_result(result: IngestResult) -> None:
    """打印单文件入库结果摘要。"""
    typer.echo(f"来源文件 : {result.source}")
    typer.echo(f"切块数量 : {result.chunks}")
    typer.echo(f"请求批次 : {result.batches}")
    typer.echo(f"目标表   : {result.table}")
    typer.echo(f"表内总数 : {result.total}")


def _echo_directory_result(result: DirectoryIngestResult) -> None:
    """打印目录批量入库结果摘要。"""
    typer.echo(f"处理目录 : {result.directory}")
    typer.echo(f"待处理文件: {result.files_found} | 成功: {result.files_succeeded} | 失败: {len(result.failed)}")
    typer.echo(f"成功文件目录: {result.success_dir}")
    typer.echo(f"新增切块 : {result.chunks}")
    typer.echo(f"目标表   : {result.table}")
    typer.echo(f"表内总数 : {result.total}")
    for relative, error in result.failed:
        typer.echo(f"失败文件保留在原目录待重试: {relative} -> {error}", err=True)


@cli.command()
def ingest(
    md_path: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=True,
        dir_okay=True,
        readable=True,
        help="要向量化的 Markdown 文件或目录路径",
    ),
    batch_size: int | None = typer.Option(
        None, "--batch-size", min=1, help="每批请求向量接口的文本条数，默认取配置"
    ),
    success_dir: Path | None = typer.Option(
        None,
        "--success-dir",
        help="目录模式下成功文件移动到的目录，默认是 <目录>/success",
    ),
) -> None:
    """切块 Markdown、调用腾讯云向量接口并写入 LanceDB，支持文件或目录。"""
    service = IngestService(batch_size=batch_size)
    if md_path.is_dir():
        _ingest_directory(service, md_path, success_dir)
        return

    if success_dir is not None:
        typer.echo("--success-dir 仅支持目录模式", err=True)
        raise typer.Exit(code=1)

    typer.echo(f"开始处理: {md_path}")
    try:
        result = service.ingest_markdown(md_path, progress=_echo_progress)
    except (EmbeddingError, ValueError, OSError) as exc:
        typer.echo(f"入库失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    _echo_result(result)


def _ingest_directory(
    service: IngestService,
    directory: Path,
    success_dir: Path | None,
) -> None:
    """执行目录模式入库，打印逐文件进度与汇总，有失败时以非零码退出。"""
    root = directory.expanduser().resolve()
    total_files = len(service.list_markdown_files(root, success_dir=success_dir))
    if total_files == 0:
        typer.echo(f"目录中没有待处理的 Markdown 文件: {root}")
        return

    def on_file_start(path: Path, index: int, total: int) -> None:
        """打印当前处理的文件序号与相对路径。"""
        typer.echo(f"[{index}/{total}] 处理文件: {path.relative_to(root)}")

    typer.echo(f"开始处理目录: {root}（共 {total_files} 个文件）")
    try:
        result = service.ingest_directory(
            root,
            success_dir=success_dir,
            on_file_start=on_file_start,
            progress=_echo_progress,
        )
    except (NotADirectoryError, OSError) as exc:
        typer.echo(f"目录处理失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    _echo_directory_result(result)
    if result.failed:
        raise typer.Exit(code=1)


@cli.command("rag_query")
def rag_query(
    query: str = typer.Argument(..., help="要在向量库中检索的查询文本"),
    top_k: int = typer.Option(5, "--top-k", "-k", min=1, max=50, help="返回结果条数"),
) -> None:
    """把查询文本向量化，在 LanceDB 中检索并打印最相近的知识块。"""
    service = RagService()
    typer.echo(f"查询: {query}")
    try:
        hits = service.search(query, top_k=top_k)
    except (EmbeddingError, ValueError, OSError) as exc:
        typer.echo(f"查询失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if not hits:
        typer.echo(f"没有检索到结果，请先确认向量库 {service.store.uri} / {service.store.table_name} 已入库数据")
        return
    _echo_hits(hits)


def _echo_hits(hits: list[RagHit]) -> None:
    """格式化打印检索结果：序号、距离、元数据、正文与来源。"""
    for rank, hit in enumerate(hits, start=1):
        typer.echo(f"\n[{rank}] 距离: {hit.distance:.4f}")
        typer.echo(f"  标题: {hit.title} | 作者: {hit.author} | 时间: {hit.time}")
        typer.echo(f"  正文: {hit.text}")
        typer.echo(f"  来源: {hit.source}#{hit.chunk_index}")
    typer.echo(f"\n共返回 {len(hits)} 条结果")


@cli.command()
def stats() -> None:
    """查看 LanceDB 各来源的记录条数。"""
    store = LanceVectorStore()
    counts = store.source_stats()
    if not counts:
        typer.echo(f"向量库为空: {store.uri} / {store.table_name}")
        return
    typer.echo(f"向量库: {store.uri} / {store.table_name}")
    for source, count in sorted(counts.items()):
        typer.echo(f"{count:>8}  {source}")
    typer.echo(f"合计: {sum(counts.values())}")


@cli.command()
def optimize() -> None:
    """合并 LanceDB 表中的小碎片并清理旧数据文件，提升检索性能。"""
    store = LanceVectorStore()
    if not store.exists():
        typer.echo(f"向量库为空: {store.uri} / {store.table_name}")
        return
    typer.echo(f"开始合并碎片: {store.uri} / {store.table_name}")
    try:
        result = store.optimize()
    except (OSError, RuntimeError, ValueError) as exc:
        typer.echo(f"合并失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    _echo_optimize_result(result)


def _echo_optimize_result(result: OptimizeResult) -> None:
    """打印表优化前后的碎片数量与占用空间。"""
    typer.echo(f"记录条数 : {result.rows}")
    typer.echo(
        f"碎片数量 : {result.fragments_before} -> {result.fragments_after}"
        f"（小碎片 {result.small_fragments_before} -> {result.small_fragments_after}）"
    )
    typer.echo(
        f"占用空间 : {_format_bytes(result.bytes_before)} -> {_format_bytes(result.bytes_after)}"
    )
    typer.echo("合并完成")


def _format_bytes(size: int) -> str:
    """把字节数格式化为可读的大小单位。"""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024
    return f"{int(size)} B"


def main() -> None:
    """命令行入口。"""
    cli()


if __name__ == "__main__":
    main()
