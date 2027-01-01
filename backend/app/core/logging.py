"""loguru 日志初始化：统一输出格式，用于打印关键执行进度。"""

from __future__ import annotations

import sys

from loguru import logger

__all__ = ["logger", "setup_logging"]

_LOG_FORMAT = (
    "<green>{time:HH:mm:ss}</green> | <level>{level: <7}</level> | "
    "<cyan>{module}</cyan> - {message}"
)
_configured = False


def setup_logging(*, level: str = "INFO") -> None:
    """把 loguru 输出到 stderr 并统一格式，重复调用只生效一次。"""
    global _configured
    if _configured:
        return
    logger.remove()
    logger.add(sys.stderr, level=level, format=_LOG_FORMAT)
    _configured = True
