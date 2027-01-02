"""LanceDB 向量库封装：建表、按来源写入、删除、统计与相似度检索。

``kb_chunks`` 表字段：id、vector、text、title、account、author、time、source、chunk_index、link、md5。
向量维度由 ``EMBEDDING_DIMENSION`` 决定，已存在的表维度不一致时直接报错。
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import lancedb
import pyarrow as pa

from app.config import PROJECT_ROOT, Configuration, get_configuration

__all__ = ["LanceVectorStore", "OptimizeResult", "VectorIdentities", "VectorRecord"]

VECTOR_COLUMN = "vector"


def _escape_filter(value: str) -> str:
    """转义 LanceDB 过滤条件中的单引号。"""
    return value.replace("'", "''")


@dataclass(frozen=True, slots=True)
class VectorRecord:
    """一条待写入向量库的记录。"""

    id: str
    text: str
    vector: list[float]
    title: str = ""
    account: str = ""
    author: str = ""
    time: str = ""
    source: str = ""
    chunk_index: int = 0
    link: str = ""
    md5: str = ""

    def to_row(self) -> dict[str, Any]:
        """转成 LanceDB 写入用的字典。"""
        return {
            "id": self.id,
            VECTOR_COLUMN: self.vector,
            "text": self.text,
            "title": self.title,
            "account": self.account,
            "author": self.author,
            "time": self.time,
            "source": self.source,
            "chunk_index": self.chunk_index,
            "link": self.link,
            "md5": self.md5,
        }


@dataclass(slots=True)
class VectorIdentities:
    """向量库已有记录的身份键集合，用于入库前一次性预加载并在内存中判重。"""

    md5s: set[str] = field(default_factory=set)
    links: set[str] = field(default_factory=set)
    accounts: set[tuple[str, str, str]] = field(default_factory=set)
    anonymous: set[tuple[str, str]] = field(default_factory=set)

    def contains(
        self,
        *,
        md5: str = "",
        link: str = "",
        account: str = "",
        title: str = "",
        time: str = "",
    ) -> bool:
        """判断一篇文章是否已有向量记录，匹配规则与 article_exists 一致。"""
        if md5 and md5 in self.md5s:
            return True
        if link and link in self.links:
            return True
        if title and time:
            if account and (account, title, time) in self.accounts:
                return True
            if (title, time) in self.anonymous:
                return True
        return False

    def add(
        self,
        *,
        md5: str = "",
        link: str = "",
        account: str = "",
        title: str = "",
        time: str = "",
    ) -> None:
        """把一篇文章的身份写入集合，空 md5 / link 不参与匹配。"""
        if md5:
            self.md5s.add(md5)
        if link:
            self.links.add(link)
        if title and time:
            if account:
                self.accounts.add((account, title, time))
            else:
                self.anonymous.add((title, time))


@dataclass(frozen=True, slots=True)
class OptimizeResult:
    """表执行 optimize 前后的碎片数量与占用空间统计。"""

    table: str
    rows: int
    fragments_before: int
    fragments_after: int
    small_fragments_before: int
    small_fragments_after: int
    bytes_before: int
    bytes_after: int


class LanceVectorStore:
    """基于 LanceDB 的向量库，表位于本地目录 ``LANCEDB_URI``。"""

    def __init__(
        self,
        *,
        uri: str | None = None,
        table_name: str | None = None,
        dimension: int | None = None,
        settings: Configuration | None = None,
    ) -> None:
        """解析库路径、表名与向量维度，连接延迟到首次使用时建立。"""
        settings = settings or get_configuration()
        raw_uri = uri or settings.lancedb_uri
        path = Path(raw_uri).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        self.uri = str(path)
        self.table_name = table_name or settings.lancedb_table
        self.dimension = dimension or settings.embedding_dimension
        self._db: Any | None = None
        self._local = threading.local()
        self._cache_generation = 0

    @property
    def db(self) -> Any:
        """懒加载 LanceDB 连接。"""
        if self._db is None:
            Path(self.uri).mkdir(parents=True, exist_ok=True)
            self._db = lancedb.connect(self.uri)
        return self._db

    def schema(self) -> pa.Schema:
        """返回 kb_chunks 表的 Arrow schema。"""
        return pa.schema(
            [
                pa.field("id", pa.string()),
                pa.field(VECTOR_COLUMN, pa.list_(pa.float32(), self.dimension)),
                pa.field("text", pa.string()),
                pa.field("title", pa.string()),
                pa.field("account", pa.string()),
                pa.field("author", pa.string()),
                pa.field("time", pa.string()),
                pa.field("source", pa.string()),
                pa.field("chunk_index", pa.int64()),
                pa.field("link", pa.string()),
                pa.field("md5", pa.string()),
            ]
        )

    def ensure_table(self, *, overwrite: bool = False) -> Any:
        """确保表存在、维度一致且含 account / link / md5 列，并按线程缓存表句柄。"""
        if overwrite:
            self._cache_generation += 1
            table = self.db.create_table(self.table_name, schema=self.schema(), mode="overwrite")
            self._remember(table)
            return table
        cached = self._cached_table()
        if cached is not None:
            return cached
        if not self.db.table_exists([self.table_name]):
            table = self.db.create_table(self.table_name, schema=self.schema(), mode="overwrite")
            self._remember(table)
            return table
        table = self.db.open_table(self.table_name)
        actual = getattr(table.schema.field(VECTOR_COLUMN).type, "list_size", None)
        if actual != self.dimension:
            raise ValueError(
                f"LanceDB 表 {self.table_name} 的向量维度为 {actual}，与配置的 {self.dimension} 不一致，请先删除旧表或更换表名"
            )
        names = set(table.schema.names)
        missing = [
            pa.field(name, pa.string())
            for name in ("account", "link", "md5")
            if name not in names
        ]
        if missing:
            table.add_columns(missing)
            table = self.db.open_table(self.table_name)
        self._remember(table)
        return table

    def _cached_table(self) -> Any | None:
        """取出当前线程缓存且代数一致的表句柄。"""
        if getattr(self._local, "generation", -1) != self._cache_generation:
            return None
        return getattr(self._local, "table", None)

    def _remember(self, table: Any) -> None:
        """把表句柄记入当前线程缓存。"""
        self._local.table = table
        self._local.generation = self._cache_generation

    def _read_table(self) -> Any:
        """返回读取用表句柄并刷新到最新版本，避免复用句柄看不到外部写入的新数据。"""
        table = self.ensure_table()
        table.checkout_latest()
        return table

    def warmup(self) -> bool:
        """预热向量库：表存在时打开并缓存表句柄，表不存在返回 False。"""
        if not self.exists():
            return False
        self.ensure_table()
        return True

    def delete_source(self, source: str) -> None:
        """删除某个来源的全部旧记录。"""
        table = self.ensure_table()
        table.delete(f"source = '{_escape_filter(source)}'")

    def delete_md5(self, md5: str) -> None:
        """删除指定 md5 文章的全部向量记录。"""
        if not md5:
            return
        table = self.ensure_table()
        table.delete(f"md5 = '{_escape_filter(md5)}'")

    def load_identities(self) -> VectorIdentities:
        """一次性读取表中与判重相关的标量列，构建内存身份集合。"""
        identities = VectorIdentities()
        if not self.exists():
            return identities
        table = self.ensure_table()
        arrow = table.search().select(["md5", "link", "account", "title", "time"]).limit(None).to_arrow()
        columns = arrow.to_pydict()
        for md5, link, account, title, time in zip(
            columns["md5"],
            columns["link"],
            columns["account"],
            columns["title"],
            columns["time"],
        ):
            identities.add(
                md5=md5 or "",
                link=link or "",
                account=account or "",
                title=title or "",
                time=time or "",
            )
        return identities

    def article_exists(
        self,
        *,
        md5: str = "",
        link: str = "",
        account: str = "",
        title: str = "",
        time: str = "",
    ) -> bool:
        """判断同一篇文章是否已有向量记录，依次按 md5、链接与公众号标题时间匹配。"""
        if not self.exists():
            return False
        table = self.ensure_table()
        clauses: list[str] = []
        if md5:
            clauses.append(f"md5 = '{_escape_filter(md5)}'")
        if link:
            clauses.append(f"link = '{_escape_filter(link)}'")
        if title and time:
            identity = (
                f"title = '{_escape_filter(title)}' AND time = '{_escape_filter(time)}'"
            )
            if account:
                identity += (
                    f" AND (account = '{_escape_filter(account)}'"
                    " OR account IS NULL OR account = '')"
                )
            clauses.append(f"({identity})")
        if not clauses:
            return False
        return int(table.count_rows(filter=" OR ".join(clauses))) > 0

    def add_records(self, records: Sequence[VectorRecord]) -> int:
        """向表中追加记录，返回追加条数。"""
        if not records:
            return 0
        table = self.ensure_table()
        data = pa.Table.from_pylist([record.to_row() for record in records], schema=self.schema())
        table.add(data)
        return len(records)

    def replace_source(self, source: str, records: Sequence[VectorRecord]) -> int:
        """按来源覆盖写入：先删旧记录再追加新记录。"""
        self.delete_source(source)
        return self.add_records(records)

    def exists(self) -> bool:
        """判断表是否已存在。"""
        return self.db.table_exists([self.table_name])

    def count(self) -> int:
        """返回表内记录总数，表不存在时返回 0。"""
        if not self.exists():
            return 0
        return int(self.ensure_table().count_rows())

    def optimize(self, *, cleanup_older_than: timedelta | None = None) -> OptimizeResult:
        """合并小碎片并清理旧数据文件，返回优化前后的碎片与体积统计。"""
        table = self.ensure_table()
        before = table.stats()
        table.optimize(cleanup_older_than=cleanup_older_than)
        after = table.stats()
        before_fragments = before.get("fragment_stats") or {}
        after_fragments = after.get("fragment_stats") or {}
        return OptimizeResult(
            table=self.table_name,
            rows=int(after.get("num_rows", 0)),
            fragments_before=int(before_fragments.get("num_fragments", 0)),
            fragments_after=int(after_fragments.get("num_fragments", 0)),
            small_fragments_before=int(before_fragments.get("num_small_fragments", 0)),
            small_fragments_after=int(after_fragments.get("num_small_fragments", 0)),
            bytes_before=int(before.get("total_bytes", 0)),
            bytes_after=int(after.get("total_bytes", 0)),
        )

    def source_stats(self) -> dict[str, int]:
        """按来源统计记录条数。"""
        if not self.exists():
            return {}
        table = self.ensure_table()
        sources = table.to_arrow().column("source").to_pylist()
        return dict(Counter(sources))

    def search(
        self,
        vector: Sequence[float],
        *,
        limit: int = 5,
        where: str | None = None,
    ) -> list[dict[str, Any]]:
        """按向量相似度检索最近邻，返回带 ``_distance`` 的结果行。"""
        if not self.exists():
            return []
        query = self._read_table().search(list(vector)).limit(limit)
        if where:
            query = query.where(where)
        return list(query.to_list())

    def fetch_range(
        self,
        vector: Sequence[float],
        *,
        source: str,
        start: int,
        end: int,
    ) -> list[dict[str, Any]]:
        """取出同一来源中 chunk_index 落在 [start, end] 的记录，按 chunk_index 升序返回。

        LanceDB 的标量过滤查询需附着在向量检索上，这里复用查询向量并借 limit 取全区间行；
        区间内返回的行数由索引范围决定，不关心距离排序。
        """
        if not self.exists() or start > end:
            return []
        where = (
            f"source = '{_escape_filter(source)}' "
            f"AND chunk_index >= {int(start)} AND chunk_index <= {int(end)}"
        )
        rows = list(
            self._read_table()
            .search(list(vector))
            .where(where)
            .limit(end - start + 1)
            .to_list()
        )
        rows.sort(key=lambda row: int(row.get("chunk_index", 0)))
        return rows
