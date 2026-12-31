"""Markdown 入库服务：切块 → 调用向量接口 → 分批写入 LanceDB。

支持单个文件入库与目录批量入库：目录模式下递归处理所有 ``.md`` 文件，
每个文件入库成功后立即移动到 success 目录（默认 ``<目录>/success`` 并保留相对路径）。
下次运行时 success 目录下的文件会被跳过，因此异常中断后直接重跑即可继续。
入库失败的文件留在原位置，修复后重跑会重新处理。
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.config import Configuration, get_configuration
from app.rag.embedding import EmbeddingClient
from app.rag.vector_store import LanceVectorStore, VectorRecord
from app.utils import MarkdownChunker

__all__ = ["DirectoryIngestResult", "IngestResult", "IngestService"]

Embedder = Callable[[Sequence[str]], list[list[float]]]
ProgressCallback = Callable[[int, int], None]
FileStartCallback = Callable[[Path, int, int], None]


@dataclass(frozen=True, slots=True)
class IngestResult:
    """一次 Markdown 入库的结果统计。"""

    source: str
    chunks: int
    batches: int
    table: str
    total: int


@dataclass(frozen=True, slots=True)
class DirectoryIngestResult:
    """一次目录批量入库的结果统计，failed 为 (相对路径, 错误信息) 列表。"""

    directory: str
    success_dir: str
    files_found: int
    files_succeeded: int
    failed: list[tuple[str, str]]
    chunks: int
    table: str
    total: int


class IngestService:
    """把 Markdown 文件切块、向量化并按来源覆盖写入向量库。"""

    def __init__(
        self,
        *,
        settings: Configuration | None = None,
        embedder: Embedder | None = None,
        store: LanceVectorStore | None = None,
        batch_size: int | None = None,
    ) -> None:
        """装配配置、向量客户端与向量库，可注入替身便于测试。"""
        self.settings = settings or get_configuration()
        self.embedder: Embedder = embedder or EmbeddingClient(self.settings).embed_texts
        self.store = store or LanceVectorStore(settings=self.settings)
        self.batch_size = max(1, batch_size or self.settings.embedding_batch_size)

    def list_markdown_files(
        self,
        directory: str | Path,
        *,
        success_dir: str | Path | None = None,
    ) -> list[Path]:
        """递归列出待处理的 Markdown 文件，跳过 success 目录与隐藏目录。"""
        root = Path(directory).expanduser().resolve()
        if not root.is_dir():
            raise NotADirectoryError(f"目录不存在: {root}")
        done_dir = self._resolve_success_dir(root, success_dir)
        files: list[Path] = []
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() != ".md":
                continue
            resolved = path.resolve()
            if resolved == done_dir or done_dir in resolved.parents:
                continue
            if any(part.startswith(".") for part in resolved.relative_to(root).parts):
                continue
            files.append(resolved)
        return files

    def ingest_markdown(
        self,
        md_path: str | Path,
        *,
        progress: ProgressCallback | None = None,
    ) -> IngestResult:
        """解析 Markdown，逐批向量化写入 LanceDB，并覆盖同一来源的旧数据。"""
        chunks = MarkdownChunker(md_path).chunk()
        source = str(Path(md_path).expanduser().resolve())

        total = len(chunks)
        written = 0
        batches = 0
        source_cleared = False
        for start in range(0, total, self.batch_size):
            batch = chunks[start : start + self.batch_size]
            vectors = self.embedder([item.chunk for item in batch])
            if len(vectors) != len(batch):
                raise ValueError(f"向量数量与文本数量不一致: {len(vectors)} != {len(batch)}")

            records: list[VectorRecord] = []
            for offset, (item, vector) in enumerate(zip(batch, vectors)):
                if len(vector) != self.store.dimension:
                    raise ValueError(
                        f"向量维度不符: 期望 {self.store.dimension}，实际 {len(vector)}"
                    )
                index = start + offset
                records.append(
                    VectorRecord(
                        id=_chunk_id(source, index),
                        text=item.chunk,
                        vector=[float(value) for value in vector],
                        title=item.metadata.title,
                        author=item.metadata.author,
                        time=item.metadata.time,
                        source=source,
                        chunk_index=index,
                    )
                )
            if not source_cleared:
                self.store.delete_source(source)
                source_cleared = True
            written += self.store.add_records(records)
            batches += 1
            if progress is not None:
                progress(written, total)

        if not source_cleared:
            self.store.delete_source(source)

        return IngestResult(
            source=source,
            chunks=written,
            batches=batches,
            table=self.store.table_name,
            total=self.store.count(),
        )

    def ingest_directory(
        self,
        directory: str | Path,
        *,
        success_dir: str | Path | None = None,
        on_file_start: FileStartCallback | None = None,
        progress: ProgressCallback | None = None,
    ) -> DirectoryIngestResult:
        """批量处理目录下的 Markdown，成功的文件移入 success 目录，失败的留在原地。"""
        root = Path(directory).expanduser().resolve()
        if not root.is_dir():
            raise NotADirectoryError(f"目录不存在: {root}")
        done_dir = self._resolve_success_dir(root, success_dir)
        files = self.list_markdown_files(root, success_dir=done_dir)

        succeeded = 0
        failed: list[tuple[str, str]] = []
        chunks = 0
        for index, path in enumerate(files, start=1):
            relative = path.relative_to(root)
            if on_file_start is not None:
                on_file_start(path, index, len(files))

            def forward_progress(done: int, total: int) -> None:
                """把当前文件的向量化进度转发给调用方。"""
                if progress is not None:
                    progress(done, total)

            try:
                result = self.ingest_markdown(path, progress=forward_progress)
                target = done_dir / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(target))
            except Exception as exc:
                failed.append((str(relative), f"{type(exc).__name__}: {exc}"))
                continue
            succeeded += 1
            chunks += result.chunks

        return DirectoryIngestResult(
            directory=str(root),
            success_dir=str(done_dir),
            files_found=len(files),
            files_succeeded=succeeded,
            failed=failed,
            chunks=chunks,
            table=self.store.table_name,
            total=self.store.count(),
        )

    @staticmethod
    def _resolve_success_dir(root: Path, success_dir: str | Path | None) -> Path:
        """解析 success 目录，默认是输入目录下的 success 子目录。"""
        if success_dir is None:
            return (root / "success").resolve()
        return Path(success_dir).expanduser().resolve()


def _chunk_id(source: str, index: int) -> str:
    """由来源路径与块序号生成稳定主键，重复入库结果一致。"""
    return f"{source}#{index}"
