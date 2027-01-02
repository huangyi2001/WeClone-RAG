"""全局配置：使用哪些模型、请求哪些接口统一由项目根目录的 .env 提供。

``Configuration`` 是普通 ``BaseModel``，通过 ``Configuration.from_env()`` /
``get_configuration()`` 读取 .env（同名环境变量优先）。模型与接口走腾讯云
TokenHub 的 OpenAI 兼容协议，对话与向量共用同一个 base_url。

Agent 侧通过 ``Configuration.runnable_config()`` 拿到 LangChain / LangGraph 的
``RunnableConfig``，节点里用 ``config["configurable"]`` 读取本次运行要用的模型与接口。
密钥只留在 Configuration 里，不放进 RunnableConfig，避免随日志 / trace 外泄。
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, ConfigDict, SecretStr, field_validator
from sqlalchemy.engine import make_url

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"

__all__ = [
    "Configuration",
    "ENV_FILE",
    "PROJECT_ROOT",
    "get_configuration",
    "normalize_database_url",
]


def normalize_database_url(database_url: str) -> str:
    """把 SQLite 相对文件路径补全为基于项目根目录的绝对路径，其他连接串原样返回。"""
    try:
        url = make_url(database_url)
    except Exception:
        return database_url
    if url.get_backend_name() != "sqlite":
        return database_url
    database = url.database
    if not database or database == ":memory:" or database.startswith("file:"):
        return database_url
    path = Path(database).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return url.set(database=str(path)).render_as_string(hide_password=False)


class Configuration(BaseModel):
    """运行时配置：应用参数、模型选型与请求接口。"""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    app_name: str = "WeClone-RAG"
    environment: Literal["dev", "test", "prod"] = "dev"
    debug: bool = True

    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/weclone_rag"

    jwt_secret_key: SecretStr = SecretStr("")
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    llm_provider: str = "tokenhub"
    llm_model: str = "hy4-flash"
    llm_base_url: str = "https://tokenhub.tencentcloudmaas.com/v1"
    llm_api_key: SecretStr = SecretStr("")
    llm_temperature: float = 0

    embedding_provider: str = "tokenhub"
    embedding_model: str = "kinfra-text-embedding-0.6b"
    embedding_base_url: str = "https://tokenhub.tencentcloudmaas.com/v1"
    embedding_api_key: SecretStr = SecretStr("")
    embedding_dimension: int = 1024
    embedding_batch_size: int = 32
    embedding_concurrency: int = 8
    embedding_rpm: int = 280
    embedding_tpm: int = 900_000

    rerank_model: str = ""
    rerank_base_url: str = ""
    rerank_api_key: SecretStr = SecretStr("")

    yuanbao_search_api_key: SecretStr = SecretStr("")
    yuanbao_search_url: str = "https://api.wsa.cloud.tencent.com/SearchPro"
    yuanbao_search_count: int = 5

    lancedb_uri: str = "data/lancedb"
    lancedb_table: str = "kb_chunks"

    request_timeout: float = 60.0
    max_retries: int = 2
    llm_max_retries: int = 1
    llm_circuit_breaker_failures: int = 5
    llm_circuit_breaker_cooldown_seconds: float = 30.0

    chat_max_concurrent: int = 16
    chat_queue_size: int = 80
    chat_queue_timeout_seconds: float = 120.0
    chat_user_max_concurrent: int = 1
    chat_user_max_queued: int = 1
    chat_queue_estimate_seconds: float = 15.0
    chat_turn_timeout_seconds: float = 120.0
    chat_tool_timeout_seconds: float = 30.0
    chat_history_max_turns: int = 6
    article_content_max_chars: int = 15000

    rag_max_concurrent: int = 4
    rag_worker_threads: int = 4
    web_search_max_concurrent: int = 4

    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_pool_timeout: float = 30.0
    db_pool_recycle: int = 1800
    sqlite_busy_timeout_seconds: float = 30.0

    stream_broker_max_streams: int = 300
    stream_broker_retention_seconds: float = 300.0

    startup_warmup: bool = True

    @field_validator("database_url")
    @classmethod
    def _resolve_database_url(cls, value: str) -> str:
        """规范化数据库连接串，让 SQLite 相对路径不依赖启动时的工作目录。"""
        return normalize_database_url(value)

    @classmethod
    def from_env(cls, env_file: str | Path = ENV_FILE) -> "Configuration":
        """读取 .env 并叠加进程环境变量（环境变量优先），空值按未配置处理。"""
        raw: dict[str, str] = {
            key: value for key, value in dotenv_values(env_file).items() if value is not None
        }
        raw.update(os.environ)

        values: dict[str, Any] = {}
        for field_name in cls.model_fields:
            value = raw.get(field_name.upper())
            if value is not None and value != "":
                values[field_name] = value
        return cls(**values)

    def runnable_config(
        self,
        *,
        thread_id: str | None = None,
        **overrides: Any,
    ) -> RunnableConfig:
        """生成传给 Agent 的 RunnableConfig。

        ``overrides`` 可临时覆盖任意可配置项（如 ``model="hy4"``），
        常见用法：``config = settings.runnable_config(thread_id=conversation_id)``。
        """
        configurable: dict[str, Any] = {
            "llm_provider": self.llm_provider,
            "model": self.llm_model,
            "base_url": self.llm_base_url,
            "temperature": self.llm_temperature,
            "embedding_provider": self.embedding_provider,
            "embedding_model": self.embedding_model,
            "embedding_base_url": self.embedding_base_url,
            "embedding_dimension": self.embedding_dimension,
            "rerank_model": self.rerank_model,
            "rerank_base_url": self.rerank_base_url,
            "request_timeout": self.request_timeout,
            "max_retries": self.max_retries,
        }
        configurable.update(overrides)
        if thread_id is not None:
            configurable["thread_id"] = thread_id
        return {"configurable": configurable}


@lru_cache(maxsize=1)
def get_configuration() -> Configuration:
    """进程级单例，避免重复读 .env。"""
    return Configuration.from_env()
