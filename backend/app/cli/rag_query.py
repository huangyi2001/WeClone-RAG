"""rag_query 命令：把查询文本向量化后在 LanceDB 中检索并打印结果。

用法::

    python3 -m app.cli rag_query "金渐成怎么看财富"
    python3 -m app.cli rag_query "金渐成怎么看财富" -k 3 -c 3

参数 ``query`` 为必填的检索文本，``--top-k / -k`` 指定返回条数（默认 5，范围 1-50），
``--context / -c`` 指定每条命中附带的原文上下文行数（上下各 N 行，默认 3，0 表示不附带）。
"""

from __future__ import annotations

import typer

from app.cli import cli
from app.rag.embedding import EmbeddingError
from app.services.rag_service import RagHit, RagService


@cli.command("rag_query")
def rag_query(
    query: str = typer.Argument(..., help="要在向量库中检索的查询文本"),
    top_k: int = typer.Option(5, "--top-k", "-k", min=1, max=50, help="返回结果条数"),
    context: int = typer.Option(
        3,
        "--context",
        "-c",
        min=0,
        max=20,
        help="每条命中附带的原文上下文行数（上下各 N 行，0 表示不附带）",
    ),
) -> None:
    """把查询文本向量化，在 LanceDB 中检索并打印最相近的知识块及上下文。"""
    service = RagService()
    typer.echo(f"查询: {query}")
    try:
        hits = service.search(query, top_k=top_k, context_lines=context)
    except (EmbeddingError, ValueError, OSError) as exc:
        typer.echo(f"查询失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if not hits:
        typer.echo(f"没有检索到结果，请先确认向量库 {service.store.uri} / {service.store.table_name} 已入库数据")
        return
    _echo_hits(hits)


def _echo_hits(hits: list[RagHit]) -> None:
    """格式化打印检索结果：序号、距离、元数据、上下文行与来源。"""
    for rank, hit in enumerate(hits, start=1):
        typer.echo(f"\n[{rank}] 距离: {hit.distance:.4f}")
        typer.echo(f"  标题: {hit.title} | 公众号: {hit.account} | 作者: {hit.author} | 时间: {hit.time}")
        for line in hit.before:
            typer.echo(f"       {line}")
        typer.echo(f"  命中: {hit.text}")
        for line in hit.after:
            typer.echo(f"       {line}")
        typer.echo(f"  来源: {hit.source}#{hit.chunk_index}")
    typer.echo(f"\n共返回 {len(hits)} 条结果")
