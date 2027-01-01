"""stats 命令：查看 LanceDB 各来源的记录条数。

用法::

    PYTHONPATH=backend python3 -m app.cli stats
"""

from __future__ import annotations

import typer

from app.cli import cli
from app.rag.vector_store import LanceVectorStore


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
