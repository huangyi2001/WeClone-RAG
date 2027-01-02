"""WeClone-RAG 命令行工具入口，各子命令分文件放在本目录下。

用法::

    python3 -m app.cli --help
    python3 -m app.cli help

项目根目录（根目录 ``app`` 链接到 ``backend/app``）与 ``backend`` 目录下均可直接执行；
也可以用 ``PYTHONPATH=backend python3 -m app.cli ...``，安装项目后可用 ``weclone``。
"""

from __future__ import annotations

import typer

from app.core.logging import setup_logging

cli = typer.Typer(add_completion=False, help="WeClone-RAG 命令行工具")

from app.cli import (
    backfill_metadata,
    chat,
    create_user,
    graph,
    help_cmd,
    ingest,
    init_db,
    optimize,
    rag_query,
    stats,
)


def main() -> None:
    """命令行入口，供 ``python -m app.cli`` 与 ``weclone`` 调用。"""
    setup_logging()
    cli()
