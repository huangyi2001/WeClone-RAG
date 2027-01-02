"""异步数据库引擎与会话工厂（SQLAlchemy async）。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import event, inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_configuration

__all__ = ["ensure_tables", "get_engine", "get_session_factory"]


def _prepare_sqlite_path(database_url: str) -> None:
    """为 SQLite 文件数据库提前创建父目录，避免连接时报无法打开文件。"""
    try:
        url = make_url(database_url)
    except Exception:
        return
    if url.get_backend_name() != "sqlite":
        return
    database = url.database
    if not database or database == ":memory:" or database.startswith("file:"):
        return
    Path(database).expanduser().parent.mkdir(parents=True, exist_ok=True)


def _is_file_sqlite(url: URL) -> bool:
    """判断连接串是否指向 SQLite 文件数据库（内存库不适用连接池参数）。"""
    if url.get_backend_name() != "sqlite":
        return False
    database = url.database
    return bool(database) and database != ":memory:" and not database.startswith("file:")


def _enable_sqlite_pragmas(engine: AsyncEngine, busy_timeout_seconds: float) -> None:
    """为 SQLite 文件库连接开启 WAL、忙等待与普通同步模式，提升并发读写稳定性。"""
    busy_ms = int(max(1.0, busy_timeout_seconds) * 1000)

    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
        """新连接建立时设置 SQLite PRAGMA。"""
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(f"PRAGMA busy_timeout={busy_ms}")
            cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()


@lru_cache(maxsize=1)
def get_engine() -> AsyncEngine:
    """创建并缓存进程级异步数据库引擎，按配置设置连接池与 SQLite 并发参数。"""
    settings = get_configuration()
    _prepare_sqlite_path(settings.database_url)
    url = make_url(settings.database_url)
    options: dict[str, Any] = {"echo": False, "pool_pre_ping": True}
    if _is_file_sqlite(url) or url.get_backend_name() != "sqlite":
        options.update(
            pool_size=max(1, settings.db_pool_size),
            max_overflow=max(0, settings.db_max_overflow),
            pool_timeout=max(1.0, settings.db_pool_timeout),
            pool_recycle=max(0, settings.db_pool_recycle),
        )
    if url.get_backend_name() == "sqlite":
        options["connect_args"] = {"timeout": max(1.0, settings.sqlite_busy_timeout_seconds)}
    engine = create_async_engine(settings.database_url, **options)
    if _is_file_sqlite(url):
        _enable_sqlite_pragmas(engine, settings.sqlite_busy_timeout_seconds)
    return engine


@lru_cache(maxsize=1)
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """创建并缓存异步会话工厂。"""
    return async_sessionmaker(get_engine(), expire_on_commit=False, class_=AsyncSession)


def _ensure_article_metadata_columns(connection: object) -> None:
    """为已存在的 articles 表补充 link / md5 列与 md5 索引。"""
    inspector = inspect(connection)
    if "articles" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("articles")}
    if "link" not in columns:
        connection.execute(text("ALTER TABLE articles ADD COLUMN link VARCHAR(1024) NOT NULL DEFAULT ''"))
    if "md5" not in columns:
        connection.execute(text("ALTER TABLE articles ADD COLUMN md5 VARCHAR(64) NOT NULL DEFAULT ''"))
    indexes = {index["name"] for index in inspector.get_indexes("articles")}
    if "ix_articles_md5" not in indexes:
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_articles_md5 ON articles (md5)"))


async def ensure_tables() -> None:
    """创建所有 ORM 数据表，并为旧 articles 表补 link / md5 列。"""
    from app.models import Base

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_ensure_article_metadata_columns)
