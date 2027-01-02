"""公众号文章服务：维护 articles 表中的文章记录，并提供按标题、公众号查询。"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Configuration, get_configuration
from app.models import Article
from app.utils import JsonlArticle

__all__ = [
    "ACCOUNTS_CACHE_TTL_SECONDS",
    "ArticleIdentities",
    "ArticleService",
    "TITLE_WRAPPERS",
    "invalidate_accounts_cache",
    "normalize_title",
    "parse_published_at",
]

SOURCE_TZ = ZoneInfo("Asia/Shanghai")
TITLE_WRAPPERS = "《》〈〉<>「」『』“”\"'‘’"
ACCOUNTS_CACHE_TTL_SECONDS = 300.0
_accounts_cache: tuple[float, tuple[str, ...]] | None = None


def invalidate_accounts_cache() -> None:
    """清空公众号名称缓存，让下一次查询重新读取文章表。"""
    global _accounts_cache
    _accounts_cache = None


def parse_published_at(value: str) -> datetime | None:
    """把归一化时间 ``YYYY-MM-DD HH:MM`` 解析为带时区的 datetime，空值返回 None。"""
    text = value.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", text):
        return None
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=SOURCE_TZ)


def _published_key(value: datetime | None) -> str:
    """把发布时间转成统一的可比较文本，空值返回空字符串。"""
    if value is None:
        return ""
    if value.tzinfo is not None:
        value = value.astimezone(SOURCE_TZ)
    return value.strftime("%Y-%m-%d %H:%M")


@dataclass(slots=True)
class ArticleIdentities:
    """文章表已有记录的身份键集合，用于入库前一次性预加载并在内存中判重。"""

    md5s: set[str] = field(default_factory=set)
    links: set[str] = field(default_factory=set)
    entries: set[tuple[str, str, str]] = field(default_factory=set)

    def contains(
        self,
        *,
        md5: str = "",
        link: str = "",
        account: str = "",
        title: str = "",
        published_at: datetime | None = None,
    ) -> bool:
        """判断文章表中是否已存在同一篇文章，匹配规则与 find_existing 一致。"""
        if md5 and md5 in self.md5s:
            return True
        if link and link in self.links:
            return True
        if account and title:
            return (account, title, _published_key(published_at)) in self.entries
        return False

    def add(
        self,
        *,
        md5: str = "",
        link: str = "",
        account: str = "",
        title: str = "",
        published_at: datetime | None = None,
    ) -> None:
        """把一篇文章的身份写入集合，空 md5 / link 不参与匹配。"""
        if md5:
            self.md5s.add(md5)
        if link:
            self.links.add(link)
        if account and title:
            self.entries.add((account, title, _published_key(published_at)))


class ArticleService:
    """文章表读写：判重插入、回填 link / md5、按标题与公众号查询。"""

    def __init__(self, *, settings: Configuration | None = None) -> None:
        """读取运行时配置。"""
        self.settings = settings or get_configuration()

    async def load_identities(self, session: AsyncSession) -> ArticleIdentities:
        """一次性读取文章表中与判重相关的列，构建内存身份集合。"""
        stmt = select(
            Article.md5,
            Article.link,
            Article.account,
            Article.title,
            Article.published_at,
        )
        identities = ArticleIdentities()
        for md5, link, account, title, published_at in (await session.execute(stmt)).all():
            identities.add(
                md5=md5 or "",
                link=link or "",
                account=account or "",
                title=title or "",
                published_at=published_at,
            )
        return identities

    async def find_existing(
        self,
        session: AsyncSession,
        *,
        md5: str = "",
        link: str = "",
        account: str = "",
        title: str = "",
        published_at: datetime | None = None,
    ) -> Article | None:
        """按 md5、原文链接或公众号标题发布时间查找已存在的文章。"""
        conditions = []
        if md5:
            conditions.append(Article.md5 == md5)
        if link:
            conditions.append(Article.link == link)
        if account and title:
            identity = [Article.account == account, Article.title == title]
            identity.append(
                Article.published_at.is_(None)
                if published_at is None
                else Article.published_at == published_at
            )
            conditions.append(and_(*identity))
        if not conditions:
            return None
        stmt = select(Article).where(or_(*conditions)).limit(1)
        return (await session.execute(stmt)).scalars().first()

    async def create_if_absent(
        self,
        session: AsyncSession,
        article: JsonlArticle,
        *,
        source: str,
    ) -> bool:
        """文章不存在时插入 articles 表，已存在或唯一键冲突时返回 False。"""
        published_at = parse_published_at(article.time)
        existing = await self.find_existing(
            session,
            md5=article.md5,
            link=article.link,
            account=article.account,
            title=article.title,
            published_at=published_at,
        )
        if existing is not None:
            return False
        session.add(
            Article(
                account=article.account,
                title=article.title,
                author=article.author,
                published_at=published_at,
                content=article.content,
                source=source,
                link=article.link,
                md5=article.md5,
            )
        )
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return False
        return True

    async def list_recent(
        self,
        session: AsyncSession,
        account: str,
        *,
        limit: int = 20,
    ) -> list[Article]:
        """按发布时间倒序返回某个公众号最近的若干篇文章。"""
        stmt = (
            select(Article)
            .where(Article.account == account.strip())
            .order_by(
                Article.published_at.is_(None),
                Article.published_at.desc(),
                Article.created_at.desc(),
            )
            .limit(max(1, limit))
        )
        return list((await session.execute(stmt)).scalars().all())

    async def search(
        self,
        session: AsyncSession,
        *,
        account: str | None = None,
        title: str | None = None,
        limit: int = 50,
    ) -> list[Article]:
        """按公众号精确匹配、标题模糊匹配查询文章，按发布时间倒序返回。"""
        stmt = select(Article)
        if account is not None and account.strip():
            stmt = stmt.where(Article.account == account.strip())
        if title is not None and title.strip():
            stmt = stmt.where(Article.title.ilike(f"%{title.strip()}%"))
        stmt = (
            stmt.order_by(
                Article.published_at.is_(None),
                Article.published_at.desc(),
                Article.created_at.desc(),
            )
            .limit(max(1, limit))
        )
        return list((await session.execute(stmt)).scalars().all())

    async def get_by_title(
        self,
        session: AsyncSession,
        account: str,
        title: str,
    ) -> list[Article]:
        """按标题精确获取指定公众号的完整文章，支持去除书名号与多余空白，按发布时间倒序返回。"""
        name = account.strip()
        target = normalize_title(title)
        if not name or not target:
            return []
        stmt = (
            select(Article)
            .where(Article.account == name, Article.title == target)
            .order_by(
                Article.published_at.is_(None),
                Article.published_at.desc(),
                Article.created_at.desc(),
            )
        )
        return list((await session.execute(stmt)).scalars().all())

    async def count(self, session: AsyncSession, *, account: str | None = None) -> int:
        """统计文章总数，可按公众号过滤。"""
        stmt = select(func.count()).select_from(Article)
        if account is not None and account.strip():
            stmt = stmt.where(Article.account == account.strip())
        return int((await session.execute(stmt)).scalar_one())

    async def list_accounts(self, session: AsyncSession) -> Sequence[str]:
        """返回文章表中出现过的全部公众号名称，结果缓存 5 分钟。"""
        global _accounts_cache
        cached = _accounts_cache
        if cached is not None and time.monotonic() - cached[0] < ACCOUNTS_CACHE_TTL_SECONDS:
            return list(cached[1])
        stmt = select(Article.account).distinct().order_by(Article.account)
        accounts = tuple((await session.execute(stmt)).scalars().all())
        _accounts_cache = (time.monotonic(), accounts)
        return list(accounts)


def normalize_title(title: str) -> str:
    """去掉标题首尾的书名号、引号与多余空白，让模型传入的标题与库内标题对齐。"""
    text = re.sub(r"\s+", " ", title).strip()
    while text and text[0] in TITLE_WRAPPERS:
        text = text[1:].lstrip()
    while text and text[-1] in TITLE_WRAPPERS:
        text = text[:-1].rstrip()
    return text
