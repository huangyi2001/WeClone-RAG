"""配置解析测试：SQLite 相对路径按项目根目录解析。"""

from __future__ import annotations

from sqlalchemy.engine import make_url

from app.config import PROJECT_ROOT, Configuration


def test_relative_sqlite_database_url_resolves_project_root() -> None:
    """校验相对 SQLite 路径按项目根目录补全，绝对路径、内存库与 PostgreSQL 保持不变。"""
    settings = Configuration(database_url="sqlite+aiosqlite:///data/db/weclone_rag.db")
    resolved = make_url(settings.database_url)
    assert resolved.database == str(PROJECT_ROOT / "data/db/weclone_rag.db")
    assert make_url(settings.database_url).drivername == "sqlite+aiosqlite"

    absolute = "sqlite+aiosqlite:////tmp/weclone/test.db"
    assert Configuration(database_url=absolute).database_url == absolute

    memory = "sqlite+aiosqlite:///:memory:"
    assert Configuration(database_url=memory).database_url == memory

    postgres = "postgresql+asyncpg://user:pass@localhost:5432/db"
    assert Configuration(database_url=postgres).database_url == postgres
