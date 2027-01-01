"""graph 命令：打印博主对话 ReAct 图的流程图。

用法::

    python3 -m app.cli graph
    python3 -m app.cli graph --mermaid
"""

from __future__ import annotations

import typer

from app.agents.graph import build_chat_graph
from app.cli import cli


@cli.command("graph")
def graph_command(
    mermaid: bool = typer.Option(
        False, "--mermaid", help="输出 Mermaid 文本而不是 ASCII 流程图"
    ),
) -> None:
    """打印 LangGraph 博主对话流程图（ASCII，未安装 grandalf 时回退 Mermaid）。"""
    drawable = build_chat_graph().get_graph()
    if not mermaid:
        try:
            typer.echo(drawable.draw_ascii())
            return
        except ImportError:
            typer.echo("未安装 grandalf，无法生成 ASCII 流程图，改用 Mermaid（安装：pip install grandalf）：")
    typer.echo(drawable.draw_mermaid())
