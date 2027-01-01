"""optimize 命令：合并 LanceDB 小碎片并清理旧数据文件。

用法::

    PYTHONPATH=backend python3 -m app.cli optimize

入库完成后执行，打印优化前后的记录数、碎片数与占用空间。
"""

from __future__ import annotations

import typer

from app.cli import cli
from app.rag.vector_store import LanceVectorStore, OptimizeResult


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
