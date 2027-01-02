"""create_user CLI 测试：临时 SQLite 文件 + Typer CliRunner。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from app.cli import cli
from app.config import get_configuration
from app.core import security
from app.core.db import ensure_tables, get_engine, get_session_factory
from app.models import Article, BloggerStyle, User
from app.services.article_service import ArticleService, invalidate_accounts_cache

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

def test_help_lists_merged_ingest() -> None:
    """校验 help 只列出合并后的 ingest，不再有旧的 ingest_articles 与回填命令。"""
    result = runner.invoke(cli, ["help"])
    print(result.output)
    assert result.exit_code == 0
    assert "ingest" in result.output
    assert "generate_style" in result.output
    assert "ingest_articles" not in result.output
    assert "backfill_metadata" not in result.output


def test_list_accounts_cached_for_five_minutes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """校验公众号列表命中缓存，新增文章后仍返回旧结果，清缓存后才更新。"""
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'accounts.db'}")
    _reset_caches()
    invalidate_accounts_cache()
    try:
        async def _flow() -> None:
            """写入公众号 A 后连续查询，再新增 B 验证缓存与失效。"""
            await ensure_tables()
            published = datetime(2024, 1, 1, 8, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

            async def _add(account: str) -> None:
                """插入一篇指定公众号的文章。"""
                async with get_session_factory()() as session:
                    session.add(
                        Article(
                            account=account,
                            title=f"{account} 的文章",
                            content="正文",
                            published_at=published,
                        )
                    )
                    await session.commit()

            service = ArticleService()
            await _add("A")
            async with get_session_factory()() as session:
                assert list(await service.list_accounts(session)) == ["A"]
            await _add("B")
            async with get_session_factory()() as session:
                assert list(await service.list_accounts(session)) == ["A"]
                invalidate_accounts_cache()
                assert list(await service.list_accounts(session)) == ["A", "B"]

        asyncio.run(_flow())
    finally:
        invalidate_accounts_cache()
        _reset_caches()


def test_generate_style_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验 generate_style 只为缺失提示词的公众号生成，且单个失败不阻断其它账号。"""
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'style.db'}")
    _reset_caches()
    invalidate_accounts_cache()
    generated: list[str] = []

    class FakeStyleService:
        """替身：记录调用账号，对名称为「坏账号」时抛错，其余写入 BloggerStyle。"""

        def __init__(self, **_: object) -> None:
            """忽略构造参数。"""

        async def get_or_generate(self, account: str, **_: object) -> SimpleNamespace:
            """模拟生成：坏账号抛错，其它账号写入一条风格记录。"""
            if account == "坏账号":
                raise RuntimeError("模型不可用")
            generated.append(account)
            async with get_session_factory()() as session:
                session.add(
                    BloggerStyle(
                        account=account,
                        prompt="提示词",
                        score=90,
                        score_reason="不错",
                        article_count=1,
                        model="fake",
                    )
                )
                await session.commit()
            return SimpleNamespace(score=90, article_count=1)

    monkeypatch.setattr("app.cli.generate_style.StyleService", FakeStyleService)
    try:
        async def _seed() -> None:
            """插入三个公众号的文章，并为其中一个预置已有风格记录。"""
            await ensure_tables()
            published = datetime(2024, 1, 1, 8, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
            async with get_session_factory()() as session:
                for account in ("正常账号", "坏账号", "已有账号"):
                    session.add(
                        Article(
                            account=account,
                            title=f"{account} 的文章",
                            content="正文",
                            published_at=published,
                        )
                    )
                session.add(
                    BloggerStyle(
                        account="已有账号",
                        prompt="已有提示词",
                        score=80,
                        score_reason="",
                        article_count=1,
                        model="fake",
                    )
                )
                await session.commit()

        asyncio.run(_seed())
        result = runner.invoke(cli, ["generate_style"])
        print("generate_style 输出:", result.output)
        assert result.exit_code == 1
        assert "正常账号: 已生成" in result.output
        assert "已有账号" not in result.output
        assert generated == ["正常账号"]
        assert "完成：生成 1 个，失败 1 个" in result.output

        filtered = runner.invoke(cli, ["generate_style"])
        print("重跑输出:", filtered.output)
        assert filtered.exit_code == 1
        assert "坏账号: 生成失败" in filtered.output
    finally:
        invalidate_accounts_cache()
        _reset_caches()

