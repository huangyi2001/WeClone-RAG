"""JSONL 合并入库测试：文章判重、向量判重、metadata 字段、失败清理与回填。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

import lancedb
import pyarrow as pa
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.config import Configuration
from app.models import Article, Base
from app.rag.vector_store import LanceVectorStore, VectorRecord
from app.services.article_service import ArticleService, parse_published_at
from app.services.ingest_service import IngestService
from app.utils import parse_jsonl_article


class FakeEmbedder:
    """记录每批文本并返回 2 维向量的向量接口替身，可指定失败文本。"""

    def __init__(self, fail_text: str | None = None) -> None:
        """初始化调用记录与失败触发文本。"""
        self.calls: list[list[str]] = []
        self.fail_text = fail_text

    def __call__(self, texts: Sequence[str]) -> list[list[float]]:
        """返回与文本数量一致的 2 维向量，命中失败文本时抛错。"""
        self.calls.append(list(texts))
        if self.fail_text and any(self.fail_text in text for text in texts):
            raise RuntimeError("模拟向量化失败")
        return [[float(len(text)), float(index)] for index, text in enumerate(texts)]


def _record(index: int, *, nickname: str = "金渐成", **overrides: str) -> dict[str, str]:
    """构造一条 JSONL 文章记录。"""
    title = overrides.pop("title", f"文章{index}")
    publish_time = overrides.pop("publish_time", f"2025年10月0{index}日 07:27")
    markdown = overrides.pop(
        "markdown",
        f"# {title}\n\n*原创 金不换 {nickname} {publish_time}*\n\n第{index}篇正文首行\n第{index}篇正文次行\n",
    )
    record = {
        "md5": f"md5-{index}",
        "title": title,
        "author": "金不换",
        "nickname": nickname,
        "link": f"https://mp.weixin.qq.com/s/{index}",
        "publish_time": publish_time,
        "markdown": markdown,
    }
    record.update(overrides)
    return record


def _write_jsonl(path: Path, records: list[dict[str, str]]) -> Path:
    """把记录列表写成 JSONL 文件并返回路径。"""
    path.write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
        encoding="utf-8",
    )
    return path


async def _create_factory() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """创建共享内存 SQLite 引擎与会话工厂并建表。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _ingest_flow(tmp_path: Path) -> None:
    """校验合并入库、metadata 写入、重复行与重复运行不重复向量化和插入。"""
    engine, factory = await _create_factory()
    store = LanceVectorStore(
        uri=str(tmp_path / "lancedb"),
        table_name="kb_chunks",
        dimension=2,
    )
    embedder = FakeEmbedder()
    service = IngestService(
        settings=Configuration(),
        embedder=embedder,
        store=store,
        batch_size=1,
        session_factory=factory,
    )
    records = [
        _record(1),
        _record(2),
        _record(3, nickname="无往不利", title="别的号文章", publish_time="2025-10-03 07:27"),
        _record(1),
    ]
    path = _write_jsonl(tmp_path / "articles.jsonl", records)
    progress: list[tuple[int, int]] = []
    result = await service.ingest_jsonl(path, progress=lambda done, total: progress.append((done, total)))
    print("首次入库:", result)
    assert result.total == 4
    assert result.inserted_articles == 3 and result.skipped_articles == 1
    assert result.vectorized_articles == 3 and result.skipped_vector_articles == 1
    assert result.chunks == 6 and result.batches == 6
    assert result.failed == []
    assert progress == [(1, 4), (2, 4), (3, 4), (4, 4)]
    assert len(embedder.calls) == 6

    async with factory() as session:
        rows = list((await session.execute(select(Article).order_by(Article.title))).scalars())
        article_total = await ArticleService().count(session)
    assert article_total == 3
    by_title = {row.title: row for row in rows}
    assert by_title["文章1"].account == "金渐成"
    assert by_title["文章1"].link == "https://mp.weixin.qq.com/s/1"
    assert by_title["文章1"].md5 == "md5-1"
    assert by_title["文章1"].content == "第1篇正文首行\n第1篇正文次行"
    assert by_title["别的号文章"].account == "无往不利"

    vector_rows = store.db.open_table("kb_chunks").to_arrow().to_pylist()
    assert len(vector_rows) == 6
    first_rows = [row for row in vector_rows if row["md5"] == "md5-1"]
    assert len(first_rows) == 2
    assert {row["link"] for row in first_rows} == {"https://mp.weixin.qq.com/s/1"}
    assert {row["account"] for row in first_rows} == {"金渐成"}
    assert {row["author"] for row in first_rows} == {"金不换"}
    assert {row["time"] for row in first_rows} == {"2025-10-01 07:27"}
    assert {row["source"] for row in first_rows} == {"articles.jsonl#md5-1"}
    assert sorted(row["chunk_index"] for row in first_rows) == [0, 1]
    assert store.article_exists(md5="md5-2") is True
    assert store.article_exists(md5="missing") is False

    calls_before = len(embedder.calls)
    again = await service.ingest_jsonl(path)
    print("重复入库:", again)
    assert again.inserted_articles == 0 and again.skipped_articles == 4
    assert again.vectorized_articles == 0 and again.skipped_vector_articles == 4
    assert again.chunks == 0 and again.batches == 0 and again.failed == []
    assert len(embedder.calls) == calls_before
    assert store.count() == 6
    assert again.article_total == 3
    await engine.dispose()


def test_ingest_jsonl_dedup_and_metadata(tmp_path: Path) -> None:
    """校验 JSONL 合并入库、判重与 link/md5 元数据落库。"""
    asyncio.run(_ingest_flow(tmp_path))


async def _legacy_identity_flow(tmp_path: Path) -> None:
    """校验旧数据（无 link/md5、账号为空）按公众号标题时间识别为同一篇并回填。"""
    engine, factory = await _create_factory()
    store = LanceVectorStore(uri=str(tmp_path / "legacy_db"), table_name="kb_chunks", dimension=2)
    store.add_records(
        [
            VectorRecord(
                id="old.md#0",
                text="旧文章正文",
                vector=[1.0, 0.0],
                title="旧文章",
                account="",
                author="金不换",
                time="2020-01-02 08:00",
                source="old.md",
                chunk_index=0,
            )
        ]
    )
    async with factory() as session:
        session.add(
            Article(
                account="金渐成",
                title="旧文章",
                author="金不换",
                published_at=parse_published_at("2020-01-02 08:00"),
                content="旧文章正文",
                source="old.md",
            )
        )
        await session.commit()
    record = parse_jsonl_article(
        _record(
            0,
            title="旧文章",
            publish_time="2020年01月02日 08:00",
            md5="old-md5",
            link="https://mp.weixin.qq.com/s/old",
        ),
        source="new.jsonl",
    )
    embedder = FakeEmbedder()
    service = IngestService(
        settings=Configuration(),
        embedder=embedder,
        store=store,
        session_factory=factory,
        articles=ArticleService(),
    )
    path = _write_jsonl(
        tmp_path / "legacy.jsonl",
        [
            {
                "md5": "old-md5",
                "title": "旧文章",
                "author": "金不换",
                "nickname": "金渐成",
                "link": "https://mp.weixin.qq.com/s/old",
                "publish_time": "2020年01月02日 08:00",
                "markdown": "# 旧文章\n\n*原创 金不换 金渐成 2020年01月02日 08:00*\n\n旧文章正文\n",
            }
        ],
    )
    result = await service.ingest_jsonl(path)
    print("旧数据判重:", result)
    assert result.inserted_articles == 0 and result.skipped_articles == 1
    assert result.vectorized_articles == 0 and result.skipped_vector_articles == 1
    assert embedder.calls == []

    matched = store.backfill_article_metadata(
        md5="old-md5",
        link="https://mp.weixin.qq.com/s/old",
        account="金渐成",
        title="旧文章",
        time="2020-01-02 08:00",
    )
    assert matched == 1
    row = store.db.open_table("kb_chunks").to_arrow().to_pylist()[0]
    print("回填后的向量行:", {k: row[k] for k in ("account", "link", "md5", "title", "time")})
    assert row["account"] == "金渐成"
    assert row["link"] == "https://mp.weixin.qq.com/s/old"
    assert row["md5"] == "old-md5"

    async with factory() as session:
        updated = await ArticleService().backfill_metadata(session, [record])
        assert updated == 1
        article_row = (await session.execute(select(Article))).scalars().one()
        assert article_row.link == "https://mp.weixin.qq.com/s/old"
        assert article_row.md5 == "old-md5"
        assert await ArticleService().backfill_metadata(session, [record]) == 0
    await engine.dispose()


def test_ingest_skips_legacy_articles_and_backfills_metadata(tmp_path: Path) -> None:
    """校验旧数据不重复入库且 backfill 方法能补齐 link/md5/空账号。"""
    asyncio.run(_legacy_identity_flow(tmp_path))


async def _failure_cleanup_flow(tmp_path: Path) -> None:
    """校验单篇向量化失败被记录、不插入文章并清理半成品，重跑可续上。"""
    engine, factory = await _create_factory()
    store = LanceVectorStore(uri=str(tmp_path / "fail_db"), table_name="kb_chunks", dimension=2)
    path = _write_jsonl(tmp_path / "fail.jsonl", [_record(1), _record(2, markdown="# 文章2\n\n*原创 金不换 金渐成 2025年10月02日 07:27*\n\n正常正文\n坏行触发失败\n")])
    failing = IngestService(
        settings=Configuration(),
        embedder=FakeEmbedder(fail_text="坏行"),
        store=store,
        batch_size=1,
        session_factory=factory,
    )
    result = await failing.ingest_jsonl(path)
    print("含失败入库:", result)
    assert result.inserted_articles == 1 and result.skipped_articles == 0
    assert len(result.failed) == 1 and result.failed[0][0] == 2
    assert "模拟向量化失败" in result.failed[0][2]
    assert store.count() == 2

    async with factory() as session:
        rows = list((await session.execute(select(Article))).scalars())
        assert [row.title for row in rows] == ["文章1"]
        assert store.article_exists(md5="md5-2") is False

    fixed = IngestService(
        settings=Configuration(),
        embedder=FakeEmbedder(),
        store=store,
        batch_size=1,
        session_factory=factory,
    )
    retry = await fixed.ingest_jsonl(path)
    print("修复后重跑:", retry)
    assert retry.inserted_articles == 1 and retry.skipped_articles == 1
    assert retry.vectorized_articles == 1 and retry.skipped_vector_articles == 1
    assert retry.failed == []
    assert store.count() == 4
    assert store.article_exists(md5="md5-2") is True
    await engine.dispose()


def test_ingest_failure_cleanup_and_retry(tmp_path: Path) -> None:
    """校验向量化失败不插入文章、清理已写入向量并支持重跑续传。"""
    asyncio.run(_failure_cleanup_flow(tmp_path))


async def _missing_time_flow(tmp_path: Path) -> None:
    """校验缺少有效发布时间的记录只记为失败，不插入文章也不调用向量接口。"""
    engine, factory = await _create_factory()
    store = LanceVectorStore(uri=str(tmp_path / "time_db"), table_name="kb_chunks", dimension=2)
    embedder = FakeEmbedder()
    service = IngestService(
        settings=Configuration(),
        embedder=embedder,
        store=store,
        session_factory=factory,
    )
    path = _write_jsonl(
        tmp_path / "missing_time.jsonl",
        [_record(1, publish_time="")],
    )
    result = await service.ingest_jsonl(path)
    print("缺时间记录:", result)
    assert result.inserted_articles == 0 and result.vectorized_articles == 0
    assert len(result.failed) == 1 and "publish_time" in result.failed[0][2]
    assert embedder.calls == [] and store.count() == 0
    async with factory() as session:
        assert await ArticleService().count(session) == 0
    await engine.dispose()


def test_ingest_rejects_missing_publish_time(tmp_path: Path) -> None:
    """校验缺少发布时间的异常记录被跳过并计入失败。"""
    asyncio.run(_missing_time_flow(tmp_path))


def test_vector_store_upgrades_legacy_schema(tmp_path: Path) -> None:
    """校验旧向量表缺少 link/md5 列时自动补列且可写入新字段。"""
    db = lancedb.connect(str(tmp_path / "schema_db"))
    schema = pa.schema(
        [
            pa.field("id", pa.string()),
            pa.field("vector", pa.list_(pa.float32(), 2)),
            pa.field("text", pa.string()),
            pa.field("title", pa.string()),
            pa.field("account", pa.string()),
            pa.field("author", pa.string()),
            pa.field("time", pa.string()),
            pa.field("source", pa.string()),
            pa.field("chunk_index", pa.int64()),
        ]
    )
    table = db.create_table("kb_chunks", schema=schema, mode="overwrite")
    table.add(
        pa.Table.from_pylist(
            [
                {
                    "id": "old#0",
                    "vector": [1.0, 0.0],
                    "text": "旧文本",
                    "title": "旧标题",
                    "account": "旧号",
                    "author": "旧作者",
                    "time": "2020-01-01 00:00",
                    "source": "old.md",
                    "chunk_index": 0,
                }
            ],
            schema=schema,
        )
    )
    store = LanceVectorStore(uri=str(tmp_path / "schema_db"), table_name="kb_chunks", dimension=2)
    upgraded = store.ensure_table()
    print("升级后的 schema:", upgraded.schema.names)
    assert {"link", "md5"} <= set(upgraded.schema.names)
    assert store.add_records(
        [
            VectorRecord(
                id="new#0",
                text="新文本",
                vector=[0.0, 1.0],
                title="新标题",
                account="新号",
                author="新作者",
                time="2025-01-01 00:00",
                source="new.jsonl#new-md5",
                chunk_index=0,
                link="https://example.test/new",
                md5="new-md5",
            )
        ]
    ) == 1
    rows = store.db.open_table("kb_chunks").to_arrow().to_pylist()
    new_row = next(row for row in rows if row["md5"] == "new-md5")
    assert new_row["link"] == "https://example.test/new"
    assert store.article_exists(md5="new-md5") is True
