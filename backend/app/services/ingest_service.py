"""JSONL 入库服务：一行 JSON 一篇文章，判重后写入文章表并向量化写入 LanceDB。

入库分三段执行：先预加载文章表与向量表的已有身份判重，再并发调用向量接口（并发数由
``EMBEDDING_CONCURRENCY`` 控制，请求频率与 token 速率分别由 ``EMBEDDING_RPM`` /
``EMBEDDING_TPM`` 限制），最后由单协程串行落库并按批写入 LanceDB。
"""

from __future__ import annotations

import asyncio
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
VECTOR_WRITE_BATCH_SIZE = 512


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
class _PendingArticle:
    """预检后待处理的文章：标记文章表与向量库中是否已存在。"""

    line_no: int
    article: JsonlArticle
    article_exists: bool
    vector_exists: bool


@dataclass(frozen=True, slots=True)
class _EmbeddedArticle:
    """并发向量化的结果：成功时带待写入记录，失败时带错误信息。"""

    line_no: int
    article: JsonlArticle
    vector_skipped: bool
    records: list[VectorRecord]
    batches: int
    error: str | None = None


class _IngestWriter:
    """串行落库器：缓冲向量记录批量写入 LanceDB、逐篇插入文章并汇总统计。"""

    def __init__(
        self,
        *,
        store: LanceVectorStore,
        articles: ArticleService,
        session: AsyncSession,
        jsonl_name: str,
        total: int,
        progress: ProgressCallback | None,
    ) -> None:
        """保存落库依赖、总记录数与进度回调，初始化计数与写入缓冲。"""
        self.store = store
        self.articles = articles
        self.session = session
        self.jsonl_name = jsonl_name
        self.total = total
        self.progress = progress
        self.processed = 0
        self.inserted_articles = 0
        self.skipped_articles = 0
        self.vectorized_articles = 0
        self.skipped_vector_articles = 0
        self.chunks = 0
        self.batches = 0
        self.failed: list[tuple[int, str, str]] = []
        self.buffer: list[VectorRecord] = []
        self.buffered: list[_EmbeddedArticle] = []

    def fail(self, line_no: int, title: str, message: str) -> None:
        """记录一条失败并由进度回调推进一篇。"""
        self.failed.append((line_no, title, message))
        self.tick()

    def skip_existing(self) -> None:
        """统计一篇在文章表与向量库中都已存在的文章并推进进度。"""
        self.skipped_articles += 1
        self.skipped_vector_articles += 1
        self.tick()

    def tick(self) -> None:
        """累加已处理篇数并调用进度回调。"""
        self.processed += 1
        if self.progress is not None:
            self.progress(self.processed, self.total)

    async def write(self, item: _EmbeddedArticle) -> None:
        """处理一篇向量化完成的结果：失败记入列表，有记录时先缓冲等待批量写入。"""
        if item.error is not None:
            self.failed.append((item.line_no, item.article.title, item.error))
            self.tick()
            return
        if not item.records:
            try:
                await self._insert_article(item.article)
            except Exception as exc:
                self.failed.append(
                    (item.line_no, item.article.title, f"{type(exc).__name__}: {exc}")
                )
            else:
                if item.vector_skipped:
                    self.skipped_vector_articles += 1
                else:
                    self.vectorized_articles += 1
                self.batches += item.batches
            self.tick()
            return
        self.buffer.extend(item.records)
        self.buffered.append(item)
        if len(self.buffer) >= VECTOR_WRITE_BATCH_SIZE:
            await self.flush()

    async def flush(self) -> None:
        """把缓冲的向量记录一次性写入 LanceDB，成功后逐篇插入文章并统计。"""
        if not self.buffer:
            return
        records = self.buffer
        buffered = self.buffered
        self.buffer = []
        self.buffered = []
        try:
            self.store.add_records(records)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            for item in buffered:
                self.failed.append((item.line_no, item.article.title, message))
                self._delete_md5(item.article.md5)
                self.tick()
            return
        for item in buffered:
            try:
                await self._insert_article(item.article)
            except Exception as exc:
                self.failed.append(
                    (item.line_no, item.article.title, f"{type(exc).__name__}: {exc}")
                )
                self._delete_md5(item.article.md5)
            else:
                self.vectorized_articles += 1
                self.chunks += len(item.records)
                self.batches += item.batches
            self.tick()

    async def _insert_article(self, article: JsonlArticle) -> None:
        """把文章插入文章表，已存在或唯一键冲突时计入跳过。"""
        created = await self.articles.create_if_absent(
            self.session, article, source=self.jsonl_name
        )
        if created:
            self.inserted_articles += 1
        else:
            self.skipped_articles += 1

    def _delete_md5(self, md5: str) -> None:
        """删除指定文章已写入的向量记录，清理失败时忽略异常。"""
        try:
            self.store.delete_md5(md5)
        except Exception:
            pass


class IngestService:
    """把 JSONL 中的文章写入文章表与向量库，已存在的文章不重复插入也不重复向量化。"""

    def __init__(
        self,
        *,
        settings: Configuration | None = None,
        embedder: Embedder | None = None,
        store: LanceVectorStore | None = None,
        batch_size: int | None = None,
        concurrency: int | None = None,
        rpm: int | None = None,
        tpm: int | None = None,
        articles: ArticleService | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        """装配配置、向量客户端、并发数、限速、文章服务与数据库会话工厂，可注入替身便于测试。"""
        self.settings = settings or get_configuration()
        if embedder is not None:
            self.embedder: Embedder = embedder
        else:
            self.embedder = EmbeddingClient(self.settings, rpm=rpm, tpm=tpm).embed_texts
        self.store = store or LanceVectorStore(settings=self.settings)
        self.batch_size = max(1, batch_size or self.settings.embedding_batch_size)
        self.concurrency = max(1, concurrency or self.settings.embedding_concurrency)
        self.articles = articles or ArticleService(settings=self.settings)
        self.session_factory = session_factory or get_session_factory()

    async def ingest_jsonl(
        self,
        jsonl_path: str | Path,
        *,
        progress: ProgressCallback | None = None,
    ) -> IngestResult:
        """导入一个 JSONL 文件：预检判重后并发向量化，最后串行写入文章表与 LanceDB。"""
        path = Path(jsonl_path).expanduser().resolve()
        records = list(iter_jsonl_articles(path))

        async with self.session_factory() as session:
            writer = _IngestWriter(
                store=self.store,
                articles=self.articles,
                session=session,
                jsonl_name=path.name,
                total=len(records),
                progress=progress,
            )
            pending = await self._preflight(session, records, writer)
            if pending:
                semaphore = asyncio.Semaphore(self.concurrency)
                tasks = [
                    asyncio.create_task(self._embed_article(item, path.name, semaphore))
                    for item in pending
                ]
                try:
                    for future in asyncio.as_completed(tasks):
                        await writer.write(await future)
                finally:
                    for task in tasks:
                        if not task.done():
                            task.cancel()
            await writer.flush()

            table_total = self.store.count()
            article_total = await self.articles.count(session)

        if writer.inserted_articles:
            invalidate_accounts_cache()

        return IngestResult(
            file=path.name,
            total=len(records),
            inserted_articles=writer.inserted_articles,
            skipped_articles=writer.skipped_articles,
            vectorized_articles=writer.vectorized_articles,
            skipped_vector_articles=writer.skipped_vector_articles,
            chunks=writer.chunks,
            batches=writer.batches,
            failed=sorted(writer.failed, key=lambda entry: entry[0]),
            table_total=table_total,
            article_total=article_total,
        )

    async def _preflight(
        self,
        session: AsyncSession,
        records: Sequence[tuple[int, JsonlArticle]],
        writer: _IngestWriter,
    ) -> list[_PendingArticle]:
        """预加载文章表与向量库身份集合，筛出需要处理的文章并即时统计已存在的记录。"""
        article_ids = await self.articles.load_identities(session)
        vector_ids = self.store.load_identities()
        pending: list[_PendingArticle] = []
        for line_no, article in records:
            if not article.time:
                writer.fail(line_no, article.title, "ValueError: 缺少有效的 publish_time，已跳过")
                continue
            published_at = parse_published_at(article.time)
            article_exists = article_ids.contains(
                md5=article.md5,
                link=article.link,
                account=article.account,
                title=article.title,
                published_at=published_at,
            )
            vector_exists = vector_ids.contains(
                md5=article.md5,
                link=article.link,
                account=article.account,
                title=article.title,
                time=article.time,
            )
            if article_exists and vector_exists:
                writer.skip_existing()
                continue
            pending.append(
                _PendingArticle(
                    line_no=line_no,
                    article=article,
                    article_exists=article_exists,
                    vector_exists=vector_exists,
                )
            )
            article_ids.add(
                md5=article.md5,
                link=article.link,
                account=article.account,
                title=article.title,
                published_at=published_at,
            )
            vector_ids.add(
                md5=article.md5,
                link=article.link,
                account=article.account,
                title=article.title,
                time=article.time,
            )
        return pending

    async def _embed_article(
        self,
        pending: _PendingArticle,
        jsonl_name: str,
        semaphore: asyncio.Semaphore,
    ) -> _EmbeddedArticle:
        """并发向量化单篇文章，已有向量或无正文时直接返回，失败转成错误结果。"""
        if pending.vector_exists:
            return _EmbeddedArticle(
                line_no=pending.line_no,
                article=pending.article,
                vector_skipped=True,
                records=[],
                batches=0,
            )
        if not pending.article.chunks:
            return _EmbeddedArticle(
                line_no=pending.line_no,
                article=pending.article,
                vector_skipped=False,
                records=[],
                batches=0,
            )
        try:
            records, batches = await self._vectorize_article(
                pending.article, jsonl_name, semaphore
            )
        except Exception as exc:
            return _EmbeddedArticle(
                line_no=pending.line_no,
                article=pending.article,
                vector_skipped=False,
                records=[],
                batches=0,
                error=f"{type(exc).__name__}: {exc}",
            )
        return _EmbeddedArticle(
            line_no=pending.line_no,
            article=pending.article,
            vector_skipped=False,
            records=records,
            batches=batches,
        )

    async def _vectorize_article(
        self,
        article: JsonlArticle,
        jsonl_name: str,
        semaphore: asyncio.Semaphore,
    ) -> tuple[list[VectorRecord], int]:
        """持信号量逐批调用向量接口并构造向量记录，限制同时请求的批次数。"""
        chunks = article.chunks
        source = f"{jsonl_name}#{article.md5}"
        records: list[VectorRecord] = []
        batches = 0
        async with semaphore:
            for start in range(0, len(chunks), self.batch_size):
                batch = chunks[start : start + self.batch_size]
                vectors = await asyncio.to_thread(self.embedder, list(batch))
                if len(vectors) != len(batch):
                    raise ValueError(
                        f"向量数量与文本数量不一致: {len(vectors)} != {len(batch)}"
                    )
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
                batches += 1
        return records, batches
