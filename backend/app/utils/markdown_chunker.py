"""Markdown 文章合集解析：按行切块，产出可直接用于向量化的 metadata + chunk。

面向的 Markdown 结构（公众号文章导出合集）：

    # 标题
    *原创 作者 公众号 2022年11月05日 21:42*
    正文行……
    ---
    > 评论区（整段丢弃）
    ---
    # 下一篇标题

公众号名称统一取文件名去掉 ``.md`` 后缀，不再从作者行正则匹配；
作者行兼容三种变体：``*原创 作者 公众号 日期*``、``*作者 公众号 日期*``、
``*公众号 日期*``，解析出的作者名会剔除末尾与文件名相同的公众号名，无独立作者时 author 取公众号名。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from app.utils.markdown_files import account_from_path

__all__ = ["Article", "Chunk", "ChunkMetadata", "MarkdownChunker"]

_AUTHOR_LINE_RE = re.compile(
    r"^\*\s*(?:原创\s+)?(?P<names>[^*]+?)\s+"
    r"(?P<date>\d{4}\s*[-年]\s*\d{1,2}\s*[-月]\s*\d{1,2}\s*日?)"
    r"\s+(?P<clock>\d{1,2}:\d{2})\s*\*$"
)


def _normalize_time(date_part: str, clock: str) -> str:
    """把 2022年11月05日 21:42 / 2025-10-02 07:27 统一成 YYYY-MM-DD HH:MM。"""
    year, month, day = (int(part) for part in re.findall(r"\d+", date_part))
    hour, minute = (int(part) for part in clock.split(":"))
    return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}"


@dataclass(frozen=True, slots=True)
class ChunkMetadata:
    """向量化时随 chunk 一起写入的元数据：标题、公众号、作者、时间。"""

    title: str
    account: str
    author: str
    time: str

    def to_dict(self) -> dict[str, str]:
        """转成只含 title / account / author / time 的字典。"""
        return {
            "title": self.title,
            "account": self.account,
            "author": self.author,
            "time": self.time,
        }


@dataclass(frozen=True, slots=True)
class Chunk:
    """一条待向量化的数据：metadata + 一行正文。"""

    metadata: ChunkMetadata
    chunk: str

    def to_dict(self) -> dict[str, Any]:
        """转成可直接序列化或写入向量库的字典。"""
        return {"metadata": self.metadata.to_dict(), "chunk": self.chunk}


@dataclass(frozen=True, slots=True)
class Article:
    """一篇完整文章：标题、公众号、作者、发布时间与正文全文。"""

    title: str
    account: str
    author: str
    time: str
    content: str

    def to_dict(self) -> dict[str, str]:
        """转成可直接序列化或打印的字典。"""
        return {
            "title": self.title,
            "account": self.account,
            "author": self.author,
            "time": self.time,
            "content": self.content,
        }


class MarkdownChunker:
    """传入 Markdown 文件路径，按「一行一个 chunk」切出向量化数据。

    - 以 `# 标题` 为文章边界，逐篇解析；
    - 丢弃 `---` 分隔线及其后的评论区（`>` 开头的行）；
    - 丢弃标题行、作者行与空行；
    - 每行正文作为一个 chunk，共享所在文章的 metadata（title / account / author / time）；
    - 公众号名取文件名去掉 ``.md`` 后缀。
    """

    def __init__(self, md_path: str | Path) -> None:
        """校验并保存 Markdown 文件路径，并以文件名解析公众号名。"""
        self.md_path = Path(md_path).expanduser()
        if not self.md_path.is_file():
            raise FileNotFoundError(f"Markdown 文件不存在: {self.md_path}")
        self.account = account_from_path(self.md_path)

    def chunk(self) -> list[Chunk]:
        """返回全部 chunk（按原文顺序）。"""
        return list(self.iter_chunks())

    def iter_chunks(self) -> Iterator[Chunk]:
        """流式产出 chunk，适合逐批写入向量库。"""
        for title, block in self._iter_articles():
            metadata = self._build_metadata(title, block)
            for line in block:
                text = line.strip()
                if text.startswith("---"):
                    break
                if not text or text.startswith(">") or _AUTHOR_LINE_RE.match(text):
                    continue
                yield Chunk(metadata=metadata, chunk=text)

    def articles(self) -> list[Article]:
        """返回全部完整文章（按原文顺序）。"""
        return list(self.iter_articles())

    def iter_articles(self) -> Iterator[Article]:
        """流式产出完整文章，正文不含标题行、作者行、分隔线与评论区。"""
        for title, block in self._iter_articles():
            author, published_at = self._parse_header(block)
            lines: list[str] = []
            for line in block:
                text = line.strip()
                if text.startswith("---"):
                    break
                if not text or text.startswith(">") or _AUTHOR_LINE_RE.match(text):
                    continue
                lines.append(text)
            yield Article(
                title=title,
                account=self.account,
                author=author,
                time=published_at,
                content="\n".join(lines),
            )

    def _iter_articles(self) -> Iterator[tuple[str, list[str]]]:
        """按 `# 标题` 把文件切成若干篇文章，返回 (标题, 正文行列表)。"""
        title: str | None = None
        block: list[str] = []
        with self.md_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for raw_line in fh:
                line = raw_line.rstrip("\r\n")
                if line.startswith("# "):
                    if title is not None:
                        yield title, block
                    title = line[2:].strip()
                    block = []
                elif title is not None:
                    block.append(line)
        if title is not None:
            yield title, block

    def _build_metadata(self, title: str, block: list[str]) -> ChunkMetadata:
        """从文章块中解析作者行，组装该篇的 metadata。"""
        author, published_at = self._parse_header(block)
        return ChunkMetadata(
            title=title,
            account=self.account,
            author=author,
            time=published_at,
        )

    def _parse_header(self, block: list[str]) -> tuple[str, str]:
        """从文章块解析作者行，返回 (作者, 发布时间)，公众号名取文件名。"""
        author = ""
        published_at = ""
        for line in block:
            matched = _AUTHOR_LINE_RE.match(line.strip())
            if matched is None:
                continue
            names = matched["names"].split()
            if names and names[-1] == self.account:
                names = names[:-1]
            author = " ".join(names) or self.account
            published_at = _normalize_time(matched["date"], matched["clock"])
            break
        return author, published_at
