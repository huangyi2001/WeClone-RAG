"""RAG 检索服务：把查询文本向量化，在 LanceDB 的 kb_chunks 表做近邻检索。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.config import Configuration, get_configuration
from app.rag.embedding import EmbeddingClient
from app.rag.vector_store import LanceVectorStore

__all__ = ["RagHit", "RagService"]

Embedder = Callable[[Sequence[str]], list[list[float]]]


@dataclass(frozen=True, slots=True)
class RagHit:
    """一条检索命中结果。"""

    id: str
    text: str
    title: str
    author: str
    time: str
    source: str
    chunk_index: int
    distance: float

    def to_dict(self) -> dict[str, Any]:
        """转成字典，便于序列化或打印。"""
        return {
            "id": self.id,
            "text": self.text,
            "title": self.title,
            "author": self.author,
            "time": self.time,
            "source": self.source,
            "chunk_index": self.chunk_index,
            "distance": self.distance,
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
        """装配配置、向量客户端与向量库，可注入替身便于测试。"""
        self.settings = settings or get_configuration()
        self.embedder: Embedder = embedder or EmbeddingClient(self.settings).embed_texts
        self.store = store or LanceVectorStore(settings=self.settings)

    def search(self, query: str, *, top_k: int = 5, where: str | None = None) -> list[RagHit]:
        """把查询文本向量化，返回距离最近的 top_k 条知识块。"""
        text = query.strip()
        if not text:
            raise ValueError("查询文本不能为空")
        vectors = self.embedder([text])
        if len(vectors) != 1:
            raise ValueError(f"查询向量数量异常: 期望 1，实际 {len(vectors)}")
        vector = vectors[0]
        if len(vector) != self.store.dimension:
            raise ValueError(f"查询向量维度不符: 期望 {self.store.dimension}，实际 {len(vector)}")

        rows = self.store.search(vector, limit=top_k, where=where)
        return [
            RagHit(
                id=str(row.get("id", "")),
                text=str(row.get("text", "")),
                title=str(row.get("title", "")),
                author=str(row.get("author", "")),
                time=str(row.get("time", "")),
                source=str(row.get("source", "")),
                chunk_index=int(row.get("chunk_index", 0)),
                distance=float(row.get("_distance", 0.0)),
            )
            for row in rows
        ]
