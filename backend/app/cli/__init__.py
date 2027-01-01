"""WeClone-RAG 命令行工具入口，各子命令分文件放在本目录下。

用法::

    python3 -m app.cli --help
    python3 -m app.cli help

在 ``backend`` 目录下可直接执行；在项目根目录执行时用
``PYTHONPATH=backend python3 -m app.cli ...``；安装项目后也可用 ``weclone``。
"""

from __future__ import annotations

import typer

cli = typer.Typer(add_completion=False, help="WeClone-RAG 命令行工具")

from app.cli import chat, help_cmd, ingest, ingest_articles, init_db, optimize, rag_query, stats


def main() -> None:
    """命令行入口，供 ``python -m app.cli`` 与 ``weclone`` 调用。"""
    cli()
