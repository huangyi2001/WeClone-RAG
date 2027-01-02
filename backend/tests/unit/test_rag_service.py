"""RAG 检索服务测试：按公众号过滤只返回该公众号的知识块。"""

from __future__ import annotations

from pathlib import Path

from app.config import Configuration
from app.rag.vector_store import LanceVectorStore, VectorRecord
from app.services.rag_service import RagService


def _build_service(tmp_path: Path) -> RagService:
    """构建指向临时 LanceDB 且使用固定向量的检索服务。"""
    store = LanceVectorStore(uri=str(tmp_path / "lancedb"), dimension=2)
    store.ensure_table()
    store.add_records(
        [
            VectorRecord(
                id="a-0",
                text="A 的观点",
                vector=[1.0, 0.0],
                title="A 的文章",
                account="A",
                source="a.jsonl#1",
                chunk_index=0,
            ),
            VectorRecord(
                id="b-0",
                text="B 的观点",
                vector=[0.99, 0.01],
                title="B 的文章",
                account="B",
                source="b.jsonl#1",
                chunk_index=0,
            ),
            VectorRecord(
                id="quote-0",
                text="带引号公众号的观点",
                vector=[0.98, 0.02],
                title="引号文章",
                account="O'Reilly",
                source="q.jsonl#1",
                chunk_index=0,
            ),
        ]
    )
    return RagService(
        settings=Configuration(),
        embedder=lambda texts: [[1.0, 0.0] for _ in texts],
        store=store,
    )


def test_search_filters_by_account(tmp_path: Path) -> None:
    """指定 account 时只返回该公众号的记录。"""
    service = _build_service(tmp_path)
    hits = service.search("观点", top_k=5, account="A")
    assert [hit.account for hit in hits] == ["A"]
    assert hits[0].text == "A 的观点"


def test_search_escapes_account_quotes(tmp_path: Path) -> None:
    """公众号名含单引号时仍能正确过滤，不会破坏查询表达式。"""
    service = _build_service(tmp_path)
    hits = service.search("观点", top_k=5, account="O'Reilly")
    assert [hit.account for hit in hits] == ["O'Reilly"]


def test_search_account_combines_with_where(tmp_path: Path) -> None:
    """account 与额外 where 条件同时生效。"""
    service = _build_service(tmp_path)
    hits = service.search("观点", top_k=5, account="A", where="title = 'A 的文章'")
    assert [hit.account for hit in hits] == ["A"]
    assert service.search("观点", top_k=5, account="A", where="title = '不存在的文章'") == []


def test_search_without_account_searches_all(tmp_path: Path) -> None:
    """不传 account 时保持全库检索行为，供命令行等场景使用。"""
    service = _build_service(tmp_path)
    hits = service.search("观点", top_k=5)
    assert {hit.account for hit in hits} == {"A", "B", "O'Reilly"}
