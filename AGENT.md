# AGENT.md

本文件面向在本仓库工作的 AI Agent 与协作者：说明项目结构、当前状态、技术选型与硬性约定。动手改代码前先读一遍。

## 项目简介

WeClone-RAG 是一个 Agent 对话项目：RAG 知识库 + 流式对话 + 用户鉴权 + LangGraph checkpoint + 长期记忆。Python 后端，独立前端。

## 当前状态

已完成：

- 目录骨架（`backend/`、`frontend/`、`data/`、`scripts/`、`docs/`）
- `backend/app/utils/markdown_chunker.py`：Markdown 文章合集按行切块
- `backend/app/config.py`、根目录 `.env` 与 `.env.example`
- 用户与鉴权纵向切片：ORM 模型、请求响应模型、密码哈希与 JWT、auth_service、依赖注入、`/api/v1/auth/*` 与 `/api/v1/users/me` 路由、FastAPI 入口 `main.py`
- 鉴权集成测试 `backend/tests/integration/test_auth.py`（SQLite 内存库 + httpx，覆盖注册 / 登录 / 刷新轮换 / 登出）
- 向量入库与查询链路：`backend/app/rag/embedding.py`（腾讯云 TokenHub `/embeddings` 客户端）、`backend/app/rag/vector_store.py`（LanceDB 封装）、`backend/app/services/ingest_service.py`（切块 → 向量化 → 写入）、`backend/app/services/rag_service.py`（查询向量化 → 近邻检索）、`backend/app/cli.py`（Typer 命令行 `ingest` / `rag_query` / `stats`）
- `pyproject.toml`（依赖、pytest `pythonpath`、`weclone` 命令入口）、`backend/tests/conftest.py`
- 单元测试 `backend/tests/unit/test_markdown_chunker.py`、`backend/tests/unit/test_ingest.py`

尚未创建：`docker-compose.yml`、`alembic.ini`、`Makefile`、`README.md`，以及 agents / streaming / memory / 前端页面等实现、数据库迁移。

没有虚拟环境，依赖装在全局 `python3`（3.13）。运行或验证后端代码：

```bash
python3 -m pytest backend/tests -q
python3 backend/app/cli.py ingest "/path/to/xxx.md"
python3 backend/app/cli.py ingest "/path/to/md_directory"
python3 backend/app/cli.py rag_query "查询文本" -k 5
python3 backend/app/cli.py stats
PYTHONPATH=backend python3 -c "from app.main import app; print([r.path for r in app.routes])"
```

## 技术选型

- 后端：FastAPI + SQLAlchemy 2.0 async + Alembic + Pydantic v2
- Agent：LangGraph，checkpoint 用 AsyncPostgresSaver，运行期配置走 RunnableConfig
- 流式：Redis Streams，producer 写事件、consumer 读事件并经 SSE 下发给前端
- 存储：PostgreSQL（业务表、checkpoint、长期记忆，驱动 asyncpg）、Redis（Stream、缓存、限流）、LanceDB（本地向量库，目录 `LANCEDB_URI`，表 `kb_chunks` 与 `memories`）
- 鉴权：JWT（PyJWT，HS256，access + refresh），密码 bcrypt 哈希，refresh token 按 jti 落库并轮换，依赖注入 `get_current_user`
- 模型：腾讯云 TokenHub，OpenAI 兼容协议，base_url 统一为 `https://tokenhub.tencentcloudmaas.com/v1`
  - 对话：`hy4-flash`（Hy4.1 flash，1M 上下文）
  - 向量：`kinfra-text-embedding-0.6b`（固定 1024 维），高质量检索可换 `kinfra-text-embedding-4b`（2560 维，需同步改 `EMBEDDING_DIMENSION`）
- 前端：React + Vite + TypeScript

## 目录结构

```
backend/app/
├── api/v1/          接口层（auth / users 已实现）
├── schemas/         Pydantic 请求响应模型
├── services/        服务层，承载业务编排
├── agents/          LangGraph：state / graph / nodes / tools / prompts / checkpoint
├── streaming/       SSE 协议、producer、consumer
├── rag/             向量接口客户端 embedding.py 与 LanceDB 封装 vector_store.py
├── memory/          长期记忆抽取、存储、召回
├── models/          SQLAlchemy ORM
├── core/            基础设施：security / db / exceptions（redis / llm / rate_limit 待建）
├── workers/         后台任务：ingest_worker / memory_worker
├── utils/           辅助模块（当前含 MarkdownChunker）
├── dependencies.py  get_db / get_current_user
├── cli.py           命令行工具（ingest / stats）
├── config.py        Configuration 配置类
└── main.py          FastAPI 入口
backend/tests/       unit / integration，conftest.py 负责把 backend 加入 sys.path
frontend/src/        pages / features(auth, chat, knowledge, memory) / lib / components / stores / hooks / types / styles
data/                本地数据（uploads / pg / redis / lancedb），不入库
scripts/  docs/
```

## 架构约定

- 不设 repositories 层：简单的查询或 CRUD 直接在 api 处理函数或 service 内用 SQLAlchemy `session` 完成，只有多步骤的业务编排放到 services；api 层保持薄，复杂逻辑不写进 api。
- 服务层抛 `AppError` 子类（`core/exceptions.py`），`main.py` 的处理器统一返回 `{"code": "...", "message": "..."}`。
- Agent 不直连数据库：只读写 state，外部能力通过 tools 或 service 获取。
- checkpoint 与长期记忆分开存储，不混用；checkpoint 的 `thread_id` 取 `conversation_id`。
- 长期记忆在对话结束后由 memory_service 异步抽取，下一轮对话召回注入，不参与 RAG 引用展示。
- RAG 与长期记忆共用 LanceDB，但分表：`kb_chunks`、`memories`。
- 流式对话：chat_service 启动后台任务跑图并写 Redis Stream，SSE 接口只负责消费转发，支持 `last_id` 断线续传与取消生成。
- 所有会话、知识库、记忆查询必须带 `user_id` 条件，避免越权。

## 鉴权设计

- 表：`users`（id UUID、username、email、hashed_password、nickname、is_active、is_superuser、last_login_at、时间戳）、`refresh_tokens`（jti 唯一、user_id 外键级联删除、expires_at、revoked_at）。
- 令牌：access / refresh 均为 HS256 JWT，payload 为 `sub`（用户 ID）、`jti`、`type`、`iat`、`exp`。
- 刷新轮换：`/auth/refresh` 校验 jti 未吊销后吊销旧记录并签发新的一对 token；重放旧 refresh 返回 401 `invalid_refresh_token`。
- 登出：`/auth/logout` 按 jti 吊销 refresh token（幂等，204，无效 token 也返回 204）。
- 错误码：`invalid_credentials` 401、`not_authenticated` 401、`invalid_token` / `token_expired` / `invalid_token_type` 401、`invalid_refresh_token` 401、`user_disabled` 403、`username_exists` / `email_exists` 409。
- 校验规则：username 2-32 位字母数字下划线；password 8-72 位（bcrypt 上限 72 字节）；email 会小写归一化；login 的 `account` 支持用户名或邮箱。

## 接口一览

| 方法 | 路径 | 说明 | 成功响应 |
|---|---|---|---|
| POST | `/api/v1/auth/register` | 注册 | 201 `UserRead` |
| POST | `/api/v1/auth/login` | 登录，body `{account, password}` | 200 `TokenResponse` |
| POST | `/api/v1/auth/refresh` | 刷新并轮换，body `{refresh_token}` | 200 `TokenResponse` |
| POST | `/api/v1/auth/logout` | 登出吊销，body `{refresh_token}` | 204 |
| GET | `/api/v1/users/me` | 当前登录用户，需 `Authorization: Bearer <access>` | 200 `UserRead` |

`TokenResponse`：`{access_token, refresh_token, token_type="bearer", expires_in}`，`expires_in` 为 access token 秒数。

## 配置与 .env

- `.env` 位于仓库根目录，已加入 `.gitignore`；`.env.example` 入库作为模板。不要把真实密钥写进入库文件。
- `Configuration` 继承 `pydantic.BaseModel`，不是 BaseSettings。通过 `Configuration.from_env()` 或 `get_configuration()` 读取 `.env` 并叠加同名环境变量，环境变量优先，空值视为未配置。
- 密钥字段类型为 `SecretStr`，用 `.get_secret_value()` 取值，不打印、不写日志。
- 配置项：`app_name`、`environment`、`debug`、`database_url`、`jwt_secret_key`、`jwt_algorithm`、`access_token_expire_minutes`、`refresh_token_expire_days`、`llm_*`、`embedding_*`（含 `embedding_batch_size`）、`rerank_*`、`lancedb_uri`（相对路径基于仓库根目录解析）、`lancedb_table`、`request_timeout`、`max_retries`。`JWT_SECRET_KEY` 为空时签发 / 校验 token 会抛 RuntimeError。
- Agent 侧配置统一用 `get_configuration().runnable_config(thread_id=..., **overrides)` 生成 `RunnableConfig`，节点从 `config["configurable"]` 取值。可配置项：`llm_provider`、`model`、`base_url`、`temperature`、`embedding_provider`、`embedding_model`、`embedding_base_url`、`embedding_dimension`、`rerank_model`、`rerank_base_url`、`request_timeout`、`max_retries`。api_key 不进 RunnableConfig。
- 新增模型或接口参数时只改 `Configuration` 字段、`.env`、`.env.example`，不在业务代码里硬编码模型名、base_url 或密钥。
- 依赖：`pydantic`、`python-dotenv`、`pyjwt`、`bcrypt`、`email-validator`、`sqlalchemy[asyncio]`（含 greenlet）、`asyncpg`、`httpx`、`lancedb`、`pyarrow`、`typer`、`fastapi`；测试额外用 `aiosqlite`、`pytest`。不需要 `pydantic-settings`。

## 已有模块

### app.config

- `Configuration`：字段与默认值见 `backend/app/config.py`
- `get_configuration()`：进程级单例
- `Configuration.runnable_config(thread_id=None, **overrides) -> RunnableConfig`

### app.core.security

- `hash_password(password)` / `verify_password(password, hashed_password)`：bcrypt
- `create_access_token(user_id)`：返回 access JWT
- `create_refresh_token(user_id)`：返回 `RefreshTokenIssue(token, jti, expires_at)`
- `decode_token(token, expected_type=None, verify_expiration=True)`：返回 `TokenPayload(user_id, jti, type, expires_at)`，失败抛 `UnauthorizedError`

### app.core.db / app.dependencies

- `get_engine()` / `get_session_factory()`：异步引擎与会话工厂，惰性创建
- `get_db()`：FastAPI 依赖，产出 `AsyncSession`；测试用 `app.dependency_overrides[get_db]` 替换
- `get_current_user()`：解析 Bearer access token 并加载用户

### app.services.auth_service

- `register_user(session, username, email, password, nickname=None) -> User`
- `login(session, account, password) -> TokenResponse`
- `refresh_tokens(session, refresh_token) -> TokenResponse`
- `logout(session, refresh_token) -> None`

### app.utils.MarkdownChunker

- `MarkdownChunker(md_path)`，文件不存在抛 `FileNotFoundError`
- `.chunk() -> list[Chunk]`；`.iter_chunks()` 流式产出
- `Chunk(metadata=ChunkMetadata(title, author, time), chunk=str)`，`to_dict()` 输出 `{"metadata": {...}, "chunk": "..."}`
- 规则：`# 标题` 划分文章；`---` 及其后的评论区（`>` 行）丢弃；空行、标题行、作者行不入块；一行正文一个 chunk；metadata 只有 title / author / time，time 归一化为 `YYYY-MM-DD HH:MM`
- 作者行兼容三种写法：`*原创 作者 公众号 日期*`、`*作者 公众号 日期*`、`*公众号 日期*`，无独立作者时 author 取公众号名
- 样例数据 `/Users/huangyi/Downloads/[金渐成](20261017).md`：467 篇有正文 → 19857 个 chunk

### app.rag.EmbeddingClient

- `EmbeddingClient(settings=None, *, transport=None)`：读配置，接口为 `POST {embedding_base_url}/embeddings`（OpenAI 兼容），`Authorization: Bearer <EMBEDDING_API_KEY>`
- `.embed_texts(texts) -> list[list[float]]`：按 `embedding_batch_size` 分批请求，按响应 `index` 还原顺序，校验数量与 `embedding_dimension`；失败按 `max_retries` 重试
- 失败抛 `EmbeddingError`；`EMBEDDING_API_KEY` 为空直接报错

### app.rag.LanceVectorStore

- `LanceVectorStore(uri=None, table_name=None, dimension=None, settings=None)`：默认取 `lancedb_uri` / `lancedb_table` / `embedding_dimension`，相对路径按仓库根目录解析
- `kb_chunks` 表 schema：`id`、`vector`（fixed_size_list<float32>[dimension]）、`text`、`title`、`author`、`time`、`source`、`chunk_index`
- `.ensure_table(overwrite=False)`：建表或打开已有表，维度不一致抛 `ValueError`
- `.add_records(records)` / `.delete_source(source)` / `.replace_source(source, records)` / `.exists()` / `.count()` / `.source_stats()` / `.search(vector, limit=5, where=None)`
- `.optimize(cleanup_older_than=None) -> OptimizeResult(table, rows, fragments_before, fragments_after, small_fragments_before, small_fragments_after, bytes_before, bytes_after)`：调用 LanceDB `table.optimize()` 合并小碎片并清理旧数据文件
- `VectorRecord(id, text, vector, title, author, time, source, chunk_index)`，`to_row()` 转写入字典

### app.services.ingest_service

- `IngestService(settings=None, embedder=None, store=None, batch_size=None)`
- `.ingest_markdown(md_path, progress=None) -> IngestResult(source, chunks, batches, table, total)`：切块 → 逐批向量化 → 首个批次成功后再删除同 source 旧数据并分批追加；空文件会清空该来源旧数据
- `.list_markdown_files(directory, success_dir=None) -> list[Path]`：递归列出待处理 `.md`，跳过 success 目录与隐藏目录
- `.ingest_directory(directory, success_dir=None, on_file_start=None, progress=None) -> DirectoryIngestResult(directory, success_dir, files_found, files_succeeded, failed, chunks, table, total)`：逐文件调用 `ingest_markdown`，成功后 `shutil.move` 到 success 目录（默认 `<directory>/success`，保留相对路径）；单个文件失败只记录到 `failed` 并留在原目录继续下一个；重跑时跳过 success 目录下的文件，实现断点续跑
- 主键 `id = "{source}#{chunk_index}"`，source 为 Markdown 文件名（仅 `Path.name`，不含目录；不同目录同名文件会视为同一来源）

### app.services.rag_service

- `RagService(settings=None, embedder=None, store=None)`
- `.search(query, top_k=5, where=None) -> list[RagHit]`：查询文本向量化后在 `kb_chunks` 表做近邻检索；空查询或向量异常抛 `ValueError`
- `RagHit(id, text, title, author, time, source, chunk_index, distance)`，`to_dict()` 输出字典，`distance` 为 LanceDB 的 `_distance`（越小越相近）

### app.cli

- `python3 backend/app/cli.py ingest "<md路径>" [--batch-size N]`：单文件切块、调用腾讯云向量接口并写入 LanceDB，逐批打印 `向量化进度 done/total` 与摘要
- `python3 backend/app/cli.py ingest "<目录>" [--batch-size N] [--success-dir DIR]`：递归处理目录下所有 `.md`，打印 `[i/n] 处理文件` 与每个文件的向量化进度；成功文件移入 `<目录>/success`（可用 `--success-dir` 改），失败文件留在原目录并打印错误，命令最终以非零码退出；中断后重跑只处理剩余文件
- `python3 backend/app/cli.py rag_query "<查询文本>" [--top-k N]`：向量化查询文本并检索 LanceDB，打印每条结果的序号、距离、标题 / 作者 / 时间、正文与来源（`文件名#chunk_index`）；向量库为空时给出提示
- `python3 backend/app/cli.py stats`：按来源打印记录条数与合计
- `python3 backend/app/cli.py optimize`：合并 LanceDB 小碎片、清理旧版本文件，打印记录数、碎片数量与占用空间的前后变化（入库完成后执行，减少查询降级）
- `python3 backend/app/cli.py --help` 查看命令；安装项目后也可用 `weclone` 命令
- 写向量 / 查询前需在 `.env` 填 `EMBEDDING_API_KEY`（TokenHub Key）

## 代码风格

- 不写 `# ---------- xxx ----------`、`# ==== xxx ====` 这类分节装饰注释，`.env` 里也不写注释；只在模块、类、方法上写必要的 docstring。
- 每个函数都必须有一段简洁的中文 docstring，用一句话说明职责，包括路由处理函数、内部私有函数、`__init__` 与测试函数；不要用 `#` 行内注释补充说明。写法示例：

```python
def demo_func(user_id: int) -> None:
    """根据用户 ID 执行示例逻辑。"""
```
- 类型标注完整，文件开头使用 `from __future__ import annotations`。
- docstring 用中文，标识符用英文。
- 优先标准库，引入新的三方依赖前先确认。
- 不要删除或改动 `.workbuddy/`，那是项目记忆目录。

## 协作约定

- 回复使用中文。
- 每次任务结束后直接把改动 `git commit` 到本地仓库，遵循 Conventional Commits：`${type}(${scope}): ${subject}`，type 如 feat / fix / chore / docs / refactor / test / release；**严禁 `git push`**，提交只留在本地。
- 新增模块、数据模型、接口契约这类大改动，动手前先给方案与用户对齐。
