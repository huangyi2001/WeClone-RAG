"""RAG 检索上下文扩展测试：命中块按 chunk_index 取同文章上下各 N 行并格式化输出。"""

from __future__ import annotations

from pathlib import Path

from app.agents.prompts.tools import MAX_RAG_CONTEXT_CHARS, format_rag_hits
from app.config import Configuration
from app.rag.vector_store import LanceVectorStore, VectorRecord
from app.services.rag_service import RagService


def _build_store(tmp_path: Path) -> LanceVectorStore:
    """构造含两篇文章的临时向量库：文章A 占索引 0-7，文章B 占索引 8-10。"""
    store = LanceVectorStore(
        uri=str(tmp_path / "lancedb"),
        table_name="kb_chunks",
        dimension=2,
    )
    records: list[VectorRecord] = []
    for index in range(8):
        records.append(
            VectorRecord(
                id=f"a.md#{index}",
                text=f"A{index}",
                vector=[1.0, 0.0] if index == 2 else [0.0, 0.5],
                title="文章A",
                account="金渐成",
                author="金不换",
                time="2026-01-01 08:00",
                source="a.md",
                chunk_index=index,
                link="https://mp.weixin.qq.com/s/article-a",
            )
        )
    for index in range(8, 11):
        records.append(
            VectorRecord(
                id=f"a.md#{index}",
                text=f"B{index - 8}",
                vector=[0.0, 1.0] if index == 8 else [0.0, 1.5],
                title="文章B",
                account="金渐成",
                author="金不换",
                time="2026-01-02 08:00",
                source="a.md",
                chunk_index=index,
                link="https://mp.weixin.qq.com/s/article-b",
            )
        )
    store.add_records(records)
    return store


def _service(store: LanceVectorStore, vector: list[float]) -> RagService:
    """构造用固定查询向量的 RagService。"""
    return RagService(
        settings=Configuration(),
        embedder=lambda texts: [list(vector) for _ in texts],
        store=store,
    )


def test_rag_search_with_context_lines(tmp_path: Path) -> None:
    """命中文章中部时上下各带 3 行（边界不足时按实际行数返回）。"""
    store = _build_store(tmp_path)
    hits = _service(store, [1.0, 0.0]).search("黄金", top_k=1, context_lines=3)
    print("命中结果:", hits[0].to_dict())

    assert len(hits) == 1
    hit = hits[0]
    assert hit.id == "a.md#2"
    assert hit.text == "A2"
    assert hit.account == "金渐成"
    assert hit.link == "https://mp.weixin.qq.com/s/article-a"
    assert hit.before == ("A0", "A1")
    assert hit.after == ("A3", "A4", "A5")

    formatted = format_rag_hits([hit.to_dict()])
    print("工具返回文本:\n" + formatted)
    assert (
        "文章A | 公众号：金渐成 | 作者：金不换 | 时间：2026-01-01 08:00\n"
        "链接：https://mp.weixin.qq.com/s/article-a\n"
        "A0\nA1\n【命中】A2\nA3\nA4\nA5" in formatted
    )


def test_rag_search_context_stops_at_article_boundary(tmp_path: Path) -> None:
    """命中文章首行时不把同文件上一篇的结尾行当作上文。"""
    store = _build_store(tmp_path)
    hits = _service(store, [0.0, 1.0]).search("白银", top_k=1, context_lines=3)
    print("命中结果:", hits[0].to_dict())

    hit = hits[0]
    assert hit.id == "a.md#8"
    assert hit.title == "文章B"
    assert hit.before == ()
    assert hit.after == ("B1", "B2")
    formatted = format_rag_hits([hit.to_dict()])
    assert "A7" not in formatted
    assert "【命中】B0\nB1\nB2" in formatted


def test_rag_search_without_context(tmp_path: Path) -> None:
    """不传上下文行数时不附带相邻行，格式化兼容缺省 before / after 的旧记录。"""
    store = _build_store(tmp_path)
    hits = _service(store, [1.0, 0.0]).search("黄金", top_k=1)
    assert hits[0].before == () and hits[0].after == ()

    legacy = {
        "id": "a.md#2",
        "text": "A2",
        "title": "文章A",
        "author": "金不换",
        "time": "2026-01-01 08:00",
        "source": "a.md",
        "chunk_index": 2,
        "distance": 0.1,
    }
    formatted = format_rag_hits([legacy])
    print("旧记录格式化:\n" + formatted)
    assert "文章A | 公众号：未标注 | 作者：金不换 | 时间：2026-01-01 08:00" in formatted
    assert "链接：无链接" in formatted
    assert "【命中】A2" in formatted


def test_format_rag_hits_truncates_long_context_lines(tmp_path: Path) -> None:
    """过长的上下文行会截断为单行，避免工具结果过长。"""
    long_line = "长" * (MAX_RAG_CONTEXT_CHARS + 10)
    hit = {
        "id": "a.md#2",
        "text": "命中行",
        "title": "文章A",
        "author": "",
        "time": "",
        "source": "a.md",
        "chunk_index": 2,
        "distance": 0.1,
        "before": [long_line],
        "after": [],
    }
    formatted = format_rag_hits([hit])
    print("截断后格式化:\n" + formatted)
    assert long_line not in formatted
    assert ("长" * MAX_RAG_CONTEXT_CHARS + "…") in formatted
