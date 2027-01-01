"""注册、登录、刷新、登出的请求与响应模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, EmailStr, Field

__all__ = [
    "LoginRequest",
    "LogoutRequest",
    "RefreshRequest",
    "RegisterRequest",
    "TokenResponse",
]


class RegisterRequest(BaseModel):
    username: str = Field(
        min_length=2,
        max_length=32,
        pattern=r"^[A-Za-z0-9_]+$",
        description="2-32 位字母、数字或下划线",
    )
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)
    nickname: str | None = Field(default=None, max_length=64)


class LoginRequest(BaseModel):
    """登录请求：account 为用户名或邮箱；device_id 用于按设备自动创建或复用虚拟账号。"""

    account: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="用户名或邮箱，设备登录时可不传",
    )
    password: str | None = Field(default=None, max_length=72, description="密码，不传则免密登录")
    device_id: str | None = Field(
        default=None,
        min_length=8,
        max_length=64,
        description="前端生成的设备识别 ID，首次出现时自动创建绑定该设备的虚拟账号",
    )


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class TokenResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="access_token 有效期，单位秒")
