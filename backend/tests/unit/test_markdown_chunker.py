"""MarkdownChunker 测试：合成样例校验解析规则，真实 Markdown 文件校验切块结果。

直接运行：``PYTHONPATH=backend python3 -m pytest backend/tests/unit/test_markdown_chunker.py -s``
只需修改下方 ``SAMPLE_MD`` 路径即可复用。
"""

from __future__ import annotations

import os
import time
from collections import Counter
from pathlib import Path

import pytest

from app.utils import Chunk, ChunkMetadata, MarkdownChunker, account_from_path

SAMPLE_MD = Path(os.environ.get("MARKDOWN_SAMPLE", "/Users/huangyi/Downloads/[金渐成](20261017).md"))

SYNTHETIC_MD = """# 第一篇
*原创 金不换 金渐成 2022年11月05日 21:42*
第一行正文
第二行正文

---
> 评论区第一行
> 评论区第二行
---
# 第二篇
*天玑 金渐成 2024-10-22 21:12*
只有一行正文
"""


def _write_md(tmp_path: Path, content: str, name: str = "金渐成.md") -> Path:
    """把构造的 Markdown 内容写入临时文件并返回路径。"""
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def sample_chunker() -> MarkdownChunker:
    """构造真实样例文件的切块器，文件缺失时跳过相关用例。"""
    if not SAMPLE_MD.is_file():
        pytest.skip(f"样例文件不存在，请修改测试顶部的 SAMPLE_MD 路径: {SAMPLE_MD}")
    return MarkdownChunker(SAMPLE_MD)


def test_synthetic_rules(tmp_path: Path) -> None:
    """校验分篇、评论丢弃、空行过滤与按行切块规则。"""
    chunks = MarkdownChunker(_write_md(tmp_path, SYNTHETIC_MD)).chunk()
    print("\n[synthetic] chunk 列表:")
    for item in chunks:
        print(" ", item.to_dict())

    assert [item.chunk for item in chunks] == ["第一行正文", "第二行正文", "只有一行正文"]

    first, second = chunks[0], chunks[2]
    assert first.metadata == ChunkMetadata(
        title="第一篇", account="金渐成", author="金不换", time="2022-11-05 21:42"
    )
    assert second.metadata == ChunkMetadata(
        title="第二篇", account="金渐成", author="天玑", time="2024-10-22 21:12"
    )

    for item in chunks:
        assert set(item.metadata.to_dict()) == {"title", "account", "author", "time"}
        assert not item.chunk.startswith((">", "#", "---"))
        assert "*" not in item.chunk


def test_author_variants_and_missing_file(tmp_path: Path) -> None:
    """校验作者行变体、时间归一化与路径不存在时的报错。"""
    content = (
        "# A\n*金渐成 2025-10-02 07:27*\n正文A\n"
        "# B\n*原创 大玑玑 金渐成 2023年1月3日 9:05*\n正文B\n"
    )
    chunks = MarkdownChunker(_write_md(tmp_path, content)).chunk()
    print("\n[author variants]", [(c.metadata.author, c.metadata.time) for c in chunks])

    assert [c.metadata.author for c in chunks] == ["金渐成", "大玑玑"]
    assert [c.metadata.time for c in chunks] == ["2025-10-02 07:27", "2023-01-03 09:05"]

    with pytest.raises(FileNotFoundError):
        MarkdownChunker(tmp_path / "not-exist.md")


def test_account_comes_from_filename(tmp_path: Path) -> None:
    """校验公众号名只取文件名去掉 .md 后缀，不受作者行里的公众号名影响。"""
    content = "# A\n*原创 天玑 别的号 2025-10-02 07:27*\n正文\n"
    chunker = MarkdownChunker(_write_md(tmp_path, content, name="无往不利.md"))
    print("\n[account]", chunker.account, chunker.chunk()[0].to_dict())

    assert chunker.account == "无往不利"
    metadata = chunker.chunk()[0].metadata
    assert metadata.account == "无往不利"
    assert metadata.author == "天玑 别的号"
    assert chunker.articles()[0].account == "无往不利"
    assert account_from_path(tmp_path / "带点.名称.md") == "带点.名称"
    assert account_from_path(tmp_path / "无后缀") == "无后缀"


def test_iter_chunks_is_lazy_stream(sample_chunker: MarkdownChunker) -> None:
    """校验 iter_chunks 惰性产出首条 Chunk。"""
    iterator = sample_chunker.iter_chunks()
    first = next(iterator)
    print(f"\n[iter] first chunk: {first.to_dict()}")
    assert isinstance(first, Chunk)
    assert first.metadata.title and first.metadata.account and first.metadata.time


def test_sample_file_chunks(sample_chunker: MarkdownChunker) -> None:
    """对真实样例文件全量切块，打印统计并校验输出不变量。"""
    started = time.perf_counter()
    chunks = sample_chunker.chunk()
    elapsed = time.perf_counter() - started

    authors = Counter(item.metadata.author for item in chunks)
    accounts = {item.metadata.account for item in chunks}
    titles = {item.metadata.title for item in chunks}
    print(f"\n[sample] file={sample_chunker.md_path}")
    print(f"[sample] chunks={len(chunks)} articles={len(titles)} elapsed={elapsed:.3f}s")
    print(f"[sample] account={sample_chunker.account}")
    print(f"[sample] author distribution={dict(authors.most_common())}")
    print(f"[sample] first={chunks[0].to_dict()}")
    print(f"[sample] last ={chunks[-1].to_dict()}")

    assert chunks, "样例文件应至少切出一个 chunk"
    assert all(item.chunk.strip() for item in chunks)
    assert all(not item.chunk.startswith((">", "#", "---")) for item in chunks)
    assert all(
        set(item.metadata.to_dict()) == {"title", "account", "author", "time"}
        for item in chunks
    )
    assert accounts == {sample_chunker.account}
    assert all(item.metadata.title for item in chunks)
    assert all(item.metadata.author for item in chunks)
    assert all(len(item.metadata.time) == 16 for item in chunks if item.metadata.time)

    print("[sample] 所有断言通过")
