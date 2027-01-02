"""数据库引擎配置测试：SQLite 文件库开启 WAL 与忙等待并应用连接池参数。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import text

from app.config import get_configuration
from app.core.db import get_engine, get_session_factory


def _reset_engine_caches() -> None:
    """清空配置与数据库引擎缓存，让测试使用当前环境变量。"""
    get_configuration.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()


def test_sqlite_file_engine_pragmas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验 SQLite 文件库连接启用了 WAL 与忙等待超时。"""
    db_path = tmp_path / "pragma.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setenv("SQLITE_BUSY_TIMEOUT_SECONDS", "12")
    _reset_engine_caches()

    async def _flow() -> tuple[str, int]:
        """查询当前 SQLite 连接的日志模式与忙等待配置。"""
        engine = get_engine()
        async with engine.connect() as conn:
            journal = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()
            busy = int((await conn.execute(text("PRAGMA busy_timeout"))).scalar_one())
        await engine.dispose()
        return str(journal), busy

    try:
        journal, busy = asyncio.run(_flow())
        assert journal.lower() == "wal"
        assert busy == 12000
    finally:
        _reset_engine_caches()
