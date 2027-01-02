"""RAG 检索服务：把查询文本向量化，在 LanceDB 的 kb_chunks 表做近邻检索。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from app.config import Configuration, get_configuration
from app.core.concurrency import AsyncConcurrencyGate
from app.rag.embedding import EmbeddingClient
from app.rag.vector_store import LanceVectorStore

__all__ = ["RagHit", "RagService"]

Embedder = Callable[[Sequence[str]], list[list[float]]]


def _escape_filter(value: str) -> str:
    """转义 LanceDB 过滤条件中的单引号。"""
    return value.replace("'", "''")


def _build_where(where: str | None, account: str | None) -> str | None:
    """合并调用方过滤条件与公众号限定条件，返回 LanceDB where 表达式。"""
    clauses: list[str] = []
    if where and where.strip():
        clauses.append(f"({where})")
    name = (account or "").strip()
    if name:
        clauses.append(f"account = '{_escape_filter(name)}'")
    if not clauses:
        return None
    return " AND ".join(clauses)


@dataclass(frozen=True, slots=True)
class RagHit:
    """一条检索命中结果，before / after 为命中行在原文中的上下相邻行，link 为原文链接。"""

    id: str
    text: str
    title: str
    account: str
    author: str
    time: str
    source: str
    chunk_index: int
    distance: float
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    link: str = ""

    def to_dict(self) -> dict[str, Any]:
        """转成字典，便于序列化或打印。"""
        return {
            "id": self.id,
            "text": self.text,
            "title": self.title,
            "account": self.account,
            "author": self.author,
            "time": self.time,
            "source": self.source,
            "chunk_index": self.chunk_index,
            "distance": self.distance,
            "before": list(self.before),
            "after": list(self.after),
            "link": self.link,
        }


class RagService:
    """RAG 查询入口：文本 → 查询向量 → 最近邻知识块。"""

    def __init__(
        self,
        *,
        settings: Configuration | None = None,
        embedder: Embedder | None = None,
        store: LanceVectorStore | None = None,
    ) -> None:
        """装配配置、向量客户端、向量库与检索线程池，可注入替身便于测试。"""
        self.settings = settings or get_configuration()
        self.embedder: Embedder = embedder or EmbeddingClient(self.settings).embed_texts
        self.store = store or LanceVectorStore(settings=self.settings)
        self._gate = AsyncConcurrencyGate(self.settings.rag_max_concurrent)
        self._worker_threads = max(1, self.settings.rag_worker_threads)
        self._executor: ThreadPoolExecutor | None = None

    @property
    def executor(self) -> ThreadPoolExecutor:
        """返回检索专用线程池，首次调用时按配置创建。"""
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self._worker_threads,
                thread_name_prefix="rag",
            )
        return self._executor

    async def asearch(
        self,
        query: str,
        *,
        top_k: int = 5,
        where: str | None = None,
        account: str | None = None,
        context_lines: int = 0,
    ) -> list[RagHit]:
        """在专用线程池中执行同步检索，并限制同时进行的检索数量。"""
        async with self._gate:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(
                self.executor,
                partial(
                    self.search,
                    query,
                    top_k=top_k,
                    where=where,
                    account=account,
                    context_lines=context_lines,
                ),
            )

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        where: str | None = None,
        account: str | None = None,
        context_lines: int = 0,
    ) -> list[RagHit]:
        """把查询文本向量化，返回距离最近的 top_k 条知识块；指定 account 时只检索该公众号，context_lines > 0 时附带上下文。"""
        text = query.strip()
        if not text:
            raise ValueError("查询文本不能为空")
        vectors = self.embedder([text])
        if len(vectors) != 1:
            raise ValueError(f"查询向量数量异常: 期望 1，实际 {len(vectors)}")
        vector = vectors[0]
        if len(vector) != self.store.dimension:
            raise ValueError(f"查询向量维度不符: 期望 {self.store.dimension}，实际 {len(vector)}")

        rows = self.store.search(vector, limit=top_k, where=_build_where(where, account))
        hits = [
            RagHit(
                id=str(row.get("id", "")),
                text=str(row.get("text", "")),
                title=str(row.get("title", "")),
                account=str(row.get("account") or ""),
                author=str(row.get("author", "")),
                time=str(row.get("time", "")),
                source=str(row.get("source", "")),
                chunk_index=int(row.get("chunk_index", 0)),
                distance=float(row.get("_distance", 0.0)),
                link=str(row.get("link") or ""),
            )
            for row in rows
        ]
        if context_lines <= 0:
            return hits
        return [self._with_context(hit, vector, context_lines) for hit in hits]

    def _with_context(self, hit: RagHit, vector: Sequence[float], context_lines: int) -> RagHit:
        """按来源与 chunk_index 取出命中行上下各 context_lines 行，不跨越同一文件内的文章边界。"""
        if not hit.source:
            return hit
        rows = self.store.fetch_range(
            vector,
            source=hit.source,
            start=max(0, hit.chunk_index - context_lines),
            end=hit.chunk_index + context_lines,
        )
        before: list[str] = []
        after: list[str] = []
        for row in rows:
            index = int(row.get("chunk_index", 0))
            if index == hit.chunk_index:
                continue
            if str(row.get("title", "")) != hit.title:
                continue
            line = str(row.get("text", ""))
            if index < hit.chunk_index:
                before.append(line)
            else:
                after.append(line)
        return replace(hit, before=tuple(before), after=tuple(after))
