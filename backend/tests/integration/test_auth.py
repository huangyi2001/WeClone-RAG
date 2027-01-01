"""用户注册、登录、刷新、登出全流程集成测试（SQLite 内存库 + httpx ASGITransport）。"""

from __future__ import annotations

import asyncio

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.dependencies import get_db
from app.main import app
from app.models import Base, RefreshToken, User

PASSWORD = "secret123"
REGISTER = {"username": "alice", "email": "Alice@Example.com", "password": PASSWORD, "nickname": "小艾"}


async def _flow() -> None:
    """在内存 SQLite 上跑通注册、登录、鉴权、刷新轮换与登出。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():
        """用测试会话工厂替换接口层 get_db 依赖。"""
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/api/v1/auth/register", json=REGISTER)
            assert resp.status_code == 201
            body = resp.json()
            assert body["username"] == "alice"
            assert body["email"] == "alice@example.com"
            assert "hashed_password" not in body

            resp = await client.post("/api/v1/auth/register", json={**REGISTER, "email": "b@example.com"})
            assert resp.status_code == 409 and resp.json()["code"] == "username_exists"

            resp = await client.post("/api/v1/auth/register", json={**REGISTER, "username": "bob"})
            assert resp.status_code == 409 and resp.json()["code"] == "email_exists"

            resp = await client.post("/api/v1/auth/register", json={"username": "x", "email": "bad", "password": "123"})
            assert resp.status_code == 422

            resp = await client.post("/api/v1/auth/login", json={"account": "alice", "password": "wrong-pass"})
            assert resp.status_code == 401 and resp.json()["code"] == "invalid_credentials"

            resp = await client.post("/api/v1/auth/login", json={"account": "ALICE@example.com", "password": PASSWORD})
            assert resp.status_code == 200
            tokens = resp.json()
            access, refresh = tokens["access_token"], tokens["refresh_token"]
            assert tokens["token_type"] == "bearer" and tokens["expires_in"] == 1800

            resp = await client.get("/api/v1/users/me")
            assert resp.status_code == 401 and resp.json()["code"] == "not_authenticated"

            resp = await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {access}"})
            assert resp.status_code == 200 and resp.json()["username"] == "alice"

            resp = await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {refresh}"})
            assert resp.status_code == 401 and resp.json()["code"] == "invalid_token_type"

            resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
            assert resp.status_code == 200
            rotated = resp.json()
            assert rotated["refresh_token"] != refresh

            resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
            assert resp.status_code == 401 and resp.json()["code"] == "invalid_refresh_token"

            resp = await client.get(
                "/api/v1/users/me", headers={"Authorization": f"Bearer {rotated['access_token']}"}
            )
            assert resp.status_code == 200

            resp = await client.post("/api/v1/auth/logout", json={"refresh_token": rotated["refresh_token"]})
            assert resp.status_code == 204

            resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": rotated["refresh_token"]})
            assert resp.status_code == 401 and resp.json()["code"] == "invalid_refresh_token"

        async with factory() as session:
            user = (await session.execute(select(User))).scalar_one()
            assert user.email == "alice@example.com"
            assert PASSWORD not in user.hashed_password
            assert user.last_login_at is not None
            records = (await session.execute(select(RefreshToken))).scalars().all()
            assert len(records) == 2 and all(record.revoked_at is not None for record in records)
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


def test_auth_flow() -> None:
    """pytest 入口，执行完整鉴权流程。"""
    asyncio.run(_flow())


async def _passwordless_flow() -> None:
    """校验免密登录：仅用户名自动创建用户（随机密码）、已有用户免密通过、密码错误仍拒绝。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():
        """用测试会话工厂替换接口层 get_db 依赖。"""
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = await client.post("/api/v1/auth/login", json={"account": "新朋友"})
            assert first.status_code == 200, first.text
            tokens = first.json()
            headers = {"Authorization": f"Bearer {tokens['access_token']}"}
            me = await client.get("/api/v1/users/me", headers=headers)
            assert me.status_code == 200 and me.json()["username"] == "新朋友"
            user_id = me.json()["id"]

            again = await client.post("/api/v1/auth/login", json={"account": "新朋友"})
            assert again.status_code == 200
            headers = {"Authorization": f"Bearer {again.json()['access_token']}"}
            me_again = await client.get("/api/v1/users/me", headers=headers)
            assert me_again.json()["id"] == user_id

            await client.post(
                "/api/v1/auth/register",
                json={"username": "alice", "email": "alice@example.com", "password": PASSWORD},
            )
            old = await client.post("/api/v1/auth/login", json={"account": "alice"})
            assert old.status_code == 200
            wrong = await client.post(
                "/api/v1/auth/login", json={"account": "alice", "password": "wrong-pass"}
            )
            assert wrong.status_code == 401 and wrong.json()["code"] == "invalid_credentials"

            too_long = await client.post("/api/v1/auth/login", json={"account": "x" * 33})
            assert too_long.status_code == 400 and too_long.json()["code"] == "username_too_long"
            empty = await client.post("/api/v1/auth/login", json={"account": ""})
            assert empty.status_code == 422

        async with factory() as session:
            guest = (
                await session.execute(select(User).where(User.username == "新朋友"))
            ).scalar_one()
            assert guest.email is None
            assert guest.hashed_password.startswith("$2")
            assert PASSWORD not in guest.hashed_password
            assert guest.last_login_at is not None
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


def test_passwordless_login() -> None:
    """pytest 入口，执行免密登录流程。"""
    asyncio.run(_passwordless_flow())


async def _device_login_flow() -> None:
    """校验设备登录：首次自动创建虚拟账号、同设备复用、不同设备隔离与参数校验。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():
        """用测试会话工厂替换接口层 get_db 依赖。"""
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            device_id = "8f14e45f-ceea-467a-9c1d-2b3c4d5e6f70"
            first = await client.post("/api/v1/auth/login", json={"device_id": device_id})
            assert first.status_code == 200, first.text
            headers = {"Authorization": f"Bearer {first.json()['access_token']}"}
            me = await client.get("/api/v1/users/me", headers=headers)
            assert me.status_code == 200
            profile = me.json()
            assert profile["username"].startswith("guest_")
            assert len(profile["username"]) <= 32
            assert profile["email"] is None
            assert "device_id" not in profile
            user_id = profile["id"]

            again = await client.post("/api/v1/auth/login", json={"device_id": device_id})
            assert again.status_code == 200
            headers = {"Authorization": f"Bearer {again.json()['access_token']}"}
            me_again = await client.get("/api/v1/users/me", headers=headers)
            assert me_again.json()["id"] == user_id
            assert me_again.json()["username"] == profile["username"]

            other = await client.post(
                "/api/v1/auth/login", json={"device_id": "11111111-2222-4333-8444-555555555555"}
            )
            assert other.status_code == 200
            other_headers = {"Authorization": f"Bearer {other.json()['access_token']}"}
            other_me = await client.get("/api/v1/users/me", headers=other_headers)
            assert other_me.json()["id"] != user_id
            assert other_me.json()["username"] != profile["username"]

            too_short = await client.post("/api/v1/auth/login", json={"device_id": "short"})
            assert too_short.status_code == 422
            neither = await client.post("/api/v1/auth/login", json={})
            assert neither.status_code == 400 and neither.json()["code"] == "username_required"

            named = await client.post(
                "/api/v1/auth/login", json={"account": "named-user", "device_id": device_id}
            )
            assert named.status_code == 200
            named_headers = {"Authorization": f"Bearer {named.json()['access_token']}"}
            named_me = await client.get("/api/v1/users/me", headers=named_headers)
            assert named_me.json()["username"] == "named-user"

        async with factory() as session:
            guest = (
                await session.execute(select(User).where(User.device_id == device_id))
            ).scalar_one()
            assert guest.username == profile["username"]
            assert guest.email is None
            assert guest.hashed_password.startswith("$2")
            assert guest.last_login_at is not None
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


def test_device_login() -> None:
    """pytest 入口，执行设备绑定虚拟账号登录流程。"""
    asyncio.run(_device_login_flow())
