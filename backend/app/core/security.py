"""密码哈希与 JWT 签发校验。

access / refresh 均为 HS256 JWT，payload 含 sub（用户 ID）、jti、type、iat、exp。
refresh token 的 jti 会落到 refresh_tokens 表，用于轮换与登出吊销。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import bcrypt
import jwt

from app.config import Configuration, get_configuration
from app.core.exceptions import UnauthorizedError

__all__ = [
    "RefreshTokenIssue",
    "TokenPayload",
    "create_access_token",
    "create_refresh_token",
    "decode_token",
    "hash_password",
    "verify_password",
]

TokenType = Literal["access", "refresh"]


@dataclass(frozen=True, slots=True)
class RefreshTokenIssue:
    token: str
    jti: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class TokenPayload:
    user_id: uuid.UUID
    jti: str
    type: TokenType
    expires_at: datetime


def hash_password(password: str) -> str:
    """用 bcrypt 生成密码哈希。"""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed_password: str) -> bool:
    """校验明文密码与 bcrypt 哈希是否匹配。"""
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed_password.encode("utf-8"))
    except ValueError:
        return False


def _jwt_secret(settings: Configuration) -> str:
    """取出 JWT 密钥，未配置时抛 RuntimeError。"""
    secret = settings.jwt_secret_key.get_secret_value()
    if not secret:
        raise RuntimeError("JWT_SECRET_KEY 未配置，请在 .env 中设置")
    return secret


def _encode(
    user_id: uuid.UUID,
    token_type: TokenType,
    jti: str,
    expires_at: datetime,
    settings: Configuration,
) -> str:
    """把用户 ID、令牌类型、jti 与过期时间编码成 JWT。"""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "jti": jti,
        "type": token_type,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return jwt.encode(payload, _jwt_secret(settings), algorithm=settings.jwt_algorithm)


def create_access_token(user_id: uuid.UUID, *, settings: Configuration | None = None) -> str:
    """为指定用户签发短期 access token。"""
    settings = settings or get_configuration()
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_expire_minutes)
    return _encode(user_id, "access", uuid.uuid4().hex, expires_at, settings)


def create_refresh_token(user_id: uuid.UUID, *, settings: Configuration | None = None) -> RefreshTokenIssue:
    """为指定用户签发 refresh token，并返回其 jti 与过期时间。"""
    settings = settings or get_configuration()
    jti = uuid.uuid4().hex
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days)
    token = _encode(user_id, "refresh", jti, expires_at, settings)
    return RefreshTokenIssue(token=token, jti=jti, expires_at=expires_at)


def decode_token(
    token: str,
    *,
    expected_type: TokenType | None = None,
    verify_expiration: bool = True,
    settings: Configuration | None = None,
) -> TokenPayload:
    """解码并校验 JWT，失败或类型不符时抛 UnauthorizedError。"""
    settings = settings or get_configuration()
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            _jwt_secret(settings),
            algorithms=[settings.jwt_algorithm],
            options={"verify_exp": verify_expiration},
        )
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("令牌已过期", code="token_expired") from exc
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError("无效的令牌", code="invalid_token") from exc

    token_type = payload.get("type")
    if token_type not in ("access", "refresh"):
        raise UnauthorizedError("无效的令牌", code="invalid_token")
    if expected_type is not None and token_type != expected_type:
        raise UnauthorizedError("令牌类型不正确", code="invalid_token_type")

    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        raise UnauthorizedError("无效的令牌", code="invalid_token")
    try:
        user_id = uuid.UUID(str(payload["sub"]))
        expires_at = datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc)
    except (KeyError, TypeError, ValueError) as exc:
        raise UnauthorizedError("无效的令牌", code="invalid_token") from exc
    return TokenPayload(user_id=user_id, jti=jti, type=token_type, expires_at=expires_at)
