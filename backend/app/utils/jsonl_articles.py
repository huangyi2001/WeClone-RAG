"""JSONL 公众号文章解析：一行 JSON 对应一篇文章，解析元数据与正文切块。"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "JsonlArticle",
    "iter_jsonl_articles",
    "iter_jsonl_files",
    "normalize_publish_time",
    "parse_jsonl_article",
    "parse_markdown_body",
]

_AUTHOR_LINE_RE = re.compile(
    r"^\*\s*(?:原创\s+)?[^*]+?\s+"
    r"\d{4}\s*[-年]\s*\d{1,2}\s*[-月]\s*\d{1,2}\s*日?\s+\d{1,2}:\d{2}\s*\*$"
)
_TIME_RE = re.compile(
    r"^\s*(\d{4})\s*[-年/]\s*(\d{1,2})\s*[-月/]\s*(\d{1,2})\s*日?\s+(\d{1,2}):(\d{2})\s*$"
)


@dataclass(frozen=True, slots=True)
class JsonlArticle:
    """一行 JSON 解析出的一篇文章：元数据、正文与按行切出的 chunk。"""

    md5: str
    title: str
    author: str
    account: str
    link: str
    time: str
    content: str
    chunks: tuple[str, ...]
    source: str

    def to_dict(self) -> dict[str, Any]:
        """转成便于打印与测试断言的字典。"""
        return {
            "md5": self.md5,
            "title": self.title,
            "author": self.author,
            "account": self.account,
            "link": self.link,
            "time": self.time,
            "content": self.content,
            "chunks": list(self.chunks),
            "source": self.source,
        }


def normalize_publish_time(value: str) -> str:
    """把 2022年11月05日 21:42 / 2024-10-22 21:12 统一成 YYYY-MM-DD HH:MM，空值返回空串。"""
    text = str(value or "").strip()
    if not text:
        return ""
    matched = _TIME_RE.match(text)
    if matched is None:
        return ""
    year, month, day, hour, minute = (int(part) for part in matched.groups())
    return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}"


def parse_markdown_body(markdown: str) -> tuple[str, ...]:
    """沿用原 Markdown 的一行切块：每行非空正文一个 chunk，丢弃标题行、作者行、分隔线后的评论区与空行。"""
    chunks: list[str] = []
    for raw in str(markdown or "").splitlines():
        text = raw.strip()
        if text.startswith("---"):
            break
        if (
            not text
            or text.startswith("# ")
            or text.startswith(">")
            or _AUTHOR_LINE_RE.match(text)
        ):
            continue
        chunks.append(text)
    return tuple(chunks)


def parse_jsonl_article(record: Mapping[str, Any], *, source: str) -> JsonlArticle:
    """把单行 JSON 对象解析成 JsonlArticle，公众号取 nickname 字段。"""
    if not isinstance(record, Mapping):
        raise ValueError("每行 JSON 必须是对象")
    markdown = str(record.get("markdown") or "")
    md5 = str(record.get("md5") or "").strip() or hashlib.md5(markdown.encode("utf-8")).hexdigest()
    title = str(record.get("title") or "").strip()
    account = str(record.get("nickname") or "").strip()
    if not title:
        raise ValueError("缺少 title 字段")
    if not account:
        raise ValueError("缺少 nickname 字段")
    chunks = parse_markdown_body(markdown)
    return JsonlArticle(
        md5=md5,
        title=title,
        author=str(record.get("author") or "").strip(),
        account=account,
        link=str(record.get("link") or "").strip(),
        time=normalize_publish_time(str(record.get("publish_time") or "")),
        content="\n".join(chunks),
        chunks=chunks,
        source=source,
    )


def iter_jsonl_articles(jsonl_path: str | Path) -> Iterator[tuple[int, JsonlArticle]]:
    """逐行读取 JSONL 文件并产出 (行号, 文章)，空行跳过，解析错误带行号抛出。"""
    path = Path(jsonl_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"JSONL 文件不存在: {path}")
    with path.open("r", encoding="utf-8", errors="ignore") as fh:
        for line_no, raw in enumerate(fh, start=1):
            text = raw.strip()
            if not text:
                continue
            try:
                record = json.loads(text)
                article = parse_jsonl_article(record, source=path.name)
            except ValueError as exc:
                raise ValueError(f"第 {line_no} 行解析失败: {exc}") from exc
            yield line_no, article


def iter_jsonl_files(target: str | Path) -> list[Path]:
    """返回单个 JSONL 文件或目录下递归找到的全部 .jsonl 文件，跳过隐藏目录。"""
    path = Path(target).expanduser().resolve()
    if path.is_file():
        return [path]
    if not path.is_dir():
        raise FileNotFoundError(f"路径不存在: {path}")
    files: list[Path] = []
    for item in sorted(path.rglob("*.jsonl")):
        if not item.is_file():
            continue
        if any(part.startswith(".") for part in item.relative_to(path).parts):
            continue
        files.append(item)
    return files
