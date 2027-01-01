"""create_user 命令：创建一个可登录的用户（邮箱可省略）。

用法::

    python3 -m app.cli create_user alice
    python3 -m app.cli create_user alice --password secret123 --nickname 爱丽丝
    python3 -m app.cli create_user alice --email alice@example.com --password secret123
    python3 -m app.cli create_user admin --email admin@example.com --superuser
"""

from __future__ import annotations

import asyncio

import typer
from pydantic import BaseModel, EmailStr, Field, ValidationError

from app.cli import cli
from app.core.db import ensure_tables, get_session_factory
from app.models import User
from app.services.auth_service import register_user

FIELD_HINTS = {
    "username": "用户名需为 2-32 位字母、数字或下划线",
    "email": "邮箱格式不正确",
    "password": "密码长度需为 8-72 位",
    "nickname": "昵称不能超过 64 位",
}


class CreateUserForm(BaseModel):
    """创建用户命令的字段校验模型：email 可省略，其余规则与注册接口一致。"""

    username: str = Field(min_length=2, max_length=32, pattern=r"^[A-Za-z0-9_]+$")
    email: EmailStr | None = None
    password: str = Field(min_length=8, max_length=72)
    nickname: str | None = Field(default=None, max_length=64)


def _validation_message(exc: ValidationError) -> str:
    """把 Pydantic 字段校验错误转成中文提示。"""
    error = exc.errors()[0]
    field = str(error["loc"][0]) if error.get("loc") else ""
    return FIELD_HINTS.get(field, str(error.get("msg", "参数不合法")))


async def _create(
    username: str,
    email: str | None,
    password: str,
    nickname: str | None,
    is_superuser: bool,
) -> User:
    """按注册接口同样的规则校验字段、确保表存在并创建用户。"""
    payload = CreateUserForm(
        username=username,
        email=(email or "").strip() or None,
        password=password,
        nickname=nickname,
    )
    await ensure_tables()
    async with get_session_factory()() as session:
        return await register_user(
            session,
            username=payload.username,
            email=payload.email,
            password=payload.password,
            nickname=payload.nickname,
            is_superuser=is_superuser,
        )


@cli.command("create_user")
def create_user(
    username: str = typer.Argument(..., help="登录用户名，2-32 位字母、数字或下划线"),
    email: str | None = typer.Option(None, "--email", "-e", help="邮箱，可省略"),
    password: str | None = typer.Option(
        None, "--password", "-p", help="密码，8-72 位；不传则交互输入"
    ),
    nickname: str | None = typer.Option(None, "--nickname", "-n", help="昵称，最多 64 位"),
    superuser: bool = typer.Option(False, "--superuser", help="创建为超级管理员"),
) -> None:
    """创建一个可登录的用户（邮箱可省略；用户名或邮箱重复时报错）。"""
    if password is None:
        password = typer.prompt("密码", hide_input=True, confirmation_prompt=True)
    try:
        user = asyncio.run(_create(username, email, password, nickname, superuser))
    except ValidationError as exc:
        typer.echo(f"创建用户失败: {_validation_message(exc)}", err=True)
        raise typer.Exit(code=1) from exc
    except Exception as exc:
        typer.echo(f"创建用户失败: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"用户已创建: {user.username} ({user.id})")
    role = "是" if user.is_superuser else "否"
    typer.echo(f"邮箱: {user.email or '-'} | 昵称: {user.nickname or '-'} | 超级管理员: {role}")
