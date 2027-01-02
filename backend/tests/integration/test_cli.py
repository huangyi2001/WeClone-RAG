"""create_user CLI 测试：临时 SQLite 文件 + Typer CliRunner。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from app.cli import cli
from app.config import get_configuration
from app.core import security
from app.core.db import get_engine, get_session_factory
from app.models import User

runner = CliRunner()


def _reset_caches() -> None:
    """清空配置与数据库引擎缓存，让 CLI 使用当前环境变量与数据库。"""
    get_configuration.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()


def test_create_user_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验 create_user 创建普通用户与管理员、重复用户名报错、字段校验与密码加密存储。"""
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'cli.db'}")
    _reset_caches()
    try:
        result = runner.invoke(
            cli,
            [
                "create_user",
                "alice",
                "--email",
                "Alice@Example.com",
                "--password",
                "secret123",
                "--nickname",
                "爱丽丝",
            ],
        )
        print("创建用户输出:", result.output.strip())
        assert result.exit_code == 0, result.output
        assert "用户已创建: alice" in result.output
        assert "邮箱: alice@example.com" in result.output
        assert "昵称: 爱丽丝" in result.output
        assert "超级管理员: 否" in result.output

        admin = runner.invoke(
            cli,
            [
                "create_user",
                "admin",
                "--email",
                "admin@example.com",
                "--password",
                "secret123",
                "--superuser",
            ],
        )
        assert admin.exit_code == 0, admin.output
        assert "超级管理员: 是" in admin.output

        prompt = runner.invoke(
            cli,
            ["create_user", "bob", "--email", "bob@example.com"],
            input="secret456\nsecret456\n",
        )
        print("交互密码输出:", prompt.output.strip().splitlines()[-1])
        assert prompt.exit_code == 0, prompt.output
        assert "用户已创建: bob" in prompt.output

        no_email = runner.invoke(
            cli,
            ["create_user", "carol", "--password", "secret789"],
        )
        print("无邮箱用户输出:", no_email.output.strip())
        assert no_email.exit_code == 0, no_email.output
        assert "用户已创建: carol" in no_email.output
        assert "邮箱: -" in no_email.output

        duplicate = runner.invoke(
            cli,
            ["create_user", "alice", "--email", "other@example.com", "--password", "secret123"],
        )
        print("重复用户输出:", duplicate.output.strip())
        assert duplicate.exit_code == 1
        assert "用户名已被占用" in duplicate.output

        invalid = runner.invoke(
            cli,
            ["create_user", "x", "--email", "bad", "--password", "123"],
        )
        print("校验失败输出:", invalid.output.strip())
        assert invalid.exit_code == 1
        assert "用户名需为 2-32 位字母、数字或下划线" in invalid.output

        bad_email = runner.invoke(
            cli,
            ["create_user", "dave", "--email", "not-an-email", "--password", "secret123"],
        )
        print("邮箱格式错误输出:", bad_email.output.strip())
        assert bad_email.exit_code == 1
        assert "邮箱格式不正确" in bad_email.output

        async def _verify() -> list[User]:
            """查询已创建用户的用户名、邮箱、昵称与角色字段。"""
            async with get_session_factory()() as session:
                rows = await session.execute(select(User).order_by(User.username))
                return list(rows.scalars().all())

        users = asyncio.run(_verify())
        assert [user.username for user in users] == ["admin", "alice", "bob", "carol"]
        by_name = {user.username: user for user in users}
        assert security.verify_password("secret123", by_name["alice"].hashed_password)
        assert "secret123" not in by_name["alice"].hashed_password
        assert by_name["alice"].nickname == "爱丽丝"
        assert by_name["alice"].is_superuser is False
        assert by_name["alice"].is_active is True
        assert by_name["admin"].is_superuser is True
        assert security.verify_password("secret456", by_name["bob"].hashed_password)
        assert by_name["carol"].email is None
        assert security.verify_password("secret789", by_name["carol"].hashed_password)
    finally:
        _reset_caches()

def test_help_lists_merged_ingest_and_backfill() -> None:
    """校验 help 列出合并后的 ingest 与回填命令，不再有旧 ingest_articles。"""
    result = runner.invoke(cli, ["help"])
    print(result.output)
    assert result.exit_code == 0
    assert "ingest" in result.output
    assert "ingest_articles" not in result.output
    assert "backfill_metadata" in result.output

