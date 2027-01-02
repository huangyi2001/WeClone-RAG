"""异步数据库引擎与会话工厂（SQLAlchemy async）。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from sqlalchemy.engine import make_url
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


@lru_cache(maxsize=1)
def get_engine() -> AsyncEngine:
    """创建并缓存进程级异步数据库引擎。"""
    settings = get_configuration()
    _prepare_sqlite_path(settings.database_url)
    return create_async_engine(settings.database_url, echo=False, pool_pre_ping=True)


@lru_cache(maxsize=1)
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """创建并缓存异步会话工厂。"""
    return async_sessionmaker(get_engine(), expire_on_commit=False, class_=AsyncSession)


async def ensure_tables() -> None:
    """创建所有 ORM 数据表，已存在的表会跳过。"""
    from app.models import Base

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
