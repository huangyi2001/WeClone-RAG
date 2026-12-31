"""向量化入库链路测试：EmbeddingClient 的请求解析，IngestService + LanceDB 的文件与目录入库、覆盖、检索与断点续跑。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.config import Configuration
from app.rag.embedding import EmbeddingClient, EmbeddingError
from app.rag.vector_store import LanceVectorStore
from app.services.ingest_service import IngestService

MD = """# 标题一
*原创 金不换 金渐成 2022年11月05日 21:42*
第一行正文
第二行正文
---
> 评论区丢弃
---
# 标题二
*金渐成 2025-10-02 07:27*
第三行正文
"""


def _fake_vectors(texts: list[str]) -> list[list[float]]:
    """按文本内容生成可区分的 4 维测试向量。"""
    return [[float(len(text) % 7 + 1), 0.0, 0.0, float(text.count("三"))] for text in texts]


def _config(tmp_path: Path, **overrides: Any) -> Configuration:
    """构造指向临时 LanceDB 目录的测试配置。"""
    values: dict[str, Any] = {
        "embedding_api_key": SecretStr("test-key"),
        "embedding_base_url": "https://embed.example.com/v1",
        "embedding_model": "kinfra-text-embedding-0.6b",
        "embedding_dimension": 4,
        "embedding_batch_size": 2,
        "max_retries": 1,
        "request_timeout": 5,
        "lancedb_uri": str(tmp_path / "lancedb"),
        "lancedb_table": "kb_chunks",
    }
    values.update(overrides)
    return Configuration(**values)


def test_embedding_client_batches_and_orders(tmp_path: Path) -> None:
    """校验分批请求、鉴权头、请求体、按 index 还原顺序与维度。"""
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """模拟腾讯云 /embeddings 响应，并故意打乱 data 顺序。"""
        payload = json.loads(request.content)
        requests.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "body": payload,
            }
        )
        data = [
            {"index": index, "embedding": [0.1 * (index + 1), 0.2, 0.3, 0.4]}
            for index in range(len(payload["input"]))
        ]
        data.reverse()
        return httpx.Response(200, json={"data": data})

    client = EmbeddingClient(_config(tmp_path), transport=httpx.MockTransport(handler))
    vectors = client.embed_texts(["短", "稍长一点", "第三段"])

    assert [len(item["body"]["input"]) for item in requests] == [2, 1]
    assert requests[0]["url"] == "https://embed.example.com/v1/embeddings"
    assert requests[0]["auth"] == "Bearer test-key"
    assert requests[0]["body"]["model"] == "kinfra-text-embedding-0.6b"
    assert len(vectors) == 3
    assert vectors[0][0] == pytest.approx(0.1)
    assert vectors[1][0] == pytest.approx(0.2)
    assert vectors[2][0] == pytest.approx(0.1)


def test_embedding_client_errors(tmp_path: Path) -> None:
    """校验缺少密钥、维度不符与服务端报错时的异常。"""
    without_key = EmbeddingClient(_config(tmp_path, embedding_api_key=SecretStr("")))
    with pytest.raises(EmbeddingError, match="EMBEDDING_API_KEY"):
        without_key.embed_texts(["任意文本"])

    def wrong_dim(request: httpx.Request) -> httpx.Response:
        """返回维度不足的向量。"""
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]})

    bad_dim = EmbeddingClient(
        _config(tmp_path, max_retries=0), transport=httpx.MockTransport(wrong_dim)
    )
    with pytest.raises(EmbeddingError, match="维度"):
        bad_dim.embed_texts(["任意文本"])

    attempts = {"count": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        """前两次返回 500，之后成功。"""
        attempts["count"] += 1
        if attempts["count"] < 2:
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 2.0, 3.0, 4.0]}]})

    retrying = EmbeddingClient(
        _config(tmp_path, max_retries=1, embedding_batch_size=16),
        transport=httpx.MockTransport(flaky),
    )
    result = retrying.embed_texts(["重试一次"])
    assert attempts["count"] == 2 and result == [[1.0, 2.0, 3.0, 4.0]]


def test_ingest_markdown_roundtrip(tmp_path: Path) -> None:
    """校验切块入库、字段完整、重复入库覆盖与相似度检索。"""
    md_path = tmp_path / "sample.md"
    md_path.write_text(MD, encoding="utf-8")
    settings = _config(tmp_path)
    store = LanceVectorStore(settings=settings)
    service = IngestService(settings=settings, embedder=_fake_vectors, store=store)

    progress: list[tuple[int, int]] = []
    result = service.ingest_markdown(
        md_path, progress=lambda done, total: progress.append((done, total))
    )

    assert result.chunks == 3
    assert result.batches == 2
    assert result.total == 3
    assert result.table == "kb_chunks"
    assert progress == [(2, 3), (3, 3)]

    rows = store.ensure_table().to_arrow().to_pylist()
    first = sorted(rows, key=lambda row: row["chunk_index"])[0]
    assert first["text"] == "第一行正文"
    assert first["title"] == "标题一"
    assert first["author"] == "金不换"
    assert first["time"] == "2022-11-05 21:42"
    assert first["source"] == str(md_path.resolve())
    assert first["chunk_index"] == 0
    assert len(first["vector"]) == 4
    assert all("评论区" not in row["text"] for row in rows)

    hits = store.search(_fake_vectors(["第三行正文"])[0], limit=1)
    assert len(hits) == 1
    assert hits[0]["text"] == "第三行正文"
    assert hits[0]["title"] == "标题二"
    assert "_distance" in hits[0]

    again = service.ingest_markdown(md_path)
    assert again.chunks == 3 and again.total == 3
    assert store.source_stats() == {str(md_path.resolve()): 3}

    wrong_dim = LanceVectorStore(uri=str(tmp_path / "lancedb"), dimension=8)
    with pytest.raises(ValueError, match="维度"):
        wrong_dim.ensure_table()


def _write_article(directory: Path, name: str, title: str, body: str) -> Path:
    """在指定目录写入一篇结构合法的 Markdown 文章。"""
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"# {title}\n*原创 作者甲 公众号乙 2026年01月02日 08:05*\n{body}\n",
        encoding="utf-8",
    )
    return path


def test_ingest_directory_moves_success_and_resumes(tmp_path: Path) -> None:
    """校验目录模式递归处理、成功文件移入 success 目录与重跑跳过已完成文件。"""
    docs = tmp_path / "docs"
    _write_article(docs, "a.md", "文章A", "A 正文")
    _write_article(docs, "sub/b.md", "文章B", "B 正文")
    (docs / "success").mkdir(parents=True)
    (docs / "success" / "old.md").write_text("# 旧文章\n*公众号乙 2026年01月01日 00:00*\n旧正文\n", encoding="utf-8")

    settings = _config(tmp_path)
    store = LanceVectorStore(settings=settings)
    service = IngestService(settings=settings, embedder=_fake_vectors, store=store)

    started: list[tuple[str, int, int]] = []
    result = service.ingest_directory(
        docs,
        on_file_start=lambda path, index, total: started.append((path.name, index, total)),
    )

    assert result.files_found == 2
    assert result.files_succeeded == 2
    assert result.failed == []
    assert result.chunks == 2
    assert result.total == 2
    assert result.success_dir == str((docs / "success").resolve())
    assert [item[0] for item in started] == ["a.md", "b.md"]
    assert all(item[2] == 2 for item in started)

    assert not (docs / "a.md").exists()
    assert not (docs / "sub" / "b.md").exists()
    assert (docs / "success" / "a.md").is_file()
    assert (docs / "success" / "sub" / "b.md").is_file()
    assert (docs / "success" / "old.md").is_file()
    assert set(store.source_stats()) == {
        str((docs / "a.md").resolve()),
        str((docs / "sub" / "b.md").resolve()),
    }

    resumed = service.ingest_directory(docs)
    assert resumed.files_found == 0 and resumed.files_succeeded == 0 and resumed.total == 2

    _write_article(docs, "c.md", "文章C", "C 正文")
    continued = service.ingest_directory(docs)
    assert continued.files_found == 1 and continued.files_succeeded == 1
    assert continued.total == 3
    assert (docs / "success" / "c.md").is_file()


def test_ingest_directory_keeps_failed_file(tmp_path: Path) -> None:
    """校验入库失败的文件保留在原目录，修复后重跑只处理剩余文件。"""
    docs = tmp_path / "docs"
    _write_article(docs, "01_good.md", "好文章", "正常正文")
    _write_article(docs, "02_bad.md", "坏文章", "触发BOOM失败")

    def flaky_embedder(texts: list[str]) -> list[list[float]]:
        """遇到包含 BOOM 的文本时抛出异常，模拟接口失败。"""
        if any("BOOM" in text for text in texts):
            raise ValueError("模拟向量接口失败")
        return _fake_vectors(texts)

    settings = _config(tmp_path)
    store = LanceVectorStore(settings=settings)
    service = IngestService(settings=settings, embedder=flaky_embedder, store=store)

    result = service.ingest_directory(docs)

    assert result.files_found == 2
    assert result.files_succeeded == 1
    assert len(result.failed) == 1
    assert result.failed[0][0] == "02_bad.md"
    assert "模拟向量接口失败" in result.failed[0][1]
    assert not (docs / "01_good.md").exists()
    assert (docs / "success" / "01_good.md").is_file()
    assert (docs / "02_bad.md").is_file()
    assert not (docs / "success" / "02_bad.md").exists()
    assert result.total == 1

    fixed = IngestService(settings=settings, embedder=_fake_vectors, store=store)
    retried = fixed.ingest_directory(docs)
    assert retried.files_found == 1 and retried.files_succeeded == 1
    assert retried.failed == []
    assert (docs / "success" / "02_bad.md").is_file()
    assert retried.total == 2

