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
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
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

    app_name: str = Field(default="WeClone-RAG", description="应用名称，用于接口文档与日志展示")
    environment: Literal["dev", "test", "prod"] = Field(
        default="dev", description="运行环境：dev / test / prod"
    )
    debug: bool = Field(default=True, description="是否开启调试模式")

    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/weclone_rag",
        description="数据库连接串，支持 PostgreSQL（asyncpg）或 SQLite（aiosqlite）",
    )

    jwt_secret_key: SecretStr = Field(
        default=SecretStr(""), description="JWT 签名密钥，生产环境务必换成随机字符串"
    )
    jwt_algorithm: str = Field(default="HS256", description="JWT 签名算法")
    access_token_expire_minutes: int = Field(default=30, description="access token 有效期（分钟）")
    refresh_token_expire_days: int = Field(default=7, description="refresh token 有效期（天）")

    llm_provider: str = Field(default="tokenhub", description="对话模型服务商")
    llm_model: str = Field(default="hy4-flash", description="对话模型名称")
    llm_base_url: str = Field(
        default="https://tokenhub.tencentcloudmaas.com/v1",
        description="对话模型接口地址，OpenAI 兼容协议",
    )
    llm_api_key: SecretStr = Field(default=SecretStr(""), description="对话模型 API Key")
    llm_temperature: float = Field(default=0, description="对话采样温度，越低回答越稳定")

    embedding_provider: str = Field(default="tokenhub", description="向量模型服务商")
    embedding_model: str = Field(
        default="kinfra-text-embedding-0.6b", description="向量模型名称"
    )
    embedding_base_url: str = Field(
        default="https://tokenhub.tencentcloudmaas.com/v1",
        description="向量接口地址，OpenAI 兼容协议",
    )
    embedding_api_key: SecretStr = Field(default=SecretStr(""), description="向量接口 API Key")
    embedding_dimension: int = Field(
        default=1024, description="向量维度，必须与模型输出维度一致"
    )
    embedding_batch_size: int = Field(default=32, description="单次向量请求的最大文本条数")
    embedding_concurrency: int = Field(default=8, description="向量化时的并发请求数")
    embedding_rpm: int = Field(default=280, description="向量接口每分钟请求次数上限")
    embedding_tpm: int = Field(default=900_000, description="向量接口每分钟 token 数上限")

    rerank_model: str = Field(default="", description="重排序模型名称，留空表示不启用")
    rerank_base_url: str = Field(default="", description="重排序接口地址")
    rerank_api_key: SecretStr = Field(default=SecretStr(""), description="重排序接口 API Key")

    yuanbao_search_api_key: SecretStr = Field(
        default=SecretStr(""), description="腾讯元宝搜索 API Key"
    )
    yuanbao_search_url: str = Field(
        default="https://api.wsa.cloud.tencent.com/SearchPro",
        description="腾讯元宝搜索接口地址",
    )
    yuanbao_search_count: int = Field(default=5, description="每次联网搜索返回的结果条数")

    lancedb_uri: str = Field(
        default="data/lancedb", description="LanceDB 向量库目录，相对路径按项目根目录解析"
    )
    lancedb_table: str = Field(default="kb_chunks", description="文章切片向量表名")

    request_timeout: float = Field(default=60.0, description="单次 HTTP 请求超时（秒）")
    max_retries: int = Field(default=2, description="普通 HTTP 请求失败后的重试次数")
    llm_max_retries: int = Field(default=1, description="对话模型调用失败后的重试次数")
    llm_circuit_breaker_failures: int = Field(
        default=5, description="模型连续失败多少次后触发熔断"
    )
    llm_circuit_breaker_cooldown_seconds: float = Field(
        default=30.0, description="熔断后暂停调用模型的时长（秒）"
    )

    chat_max_concurrent: int = Field(default=16, description="全局同时生成中的对话上限")
    chat_queue_size: int = Field(default=80, description="全局排队等待的对话上限")
    chat_queue_timeout_seconds: float = Field(
        default=120.0, description="排队最长等待时间（秒），超时返回 queue_timeout"
    )
    chat_user_max_concurrent: int = Field(
        default=1, description="单个用户同时生成中的对话上限"
    )
    chat_user_max_queued: int = Field(default=1, description="单个用户同时排队的对话上限")
    chat_queue_estimate_seconds: float = Field(
        default=15.0, description="估算每位排队者所需等待的秒数，用于提示预计等待时间"
    )
    chat_turn_timeout_seconds: float = Field(default=120.0, description="单轮对话生成的总超时（秒）")
    chat_tool_timeout_seconds: float = Field(default=30.0, description="单次工具调用超时（秒）")
    chat_history_max_turns: int = Field(default=6, description="携带给模型的历史对话轮数上限")
    article_content_max_chars: int = Field(
        default=15000, description="单篇文章注入提示词时的最大字符数"
    )

    rag_max_concurrent: int = Field(default=4, description="同时执行的 RAG 检索上限")
    rag_worker_threads: int = Field(default=4, description="RAG 检索专用线程池的线程数")
    web_search_max_concurrent: int = Field(default=4, description="同时执行的联网搜索上限")

    db_pool_size: int = Field(default=10, description="数据库连接池的常驻连接数")
    db_max_overflow: int = Field(default=10, description="连接池允许临时创建的额外连接数")
    db_pool_timeout: float = Field(default=30.0, description="从连接池获取连接的等待超时（秒）")
    db_pool_recycle: int = Field(default=1800, description="连接最大复用时长（秒），到期后重建连接")
    sqlite_busy_timeout_seconds: float = Field(
        default=30.0, description="SQLite 遇到写锁冲突时的等待超时（秒）"
    )

    stream_broker_max_streams: int = Field(
        default=300, description="内存事件总线最多保留的流数量"
    )
    stream_broker_retention_seconds: float = Field(
        default=300.0, description="已关闭流的事件保留时长（秒）"
    )

    startup_warmup: bool = Field(
        default=True, description="启动时是否预热 LanceDB 表句柄与对话图 checkpoint"
    )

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
