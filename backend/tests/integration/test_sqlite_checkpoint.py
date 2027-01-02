"""SQLite checkpoint 测试：按连接串选择 SQLite saver 并创建 checkpoint 表。"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from app.config import Configuration
from app.core.checkpoint import (
    CheckpointerError,
    SqliteCheckpointer,
    get_checkpointer,
    setup_checkpoint,
)


async def _sqlite_checkpoint_flow(tmp_path: Path) -> None:
    """校验 SQLite 连接串命中 SqliteCheckpointer、表能创建且 saver 按实例复用。"""
    pytest.importorskip("langgraph.checkpoint.sqlite.aio")
    db_path = tmp_path / "checkpoint.db"
    settings = Configuration(database_url=f"sqlite+aiosqlite:///{db_path}")

    manager = get_checkpointer(settings)
    assert isinstance(manager, SqliteCheckpointer)
    saver = await manager.get()
    assert await manager.get() is saver
    assert hasattr(saver, "adelete_thread")
    await manager.close()

    with sqlite3.connect(db_path) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    print("SQLite checkpoint 表:", sorted(tables))
    assert {"checkpoints", "writes"} <= tables


def test_sqlite_checkpointer_and_setup(tmp_path: Path) -> None:
    """校验 SQLite checkpoint 初始化与 setup_checkpoint 建表。"""
    asyncio.run(_sqlite_checkpoint_flow(tmp_path))


async def _sqlite_parent_dir_flow(tmp_path: Path) -> None:
    """校验 SQLite 文件父目录不存在时 setup_checkpoint 会自动创建并建表。"""
    pytest.importorskip("langgraph.checkpoint.sqlite.aio")
    db_path = tmp_path / "nested" / "relative.db"
    settings = Configuration(database_url=f"sqlite+aiosqlite:///{db_path}")
    await setup_checkpoint(settings)
    assert db_path.is_file()


def test_sqlite_checkpoint_creates_parent_dir(tmp_path: Path) -> None:
    """校验 SQLite 文件父目录自动创建且 init_db 所用 setup_checkpoint 可完成。"""
    asyncio.run(_sqlite_parent_dir_flow(tmp_path))


async def _sqlite_memory_rejected_flow() -> None:
    """校验内存 SQLite 无法用于短期记忆时给出明确错误。"""
    pytest.importorskip("langgraph.checkpoint.sqlite.aio")
    settings = Configuration(database_url="sqlite+aiosqlite:///:memory:")
    with pytest.raises(CheckpointerError) as err:
        get_checkpointer(settings)
    print("内存 SQLite 错误:", err.value)
    assert "文件数据库" in str(err.value)


def test_sqlite_memory_rejected_for_checkpoint() -> None:
    """校验 SQLite 内存库用于 checkpoint 时报错。"""
    asyncio.run(_sqlite_memory_rejected_flow())
