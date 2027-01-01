"""Markdown 文件扫描与 success 目录处理，向量入库与文章入库共用。"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path

__all__ = ["account_from_path", "iter_markdown_files", "move_to_success", "resolve_success_dir"]


def account_from_path(path: str | Path) -> str:
    """取文件名去掉 .md 后缀作为公众号名称。"""
    return Path(path).expanduser().stem


def resolve_success_dir(
    root: str | Path,
    success_dir: str | Path | None,
    *,
    default_name: str = "success",
) -> Path:
    """解析 success 目录，默认是输入目录下的指定子目录。"""
    root_path = Path(root).expanduser().resolve()
    if success_dir is None:
        return (root_path / default_name).resolve()
    return Path(success_dir).expanduser().resolve()


def iter_markdown_files(
    directory: str | Path,
    *,
    exclude_dirs: Sequence[str | Path] = (),
) -> list[Path]:
    """递归列出目录下待处理的 Markdown 文件，跳过隐藏目录与排除目录。"""
    root = Path(directory).expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"目录不存在: {root}")
    excluded = [Path(item).expanduser().resolve() for item in exclude_dirs]
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() != ".md":
            continue
        resolved = path.resolve()
        if any(resolved == done or done in resolved.parents for done in excluded):
            continue
        if any(part.startswith(".") for part in resolved.relative_to(root).parts):
            continue
        files.append(resolved)
    return files


def move_to_success(path: str | Path, root: str | Path, done_dir: str | Path) -> Path:
    """把已处理的文件移动到 success 目录，保留相对路径，返回新路径。"""
    source = Path(path).expanduser().resolve()
    root_path = Path(root).expanduser().resolve()
    target = Path(done_dir).expanduser().resolve() / source.relative_to(root_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    return target
