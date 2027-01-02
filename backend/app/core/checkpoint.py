"""LangGraph 短期记忆 checkpoint：按数据库类型使用 PostgreSQL 或 SQLite 持久化。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import aiosqlite
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.engine import make_url

from app.config import Configuration, get_configuration

__all__ = [
    "CheckpointerError",
    "PostgresCheckpointer",
    "SqliteCheckpointer",
    "get_checkpointer",
    "get_postgres_checkpointer",
    "is_sqlite_url",
    "setup_checkpoint",
    "to_psycopg_dsn",
]

_DSN_PREFIXES = (
    "postgresql+asyncpg://",
    "postgresql+psycopg://",
    "postgresql+psycopg_async://",
)


class CheckpointerError(RuntimeError):
    """短期记忆 checkpoint 存储不可用或初始化失败。"""


def to_psycopg_dsn(database_url: str) -> str:
    """把 SQLAlchemy 异步连接串转换为 psycopg 可用的连接串。"""
    for prefix in _DSN_PREFIXES:
        if database_url.startswith(prefix):
            return "postgresql://" + database_url[len(prefix) :]
    return database_url


class PostgresCheckpointer:
    """懒加载 AsyncPostgresSaver：首次使用时打开连接池并建表，按事件循环缓存。"""

    def __init__(self, dsn: str, *, max_size: int = 10, timeout: float = 10.0) -> None:
        """保存 psycopg 连接串与连接池参数。"""
        self.dsn = dsn
        self.max_size = max(1, max_size)
        self.timeout = timeout
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pool: AsyncConnectionPool | None = None
        self._saver: AsyncPostgresSaver | None = None

    async def get(self) -> AsyncPostgresSaver:
        """返回当前事件循环对应的 checkpointer，首次调用会建池并初始化 checkpoint 表。"""
        loop = asyncio.get_running_loop()
        if self._saver is not None and self._loop is loop and not loop.is_closed():
            return self._saver
        await self._discard()
        pool = AsyncConnectionPool(
            conninfo=self.dsn,
            min_size=1,
            max_size=self.max_size,
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
        )
        try:
            await pool.open(wait=True, timeout=self.timeout)
            saver = AsyncPostgresSaver(pool)
            await saver.setup()
        except Exception as exc:
            await pool.close()
            raise CheckpointerError(f"PostgreSQL 短期记忆初始化失败: {exc}") from exc
        self._loop = loop
        self._pool = pool
        self._saver = saver
        return saver

    async def close(self) -> None:
        """关闭当前连接池并释放缓存，供 CLI 或应用关闭时调用。"""
        await self._discard()

    async def _discard(self) -> None:
        """清理已缓存的连接池与 saver，事件循环切换或关闭时丢弃旧连接。"""
        pool, self._pool = self._pool, None
        self._saver = None
        self._loop = None
        if pool is None:
            return
        try:
            await pool.close()
        except Exception:
            pass


class SqliteCheckpointer:
    """懒加载 AsyncSqliteSaver：首次使用时打开连接并建表，按事件循环缓存。"""

    def __init__(self, path: str) -> None:
        """保存 SQLite 文件路径。"""
        self.path = path
        self._loop: asyncio.AbstractEventLoop | None = None
        self._conn: aiosqlite.Connection | None = None
        self._saver: BaseCheckpointSaver | None = None

    async def get(self) -> BaseCheckpointSaver:
        """返回当前事件循环对应的 checkpointer，首次调用会建表并开启 WAL。"""
        loop = asyncio.get_running_loop()
        if self._saver is not None and self._loop is loop and not loop.is_closed():
            return self._saver
        await self._discard()
        conn: aiosqlite.Connection | None = None
        try:
            from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            conn = await aiosqlite.connect(self.path, timeout=30)
            await conn.execute("PRAGMA journal_mode=WAL")
            await conn.commit()
            saver: Any = AsyncSqliteSaver(conn)
            await saver.setup()
        except Exception as exc:
            if conn is not None:
                await conn.close()
            raise CheckpointerError(f"SQLite 短期记忆初始化失败: {exc}") from exc
        self._loop = loop
        self._conn = conn
        self._saver = saver
        return saver

    async def close(self) -> None:
        """关闭连接并释放缓存，供 CLI 或应用关闭时调用。"""
        await self._discard()

    async def _discard(self) -> None:
        """清理已缓存的连接与 saver，事件循环切换或关闭时丢弃旧连接。"""
        conn, self._conn = self._conn, None
        self._saver = None
        self._loop = None
        if conn is None:
            return
        try:
            await conn.close()
        except Exception:
            pass


_CHECKPOINTERS: dict[str, PostgresCheckpointer] = {}
_SQLITE_CHECKPOINTERS: dict[str, SqliteCheckpointer] = {}


def is_sqlite_url(database_url: str) -> bool:
    """判断数据库连接串是否指向 SQLite。"""
    try:
        return make_url(database_url).get_backend_name() == "sqlite"
    except Exception:
        return database_url.startswith("sqlite")


def _sqlite_checkpoint_path(database_url: str) -> str:
    """从 SQLAlchemy 的 SQLite 连接串中取出 checkpoint 数据库文件路径。"""
    database = make_url(database_url).database
    if not database or database == ":memory:" or database.startswith("file:"):
        raise CheckpointerError("SQLite 短期记忆需要文件数据库，不能使用内存数据库")
    return str(Path(database).expanduser())


def get_postgres_checkpointer(settings: Configuration | None = None) -> PostgresCheckpointer:
    """按数据库连接串获取进程级复用的 PostgreSQL checkpointer 管理器。"""
    settings = settings or get_configuration()
    dsn = to_psycopg_dsn(settings.database_url)
    manager = _CHECKPOINTERS.get(dsn)
    if manager is None:
        manager = PostgresCheckpointer(dsn)
        _CHECKPOINTERS[dsn] = manager
    return manager


def get_checkpointer(
    settings: Configuration | None = None,
) -> PostgresCheckpointer | SqliteCheckpointer:
    """按 DATABASE_URL 选择 SQLite 或 PostgreSQL 的短期记忆管理器。"""
    settings = settings or get_configuration()
    if not is_sqlite_url(settings.database_url):
        return get_postgres_checkpointer(settings)
    path = _sqlite_checkpoint_path(settings.database_url)
    manager = _SQLITE_CHECKPOINTERS.get(path)
    if manager is None:
        manager = SqliteCheckpointer(path)
        _SQLITE_CHECKPOINTERS[path] = manager
    return manager


async def setup_checkpoint(settings: Configuration | None = None) -> None:
    """初始化 checkpoint 数据表并立即关闭连接，供 init_db 命令使用。"""
    manager = get_checkpointer(settings)
    await manager.get()
    await manager.close()
