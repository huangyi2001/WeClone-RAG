"""汇总各业务路由。"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import accounts, auth, chat, conversations, feedback, users

__all__ = ["api_router"]

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(chat.router)
api_router.include_router(conversations.router)
api_router.include_router(accounts.router)
api_router.include_router(feedback.router)
