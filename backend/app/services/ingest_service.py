"""JSONL 入库服务：一行 JSON 一篇文章，判重后写入文章表并向量化写入 LanceDB。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Configuration, get_configuration
from app.core.db import get_session_factory
from app.rag.embedding import EmbeddingClient
from app.rag.vector_store import LanceVectorStore, VectorRecord
from app.services.article_service import ArticleService, invalidate_accounts_cache, parse_published_at
from app.utils import JsonlArticle, iter_jsonl_articles

__all__ = ["IngestResult", "IngestService"]

Embedder = Callable[[Sequence[str]], list[list[float]]]
ProgressCallback = Callable[[int, int], None]


@dataclass(frozen=True, slots=True)
class IngestResult:
    """一次 JSONL 入库的结果统计，failed 为 (行号, 标题, 错误信息) 列表。"""

    file: str
    total: int
    inserted_articles: int
    skipped_articles: int
    vectorized_articles: int
    skipped_vector_articles: int
    chunks: int
    batches: int
    failed: list[tuple[int, str, str]]
    table_total: int
    article_total: int


@dataclass(frozen=True, slots=True)
class _ArticleOutcome:
    """单篇文章的处理结果。"""

    article_created: bool
    vector_skipped: bool
    chunks: int
    batches: int


class IngestService:
    """把 JSONL 中的文章写入文章表与向量库，已存在的文章不重复插入也不重复向量化。"""

    def __init__(
        self,
        *,
        settings: Configuration | None = None,
        embedder: Embedder | None = None,
        store: LanceVectorStore | None = None,
        batch_size: int | None = None,
        articles: ArticleService | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        """装配配置、向量客户端、文章服务与数据库会话工厂，可注入替身便于测试。"""
        self.settings = settings or get_configuration()
        self.embedder: Embedder = embedder or EmbeddingClient(self.settings).embed_texts
        self.store = store or LanceVectorStore(settings=self.settings)
        self.batch_size = max(1, batch_size or self.settings.embedding_batch_size)
        self.articles = articles or ArticleService(settings=self.settings)
        self.session_factory = session_factory or get_session_factory()

    async def ingest_jsonl(
        self,
        jsonl_path: str | Path,
        *,
        progress: ProgressCallback | None = None,
    ) -> IngestResult:
        """导入一个 JSONL 文件：逐篇判重，缺失的写入文章表并向量化，单篇失败记录后继续。"""
        path = Path(jsonl_path).expanduser().resolve()
        records = list(iter_jsonl_articles(path))
        inserted_articles = 0
        skipped_articles = 0
        vectorized_articles = 0
        skipped_vector_articles = 0
        chunks = 0
        batches = 0
        failed: list[tuple[int, str, str]] = []

        async with self.session_factory() as session:
            for processed, (line_no, article) in enumerate(records, start=1):
                try:
                    if not article.time:
                        raise ValueError("缺少有效的 publish_time，已跳过")
                    outcome = await self._ingest_article(session, article, path.name)
                except Exception as exc:
                    failed.append((line_no, article.title, f"{type(exc).__name__}: {exc}"))
                else:
                    if outcome.article_created:
                        inserted_articles += 1
                    else:
                        skipped_articles += 1
                    if outcome.vector_skipped:
                        skipped_vector_articles += 1
                    else:
                        vectorized_articles += 1
                    chunks += outcome.chunks
                    batches += outcome.batches
                if progress is not None:
                    progress(processed, len(records))

            table_total = self.store.count()
            article_total = await self.articles.count(session)

        if inserted_articles:
            invalidate_accounts_cache()

        return IngestResult(
            file=path.name,
            total=len(records),
            inserted_articles=inserted_articles,
            skipped_articles=skipped_articles,
            vectorized_articles=vectorized_articles,
            skipped_vector_articles=skipped_vector_articles,
            chunks=chunks,
            batches=batches,
            failed=failed,
            table_total=table_total,
            article_total=article_total,
        )

    async def _ingest_article(
        self,
        session: AsyncSession,
        article: JsonlArticle,
        jsonl_name: str,
    ) -> _ArticleOutcome:
        """处理单篇文章：缺失时向量化并插入文章，已存在的文章或向量跳过对应操作。"""
        published_at = parse_published_at(article.time)
        existing = await self.articles.find_existing(
            session,
            md5=article.md5,
            link=article.link,
            account=article.account,
            title=article.title,
            published_at=published_at,
        )
        vector_exists = self.store.article_exists(
            md5=article.md5,
            link=article.link,
            account=article.account,
            title=article.title,
            time=article.time,
        )
        chunks = 0
        batches = 0
        if not vector_exists:
            chunks, batches = self._vectorize_article(article, jsonl_name)
        created = False
        if existing is None:
            created = await self.articles.create_if_absent(session, article, source=jsonl_name)
        return _ArticleOutcome(
            article_created=created,
            vector_skipped=vector_exists,
            chunks=chunks,
            batches=batches,
        )

    def _vectorize_article(self, article: JsonlArticle, jsonl_name: str) -> tuple[int, int]:
        """逐批向量化一篇文章并写入向量库，失败时清理本次已写入的记录。"""
        chunks = article.chunks
        if not chunks:
            return 0, 0
        source = f"{jsonl_name}#{article.md5}"
        written = 0
        batches = 0
        try:
            for start in range(0, len(chunks), self.batch_size):
                batch = chunks[start : start + self.batch_size]
                vectors = self.embedder(list(batch))
                if len(vectors) != len(batch):
                    raise ValueError(
                        f"向量数量与文本数量不一致: {len(vectors)} != {len(batch)}"
                    )
                records: list[VectorRecord] = []
                for offset, (text, vector) in enumerate(zip(batch, vectors)):
                    if len(vector) != self.store.dimension:
                        raise ValueError(
                            f"向量维度不符: 期望 {self.store.dimension}，实际 {len(vector)}"
                        )
                    index = start + offset
                    records.append(
                        VectorRecord(
                            id=f"{article.md5}#{index}",
                            text=text,
                            vector=[float(value) for value in vector],
                            title=article.title,
                            account=article.account,
                            author=article.author,
                            time=article.time,
                            source=source,
                            chunk_index=index,
                            link=article.link,
                            md5=article.md5,
                        )
                    )
                written += self.store.add_records(records)
                batches += 1
        except Exception:
            try:
                self.store.delete_md5(article.md5)
            except Exception:
                pass
            raise
        return written, batches
