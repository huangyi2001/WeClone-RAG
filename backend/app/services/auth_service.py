"""用户注册、登录、刷新、登出。

refresh token 采用轮换机制：每次刷新都吊销旧 jti 并签发新的一对 token。
用户与 refresh token 的查询直接在本模块用 SQLAlchemy 完成，不再设独立的 repositories 层。
"""

from __future__ import annotations

import secrets
from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_configuration
from app.core import security
from app.core.exceptions import BadRequestError, ConflictError, ForbiddenError, UnauthorizedError
from app.models import RefreshToken, User
from app.schemas.auth import TokenResponse

__all__ = ["login", "logout", "refresh_tokens", "register_user"]

MAX_USERNAME_LENGTH = 32
MAX_DEVICE_ID_LENGTH = 64


async def _get_user_by_username(session: AsyncSession, username: str) -> User | None:
    """按用户名查询用户。"""
    result = await session.execute(select(User).where(User.username == username))
    return result.scalar_one_or_none()


async def _get_user_by_email(session: AsyncSession, email: str) -> User | None:
    """按邮箱查询用户，邮箱统一转小写比对。"""
    result = await session.execute(select(User).where(User.email == email.lower()))
    return result.scalar_one_or_none()


async def _get_user_by_account(session: AsyncSession, account: str) -> User | None:
    """按用户名或邮箱查询用户，供登录使用。"""
    result = await session.execute(
        select(User).where(or_(User.username == account, User.email == account.lower()))
    )
    return result.scalar_one_or_none()


def _is_device_login(account: str | None, device_id: str | None) -> bool:
    """判断本次登录是否走设备绑定流程：仅传 device_id、未提供账号时启用。"""
    return bool(device_id and device_id.strip()) and not (account and account.strip())


async def _generate_guest_username(session: AsyncSession) -> str:
    """生成未被占用的虚拟用户名 guest_ 加随机十六进制串。"""
    for _ in range(10):
        candidate = f"guest_{secrets.token_hex(4)}"
        if await _get_user_by_username(session, candidate) is None:
            return candidate
    return f"guest_{secrets.token_hex(8)}"


async def _get_or_create_device_user(session: AsyncSession, device_id: str) -> User:
    """按设备识别 ID 查找已绑定的虚拟用户，不存在则新建并绑定该设备。"""
    device = device_id.strip()
    result = await session.execute(select(User).where(User.device_id == device))
    user = result.scalar_one_or_none()
    if user is not None:
        return user

    user = User(
        username=await _generate_guest_username(session),
        email=None,
        device_id=device,
        hashed_password=security.hash_password(secrets.token_urlsafe(24)),
        nickname=None,
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        concurrent = (
            await session.execute(select(User).where(User.device_id == device))
        ).scalar_one_or_none()
        if concurrent is None:
            raise
        return concurrent
    return user


async def _issue_login_tokens(session: AsyncSession, user: User) -> TokenResponse:
    """校验账号可用后签发令牌并刷新最近登录时间。"""
    if not user.is_active:
        raise ForbiddenError("账号已被禁用", code="user_disabled")
    tokens = await _issue_tokens(session, user)
    user.last_login_at = datetime.now(timezone.utc)
    await session.commit()
    return tokens


async def _get_refresh_token_by_jti(session: AsyncSession, jti: str) -> RefreshToken | None:
    """按 jti 查询 refresh token 记录。"""
    result = await session.execute(select(RefreshToken).where(RefreshToken.jti == jti))
    return result.scalar_one_or_none()


async def _issue_tokens(session: AsyncSession, user: User) -> TokenResponse:
    """签发 access / refresh 令牌，并把 refresh 的 jti 写入会话。"""
    settings = get_configuration()
    access_token = security.create_access_token(user.id)
    refresh_issue = security.create_refresh_token(user.id)
    session.add(
        RefreshToken(
            jti=refresh_issue.jti,
            user_id=user.id,
            expires_at=refresh_issue.expires_at,
        )
    )
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_issue.token,
        expires_in=settings.access_token_expire_minutes * 60,
    )


async def register_user(
    session: AsyncSession,
    *,
    username: str,
    email: str | None = None,
    password: str,
    nickname: str | None = None,
    is_superuser: bool = False,
) -> User:
    """注册新用户，用户名或邮箱重复时抛 ConflictError；email 可省略。"""
    username = username.strip()
    email = email.strip().lower() if email else None
    if await _get_user_by_username(session, username) is not None:
        raise ConflictError("用户名已被占用", code="username_exists")
    if email and await _get_user_by_email(session, email) is not None:
        raise ConflictError("邮箱已被注册", code="email_exists")

    user = User(
        username=username,
        email=email,
        hashed_password=security.hash_password(password),
        nickname=nickname.strip() if nickname else None,
        is_superuser=is_superuser,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def login(
    session: AsyncSession,
    *,
    account: str | None = None,
    password: str | None = None,
    device_id: str | None = None,
) -> TokenResponse:
    """登录并签发令牌：传 device_id 时自动创建或复用设备虚拟账号，否则按账号免密或密码登录。"""
    if _is_device_login(account, device_id):
        device = device_id.strip() if device_id else ""
        if len(device) > MAX_DEVICE_ID_LENGTH:
            raise BadRequestError(
                f"设备标识长度不能超过 {MAX_DEVICE_ID_LENGTH} 个字符",
                code="device_id_too_long",
            )
        user = await _get_or_create_device_user(session, device)
        return await _issue_login_tokens(session, user)

    username = (account or "").strip()
    if not username:
        raise BadRequestError("用户名不能为空", code="username_required")
    if len(username) > MAX_USERNAME_LENGTH:
        raise BadRequestError(
            f"用户名长度不能超过 {MAX_USERNAME_LENGTH} 个字符",
            code="username_too_long",
        )

    user = await _get_user_by_account(session, username)
    if password:
        if user is None or not security.verify_password(password, user.hashed_password):
            raise UnauthorizedError("账号或密码错误", code="invalid_credentials")
    elif user is None:
        user = User(
            username=username,
            email=None,
            hashed_password=security.hash_password(secrets.token_urlsafe(24)),
            nickname=None,
        )
        session.add(user)
        await session.flush()
    return await _issue_login_tokens(session, user)


async def refresh_tokens(session: AsyncSession, *, refresh_token: str) -> TokenResponse:
    """校验 refresh token，吊销旧记录并轮换签发新令牌对。"""
    payload = security.decode_token(refresh_token, expected_type="refresh")
    record = await _get_refresh_token_by_jti(session, payload.jti)
    if record is None or record.revoked_at is not None or record.user_id != payload.user_id:
        raise UnauthorizedError("刷新令牌已失效", code="invalid_refresh_token")

    user = await session.get(User, payload.user_id)
    if user is None:
        raise UnauthorizedError("用户不存在", code="user_not_found")
    if not user.is_active:
        raise ForbiddenError("账号已被禁用", code="user_disabled")

    record.revoked_at = datetime.now(timezone.utc)
    tokens = await _issue_tokens(session, user)
    await session.commit()
    return tokens


async def logout(session: AsyncSession, *, refresh_token: str) -> None:
    """吊销 refresh token；无效或已吊销的令牌静默忽略。"""
    try:
        payload = security.decode_token(
            refresh_token, expected_type="refresh", verify_expiration=False
        )
    except UnauthorizedError:
        return

    record = await _get_refresh_token_by_jti(session, payload.jti)
    if record is None or record.revoked_at is not None:
        return
    record.revoked_at = datetime.now(timezone.utc)
    await session.commit()
