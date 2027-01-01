"""公众号文章服务：从 Markdown 导入完整文章到 articles 表，并提供查询。

支持单文件与目录批量导入（目录模式成功后移动到 success 目录，失败留在原地），
以及按公众号查询最近文章、按公众号与标题检索。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Configuration, get_configuration
from app.core.db import get_session_factory
from app.models import Article
from app.utils import MarkdownChunker, iter_markdown_files, move_to_success, resolve_success_dir

__all__ = [
    "ArticleDirectoryResult",
    "ArticleImportResult",
    "ArticleService",
    "SUCCESS_DIR_NAME",
    "parse_published_at",
]

SOURCE_TZ = ZoneInfo("Asia/Shanghai")
SUCCESS_DIR_NAME = "success_articles"

FileStartCallback = Callable[[Path, int, int], None]


@dataclass(frozen=True, slots=True)
class ArticleImportResult:
    """单个 Markdown 文件导入文章表的结果统计。"""

    source: str
    parsed: int
    inserted: int
    updated: int
    removed: int
    total: int


@dataclass(frozen=True, slots=True)
class ArticleDirectoryResult:
    """目录批量导入文章表的结果统计，failed 为 (相对路径, 错误) 列表。"""

    directory: str
    success_dir: str
    files_found: int
    files_succeeded: int
    failed: list[tuple[str, str]]
    inserted: int
    updated: int
    total: int


def parse_published_at(value: str) -> datetime | None:
    """把归一化时间 ``YYYY-MM-DD HH:MM`` 解析为带时区的 datetime，空值返回 None。"""
    text = value.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", text):
        return None
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=SOURCE_TZ)


class ArticleService:
    """文章表读写：导入、按标题与公众号查询、取最近文章。"""

    def __init__(self, *, settings: Configuration | None = None) -> None:
        """读取配置，供目录批量导入时创建会话使用。"""
        self.settings = settings or get_configuration()

    def list_markdown_files(
        self,
        directory: str | Path,
        *,
        success_dir: str | Path | None = None,
    ) -> list[Path]:
        """递归列出待处理的 Markdown 文件，跳过 success_articles 目录与隐藏目录。"""
        root = Path(directory).expanduser().resolve()
        if not root.is_dir():
            raise NotADirectoryError(f"目录不存在: {root}")
        done_dir = resolve_success_dir(root, success_dir, default_name=SUCCESS_DIR_NAME)
        return iter_markdown_files(root, exclude_dirs=[done_dir])

    async def import_markdown(
        self,
        session: AsyncSession,
        md_path: str | Path,
        *,
        source: str | None = None,
    ) -> ArticleImportResult:
        """解析 Markdown 并把完整文章写入 articles 表，同来源旧记录先删除。"""
        articles = MarkdownChunker(md_path).articles()
        source_name = source or Path(md_path).expanduser().name
        old_rows = (
            await session.execute(select(Article).where(Article.source == source_name))
        ).scalars().all()
        removed = len(old_rows)
        for row in old_rows:
            await session.delete(row)
        await session.flush()

        inserted = 0
        updated = 0
        try:
            for item in articles:
                published_at = parse_published_at(item.time)
                existing = await self._find_by_key(session, item.account, item.title, published_at)
                if existing is None:
                    session.add(
                        Article(
                            account=item.account,
                            title=item.title,
                            author=item.author,
                            published_at=published_at,
                            content=item.content,
                            source=source_name,
                        )
                    )
                    inserted += 1
                    continue
                existing.author = item.author
                existing.content = item.content
                existing.source = source_name
                updated += 1
            await session.commit()
        except Exception:
            await session.rollback()
            raise

        return ArticleImportResult(
            source=source_name,
            parsed=len(articles),
            inserted=inserted,
            updated=updated,
            removed=removed,
            total=await self.count(session),
        )

    async def import_directory(
        self,
        directory: str | Path,
        *,
        success_dir: str | Path | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        on_file_start: FileStartCallback | None = None,
    ) -> ArticleDirectoryResult:
        """批量导入目录下的 Markdown，成功文件移动到 success 目录，失败文件留在原目录。"""
        root = Path(directory).expanduser().resolve()
        if not root.is_dir():
            raise NotADirectoryError(f"目录不存在: {root}")
        done_dir = resolve_success_dir(root, success_dir, default_name=SUCCESS_DIR_NAME)
        files = self.list_markdown_files(root, success_dir=done_dir)
        factory = session_factory or get_session_factory()

        succeeded = 0
        failed: list[tuple[str, str]] = []
        inserted = 0
        updated = 0
        for index, path in enumerate(files, start=1):
            relative = path.relative_to(root)
            if on_file_start is not None:
                on_file_start(path, index, len(files))
            try:
                async with factory() as session:
                    result = await self.import_markdown(session, path)
                move_to_success(path, root, done_dir)
            except Exception as exc:
                failed.append((str(relative), f"{type(exc).__name__}: {exc}"))
                continue
            succeeded += 1
            inserted += result.inserted
            updated += result.updated

        async with factory() as session:
            total = await self.count(session)
        return ArticleDirectoryResult(
            directory=str(root),
            success_dir=str(done_dir),
            files_found=len(files),
            files_succeeded=succeeded,
            failed=failed,
            inserted=inserted,
            updated=updated,
            total=total,
        )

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

    async def search_relevant(
        self,
        session: AsyncSession,
        account: str,
        query: str,
        *,
        limit: int = 3,
    ) -> list[Article]:
        """按关键词在指定公众号的文章标题与正文中匹配，无命中时回退到最近文章。"""
        name = account.strip()
        if not name:
            return []
        top = max(1, limit)
        terms = _split_terms(query)
        if terms:
            conditions = [
                Article.title.ilike(f"%{term}%") | Article.content.ilike(f"%{term}%")
                for term in terms
            ]
            stmt = (
                select(Article)
                .where(Article.account == name, or_(*conditions))
                .order_by(
                    Article.published_at.is_(None),
                    Article.published_at.desc(),
                    Article.created_at.desc(),
                )
                .limit(top * 5)
            )
            rows = list((await session.execute(stmt)).scalars().all())
            if rows:
                rows.sort(
                    key=lambda item: (_relevance(item, terms), _published_timestamp(item)),
                    reverse=True,
                )
                return rows[:top]
        return list(await self.list_recent(session, name, limit=top))

    async def count(self, session: AsyncSession, *, account: str | None = None) -> int:
        """统计文章总数，可按公众号过滤。"""
        stmt = select(func.count()).select_from(Article)
        if account is not None and account.strip():
            stmt = stmt.where(Article.account == account.strip())
        return int((await session.execute(stmt)).scalar_one())

    async def list_accounts(self, session: AsyncSession) -> Sequence[str]:
        """返回文章表中出现过的全部公众号名称。"""
        stmt = select(Article.account).distinct().order_by(Article.account)
        return list((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def _find_by_key(
        session: AsyncSession,
        account: str,
        title: str,
        published_at: datetime | None,
    ) -> Article | None:
        """按 (公众号, 标题, 发布时间) 查找已存在的文章记录。"""
        stmt = select(Article).where(Article.account == account, Article.title == title)
        if published_at is None:
            stmt = stmt.where(Article.published_at.is_(None))
        else:
            stmt = stmt.where(Article.published_at == published_at)
        return (await session.execute(stmt)).scalars().first()


def _split_terms(query: str) -> list[str]:
    """把检索词按空白与常见标点切成去重关键词列表，最多保留 6 个。"""
    parts = re.split(r"[\s,，。、;；|/]+", query.strip())
    terms: list[str] = []
    for part in parts:
        term = part.strip()
        if term and term not in terms:
            terms.append(term)
        if len(terms) >= 6:
            break
    return terms


def _relevance(article: Article, terms: list[str]) -> int:
    """计算文章与关键词的简单相关度：标题命中权重 2，正文命中权重 1。"""
    title = article.title or ""
    content = article.content or ""
    score = 0
    for term in terms:
        if term in title:
            score += 2
        if term in content:
            score += 1
    return score


def _published_timestamp(article: Article) -> float:
    """把发布时间转成可排序的时间戳，空值按 0 处理。"""
    if article.published_at is None:
        return 0.0
    return article.published_at.timestamp()
