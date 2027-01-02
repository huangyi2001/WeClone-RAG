# AGENT.md

本文件面向在本仓库工作的 AI Agent 与协作者：说明项目结构、技术选型与硬性约定。动手改代码前先读一遍。

## 项目简介

WeClone-RAG 是一个 Agent 对话项目：RAG 知识库 + 流式对话 + 用户鉴权 + LangGraph checkpoint + 长期记忆。Python 后端，独立前端。

## 技术选型

- 后端：FastAPI + SQLAlchemy 2.0 async + Alembic + Pydantic v2
- Agent：LangGraph，checkpoint 按 `DATABASE_URL` 使用 AsyncPostgresSaver / AsyncSqliteSaver，运行期配置走 RunnableConfig
- 流式：内存事件总线 + SSE（`StreamBroker` 协议 + `InMemoryStreamBroker`，预留替换为 Redis Streams 的扩展位），producer 写事件、consumer 读事件并经 SSE 下发给前端；模型通过 `astream` 真实 token 增量推送，`ChatAdmissionController` 控制全局并发生成上限、队列长度、单用户并发与排队上限并下发排队位置
- 存储：PostgreSQL 或 SQLite（业务表、checkpoint、长期记忆；SQLite 相对路径按项目根目录解析）、LanceDB（本地向量库，目录 `LANCEDB_URI`，表 `kb_chunks` 与 `memories`）；当前流式事件不依赖 Redis
- 并发与资源：数据库连接池参数化，SQLite 文件库开启 WAL/忙等待，对话路径只使用短会话不在整轮生成期间持有连接；RAG 检索走专用线程池并限制并发，联网搜索限制并发，LanceDB 表句柄按线程复用；对话轮次、单工具与工具调用均有超时，模型连续失败触发熔断快速失败
- 鉴权：JWT（PyJWT，HS256，access + refresh），密码 bcrypt 哈希，refresh token 按 jti 落库并轮换，依赖注入 `get_current_user`；登录免密，不传密码时按用户名自动补随机密码建号
- 模型：腾讯云 TokenHub，OpenAI 兼容协议，base_url 统一为 `https://tokenhub.tencentmaas.com/v1`（国内站，主地址不可用时备用 `https://tokenhub.tencentmaas.cn/v1`）
  - 对话：`hy4-flash`（Hy4.1 flash，1M 上下文）
  - 向量：`kinfra-text-embedding-0.6b`（固定 1024 维），高质量检索可换 `kinfra-text-embedding-4b`（2560 维，需同步改 `EMBEDDING_DIMENSION`）
- 前端：Vue 3 + Vite + TypeScript + vue-router + TDesign（`tdesign-vue-next`）+ markdown-it，SSE 由 `frontend/src/lib/stream.ts` 用 fetch + ReadableStream 手动解析

## 目录结构

```
backend/app/
├── api/v1/          接口层（auth / users / chat / conversations / accounts）
├── schemas/         Pydantic 请求响应模型
├── services/        服务层，承载业务编排（chat_service 对话编排 / chat_stream_service 流式推送 / chat_admission 准入与排队 / conversation_service 历史对话 / usage_service token 统计 / feedback_service 意见反馈 / auth_service / style_service 等）
├── agents/          LangGraph：state / graph / tools / prompts / checkpoint；含博主风格助手 blogger_style.py、ReAct 工具 tools.py、对话命名助手 chat_assistant.py、对话图 graph.py
├── streaming/       流式事件：broker.py（StreamBroker 协议与内存实现，已关闭流过期清理）、sse.py（事件格式与 SSE 生成器）
├── rag/             向量接口客户端 embedding.py 与 LanceDB 封装 vector_store.py
├── memory/          长期记忆抽取、存储、召回
├── models/          SQLAlchemy ORM（users / refresh_tokens / conversations / articles / blogger_styles / user_usage_stats / thread_usage_stats / feedbacks）
├── core/            基础设施：security / db / checkpoint / chat_model / web_search / logging / concurrency / exceptions（redis / rate_limit 待建）
├── workers/         后台任务：ingest_worker / memory_worker
├── utils/           辅助模块：JSONL 文章解析与文件扫描
├── dependencies.py  get_db / get_current_user / get_chat_service
├── cli/             命令行工具，每个子命令一个文件（ingest / generate_style / init_db / create_user / rag_query / stats / optimize / chat / graph / help）
├── config.py        Configuration 配置类
└── main.py          FastAPI 入口
backend/tests/       unit / integration，conftest.py 负责把 backend 加入 sys.path
frontend/src/        pages（ChatPage）/ features/chat/components（ChatSidebar / ChatMessages / ChatComposer / FeedbackDialog）/ components（ThemeToggle）/ lib（http / stream / markdown / device）/ stores（auth / theme）/ router / types / styles
data/                本地数据（uploads / pg / redis / lancedb），不入库
scripts/  docs/
```

项目根目录另有 `app -> backend/app` 符号链接，让根目录下可直接执行 `python3 -m app.cli <命令>`（无需 `PYTHONPATH=backend`）。

## 鉴权设计

- 表：`users`（id UUID、username、email、device_id、hashed_password、nickname、is_active、is_superuser、last_login_at、时间戳）、`refresh_tokens`（jti 唯一、user_id 外键级联删除、expires_at、revoked_at）。
- 令牌：access / refresh 均为 HS256 JWT，payload 为 `sub`（用户 ID）、`jti`、`type`、`iat`、`exp`。
- 刷新轮换：`/auth/refresh` 校验 jti 未吊销后吊销旧记录并签发新的一对 token；重放旧 refresh 返回 401 `invalid_refresh_token`。
- 登出：`/auth/logout` 按 jti 吊销 refresh token（幂等，204，无效 token 也返回 204）。
- 错误码：`invalid_credentials` 401、`not_authenticated` 401、`invalid_token` / `token_expired` / `invalid_token_type` 401、`invalid_refresh_token` 401、`user_disabled` 403、`username_exists` / `email_exists` 409。
- 校验规则：username 2-32 位字母数字下划线；password 8-72 位（bcrypt 上限 72 字节）；email 会小写归一化；login 的 `account` 支持用户名或邮箱。
- 免密登录：`POST /auth/login` 的 `password` 可省略，不传时按用户名查找用户，不存在则自动创建（email 为空、随机密码 bcrypt 哈希），返回同一套 access / refresh token；用户名超 32 位返回 400 `username_too_long`。
- 设备登录（免费测试阶段）：`POST /auth/login` 仅传 `device_id`（8-64 位）时，按 `users.device_id` 唯一键查找已绑定用户，不存在则创建虚拟账号（用户名 `guest_` + 8 位随机十六进制，email 为空、随机密码 bcrypt 哈希）并绑定该设备；同一设备再次登录复用同一账号，不同设备互相隔离。同时传 `account` 时仍按账号登录。响应不返回 `device_id`。前端无登录页：`lib/device.ts` 用 `localStorage` 持久化 `crypto.randomUUID()` 生成设备 ID，路由守卫在进入 `/` 前调用 `ensureSession()`（失效 token 先 `restoreUser`，否则设备登录）自动建号/恢复账号进入聊天页；token 失效且刷新失败时由 `auth:expired` 触发页面重载重新设备登录。

## 接口一览

| 方法 | 路径 | 说明 | 成功响应 |
|---|---|---|---|
| POST | `/api/v1/auth/register` | 注册 | 201 `UserRead` |
| POST | `/api/v1/auth/login` | 登录，body `{account?, password?, device_id?}`，仅传 device_id 按设备自动创建/复用虚拟账号，不传 password 为免密登录 | 200 `TokenResponse` |
| POST | `/api/v1/auth/refresh` | 刷新并轮换，body `{refresh_token}` | 200 `TokenResponse` |
| POST | `/api/v1/auth/logout` | 登出吊销，body `{refresh_token}` | 204 |
| GET | `/api/v1/users/me` | 当前登录用户，需 `Authorization: Bearer <access>` | 200 `UserRead` |
| POST | `/api/v1/chat` | 与指定公众号博主对话，body `{account?, input, thread_id?}`，首轮不传 `thread_id`，需登录 | 200 `ChatResponse` |
| POST | `/api/v1/chat/stream` | 发起流式对话，body 同上，同步建会话并返回 | 202 `{stream_id, thread_id, account}` |
| GET | `/api/v1/chat/stream/{stream_id}` | SSE 订阅流事件，查询参数 `last_id` 续传，需登录且校验流归属 | `text/event-stream` |
| POST | `/api/v1/chat/stream/{stream_id}/cancel` | 取消生成并清理首轮空会话 | 204 |
| GET | `/api/v1/conversations` | 当前用户历史对话列表（按活跃时间倒序） | 200 `ConversationRead[]` |
| GET | `/api/v1/conversations/{thread_id}/messages` | 某条对话的历史消息 | 200 `ChatMessageRead[]` |
| DELETE | `/api/v1/conversations/{thread_id}` | 删除会话记录与 checkpoint 线程 | 204 |
| GET | `/api/v1/accounts` | 可对话的公众号列表 | 200 `{accounts: string[]}` |
| GET | `/api/v1/feedbacks` | 今天的意见反馈分页列表，查询参数 `offset`（默认 0）、`limit`（默认 10，最大 50），不返回用户信息 | 200 `{items:[{id, content, created_at}], has_more}` |
| POST | `/api/v1/feedbacks` | 提交意见反馈，body `{content}`（1-500 字），记录当前用户 | 201 `{id, content, created_at}` |

`TokenResponse`：`{access_token, refresh_token, token_type="bearer", expires_in}`，`expires_in` 为 access token 秒数。

`ChatResponse`：`{thread_id, title, account, answer, style_prompt, tool_calls:[{name, arguments, success}], rag_hits, articles:[{title, time}], web_results:[{title, url, site, date, passage}], errors, token_usage:{prompt_tokens, completion_tokens, total_tokens}}`，`tool_calls` 按模型触发顺序记录本轮调用过的工具，`errors` 收集工具失败信息。

流式事件：`status`（含 `stage`/`message`，排队时 `stage=queued` 并带 `position`、`wait_seconds`）、`delta`（`{text}` 模型文本增量）、`done`、`error`（`{code, message}`）、`cancelled`。`done` 事件为轻量结果：`{thread_id, title, account, answer, tool_calls, rag_count, article_count, web_count, errors, token_usage}`，不含 `style_prompt` 与检索/搜索明细。

对话接口错误码：`account_required` 400（首轮缺公众号）、`account_mismatch` 400（续聊传入的公众号与当前会话不一致）、`conversation_not_found` 404（thread_id 不存在或不属于当前用户）、`checkpoint_unavailable` 503（短期记忆存储不可用）、`llm_error` 502、`server_busy` 429（全局并发或队列已满/单用户超出并发与排队上限）、`queue_timeout` 429（排队超时，流式请求通过 `error` 事件下发）、`turn_timeout` 504（整轮生成超时）。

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
- `AGENT.md` 只写长期有效的结构、架构、接口契约与约定，不要写「当前状态」「配置与 .env」「已有模块」这类会随开发过期的章节，也不要记录模块级 API 清单、命令参数细节或环境变量逐项说明；这些看代码即可。
