# AGENT.md

本文件面向在本仓库工作的 AI Agent 与协作者：说明项目结构、技术选型与硬性约定。动手改代码前先读一遍。

## 项目简介

WeClone-RAG 是一个 Agent 对话项目：RAG 知识库 + 流式对话 + 用户鉴权 + LangGraph checkpoint + 长期记忆。Python 后端，独立前端。

## 技术选型

- 后端：FastAPI + SQLAlchemy 2.0 async + Alembic + Pydantic v2
- Agent：LangGraph，checkpoint 用 AsyncPostgresSaver，运行期配置走 RunnableConfig
- 流式：内存事件总线 + SSE（`StreamBroker` 协议 + `InMemoryStreamBroker`，预留替换为 Redis Streams 的扩展位），producer 写事件、consumer 读事件并经 SSE 下发给前端
- 存储：PostgreSQL（业务表、checkpoint、长期记忆，驱动 asyncpg）、LanceDB（本地向量库，目录 `LANCEDB_URI`，表 `kb_chunks` 与 `memories`）；当前流式事件不依赖 Redis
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
├── services/        服务层，承载业务编排（chat_service 对话编排 / chat_stream_service 流式推送 / conversation_service 历史对话 / usage_service token 统计 / feedback_service 意见反馈 / auth_service / style_service 等）
├── agents/          LangGraph：state / graph / tools / prompts / checkpoint；含博主风格助手 blogger_style.py、ReAct 工具 tools.py、对话命名助手 chat_assistant.py、对话图 graph.py
├── streaming/       流式事件：broker.py（StreamBroker 协议与内存实现）、sse.py（事件格式与 SSE 生成器）
├── rag/             向量接口客户端 embedding.py 与 LanceDB 封装 vector_store.py
├── memory/          长期记忆抽取、存储、召回
├── models/          SQLAlchemy ORM（users / refresh_tokens / conversations / articles / blogger_styles / user_usage_stats / thread_usage_stats / feedbacks）
├── core/            基础设施：security / db / checkpoint / chat_model / web_search / logging / exceptions（redis / rate_limit 待建）
├── workers/         后台任务：ingest_worker / memory_worker
├── utils/           辅助模块：Markdown 解析、文件扫描与 success 目录处理
├── dependencies.py  get_db / get_current_user / get_chat_service
├── cli/             命令行工具，每个子命令一个文件（ingest / ingest_articles / init_db / create_user / rag_query / stats / optimize / chat / graph / help）
├── config.py        Configuration 配置类
└── main.py          FastAPI 入口
backend/tests/       unit / integration，conftest.py 负责把 backend 加入 sys.path
frontend/src/        pages（ChatPage）/ features/chat/components（ChatSidebar / ChatMessages / ChatComposer / FeedbackDialog）/ components（ThemeToggle）/ lib（http / stream / markdown / device）/ stores（auth / theme）/ router / types / styles
data/                本地数据（uploads / pg / redis / lancedb），不入库
scripts/  docs/
```

项目根目录另有 `app -> backend/app` 符号链接，让根目录下可直接执行 `python3 -m app.cli <命令>`（无需 `PYTHONPATH=backend`）。

## 架构约定

- 不设 repositories 层：简单的查询或 CRUD 直接在 api 处理函数或 service 内用 SQLAlchemy `session` 完成，只有多步骤的业务编排放到 services；api 层保持薄，复杂逻辑不写进 api。
- 服务层抛 `AppError` 子类（`core/exceptions.py`），`main.py` 的处理器统一返回 `{"code": "...", "message": "..."}`。
- Agent 不直连数据库：只读写 state，外部能力通过 tools 或 service 获取。
- checkpoint 与长期记忆分开存储，不混用；checkpoint 的 `thread_id` 取 `conversations.thread_id`。
- 短期记忆用 LangGraph `AsyncPostgresSaver` 持久化到 PostgreSQL（`core/checkpoint.py` 按 `DATABASE_URL` 推导 psycopg 连接串，管理连接池并按事件循环缓存，首次使用自动 `setup()` 建表）；图状态 `ChatState.messages` 用 `add_messages` 累积历史消息，agent 节点每轮都会带上 checkpoint 中的历史消息；`ChatContext`（会话、模型、各服务与工具轨迹）不进入 checkpoint；本轮工具调用的 `AIMessage(tool_calls)` 与 `ToolMessage` 不清理，随 checkpoint 保留在对话记录中，下一轮对话模型能看到上一轮调用过的工具与结果（`ToolMessage` 的 `tool_call_id` 与对应 `tool_calls` 成对保存）。
- 长期记忆在对话结束后由 memory_service 异步抽取，下一轮对话召回注入，不参与 RAG 引用展示。
- RAG 与长期记忆共用 LanceDB，但分表：`kb_chunks`、`memories`。
- RAG 检索上下文：`kb_chunks` 记录含 `account`（公众号名）与 `author`，`RagService.search(..., context_lines=N)` 命中后按同一 `source` 的 `chunk_index` 取出上下各 N 行（`LanceVectorStore.fetch_range`），写入 `RagHit.before / after`；同文件跨文章边界按 `title` 截断，上下文行过长按 `MAX_RAG_CONTEXT_CHARS` 截断。`search_rag` 工具固定带上下各 `RAG_CONTEXT_LINES=3` 行，`format_rag_hits` 用 `【命中】` 标出命中行并在元信息展示公众号、作者与时间；`rag_query` CLI 用 `--context / -c` 控制行数（默认 3，0 关闭）。
- 公众号名统一取源 Markdown 文件名去掉 `.md` 后缀（`utils.account_from_path`），不再从作者行正则匹配：`MarkdownChunker` 用文件名作为 `account` 写入向量 chunk 元数据与 `Article.account`，`ingest` 与 `ingest_articles` 共用该规则；作者行仅解析作者与发布时间。
- 文章表 `articles` 存公众号单篇文章全文（account / title / author / published_at / content / source），`(account, title, published_at)` 唯一，支持按公众号与标题查询；博主风格表 `blogger_styles` 每个公众号一条，存风格提示词、0-100 分评分与生成依据的文章数。
- 对话指定公众号博主时，`StyleService.get_prompt(session, account)` 先查 `blogger_styles`，命中直接复用；未命中取该公众号最近 20 篇 `articles`，由生成助手写详细提示词、评分助手打分（满分 100），结果与分数一起落库。提示词模板在 `agents/prompts/blogger_style.py`，两个助手在 `agents/blogger_style.py`。
- 大模型对话统一使用 LangChain 的 `ChatOpenAI`（`core/chat_model.py` 的 `create_chat_model` 按 `Configuration` 创建，`invoke_text` 调用 `ainvoke` 并提取文本，`invoke_message` 用于绑定工具的 ReAct 调用并返回完整 `AIMessage`），不再自建 HTTP 客户端；密钥只从 `Configuration` 读取。需要模型返回结构化数据时，一律通过 `core/chat_model.py` 的 `invoke_structured` 调用 `model.with_structured_output(Pydantic模型, method="json_mode")` 并直接拿到校验后的 Pydantic 实例（评分 `StyleScore`），不使用手写 JSON 解析或 `JsonOutputParser`；模型调用错误转 `LLMError`，结构化解析或校验失败转 `StructuredOutputError(LLMError)`。
- 所有对话消息组装必须使用消息类 `SystemMessage` / `HumanMessage` / `AIMessage`（`langchain_core.messages`，LangGraph 节点、checkpoint 与测试统一沿用这套消息类型），禁止用 `{"role": "...", "content": "..."}` 字典拼装消息；prompt 构造函数统一返回 `list[BaseMessage]`，`invoke_text` 只接收 `Sequence[BaseMessage]`，历史消息复制与节点追加也使用消息类。
- 提示词与模型可见文本模板统一放在 `agents/prompts/` 下（对话与标题在 `prompts/chat.py`，工具结果在 `prompts/tools.py`），凡需动态注入的内容都写成模板字符串里的 `{变量名}` 占位符，在调用处用 `.format(变量名=值)` 渲染后传入消息类；禁止用 f-string、`+`、`join` 拼接固定文案与变量来拼装 prompt（包括 system / user 文本与资料条目模板）。不含变量的静态提示词原样复用，不调用 `.format()`；模板中若出现 JSON 示例等字面量花括号，必须写成 `{{`、`}}`。
- 博主对话编排在 `agents/graph.py`（ReAct）：`load_style`（按公众号读取或生成风格提示词）→ `prepare`（把本轮输入追加为 HumanMessage）→ `agent`（system 提示词注入博主风格，用 `llm.bind_tools` 绑定 `search_rag` / `search_articles` / `search_yuanbao` 三个工具，由模型决定调用工具或直接回答）⇄ `tools`（LangGraph `ToolNode` 执行 `tool_calls`，把 `ToolMessage` 回传给模型查看，模型据此继续检索或作答，单轮最多 `MAX_TOOL_ROUNDS` 轮，轮次只统计本轮最后一条 `HumanMessage` 之后的消息）→ `finalize`（取最终回答，工具中间消息照常保留在 `messages` 与 checkpoint 中）。三个工具在 `agents/tools.py` 用 `@tool` 注册，通过 `ToolRuntime` 读取 `ChatContext`（会话、模型、服务与 `ToolTrace`）及 `runtime.state["account"]`，工具结果文本模板在 `agents/prompts/tools.py`；工具异常转为错误说明文本返回给模型，不中断 ReAct 循环，同时把失败记录写入 `ToolTrace.errors`；工具调用轨迹与检索结果保存在 `ChatContext.trace`（不进入 checkpoint），由服务层组装响应。状态与上下文见 `agents/state.py`。
- 会话与 thread_id：`conversations` 表存 `thread_id`（主键）、`user_id`、`account`、`title`。首轮对话不传 `thread_id`，服务新建会话并生成 `thread_id`，首轮结束后由对话命名助手 `ConversationNamer` 根据第一句输入生成简短标题（失败回退截断输入）落库并返回前端；续聊传 `thread_id` 与 `input`（`account` 可省略）复用同一 checkpoint 线程并校验会话归属，标题不再重复生成。
- 外网搜索走 `core/web_search.py` 的 `YuanbaoSearchClient`（腾讯云元宝搜索 SearchPro，APIKEY 鉴权），密钥与地址只从 `Configuration` 读取；搜索结果重组为标题、链接、来源、时间与摘要。
- 文章全文获取用 `ArticleService.get_by_title(session, account, title)`：按标题精确匹配当前公众号的文章（`normalize_title` 去掉首尾书名号、引号与多余空白后等值匹配，不做关键词字符匹配），返回完整 `content`；`search_articles` 工具只接受 `title` 参数，提示词要求模型先用 `search_rag` 检索，RAG 片段不足时再原样传入 RAG 命中结果里的文章标题获取全文，工具结果不截断正文，未命中提示模型直接使用 RAG 片段。
- 流式对话：`ChatStreamService` 用 `POST /chat/stream` 同步准备会话后，启动后台 `asyncio.Task` 跑图并把事件写入 `StreamBroker`，SSE 接口只负责按 `last_id` 游标转发（阶段 `status`、增量 `delta`、结束 `done` / `error` / `cancelled`），支持断线续传与取消生成；当前实现为进程内 `InMemoryStreamBroker`（`OrderedDict` 限量保留事件流），切换 Redis 只需按 `StreamBroker` 协议新增实现并替换 `dependencies.get_stream_broker`。
- 对话阶段事件：`ChatContext.emit` 在图节点与工具执行时发出 `status`（load_style / style_ready / thinking / tool_call / tool / tool_done 等），最终回答由流服务按 `chunk_size` 切片以 `delta` 推送，结束发 `done`（`ChatResult.to_dict()`）。
- 历史对话：`ConversationService` 按 `updated_at desc` 返回当前用户的会话列表，消息历史从 checkpoint 读取（`HumanMessage` → user，无 `tool_calls` 的 `AIMessage` → assistant），删除会话同时清理 `conversations` 记录、对应 thread 的 token 统计与 checkpoint 线程。
- token 统计：`TokenUsage`（`core/chat_model.py`）从每次模型返回消息的 `usage_metadata`（回退 `response_metadata.token_usage`）提取输入、输出与合计 token，`ChatContext.usage` 累加本轮 ReAct 多轮调用；`ChatService.run_conversation` 结束时由 `UsageService.record` 更新两张独立统计表：`user_usage_stats`（按 `user_id`：累计 token、总对话次数、今日对话次数与日期，跨天归零）与 `thread_usage_stats`（按 `thread_id`：归属 `user_id`、对话的公众号 `account`、累计 token 与对话次数），每次对话调用计一次；对话响应与流式 `done` 事件带 `token_usage:{prompt_tokens, completion_tokens, total_tokens}`。
- 意见反馈：`feedbacks` 表记录 `id`、`user_id`（外键，仅后台留存）与 `content`，响应模型 `FeedbackRead` 只返回 `id / content / created_at`，不暴露提交用户。`FeedbackService.list_today` 按服务所在时区的「今天」划分 UTC 日区间，按 `created_at desc` 分页（`offset / limit`，默认每页 10 条，`limit` 上限 50），返回 `{items, has_more}`；内容去空白后为空返回 400 `feedback_empty`，超过 500 字返回 400 `feedback_too_long`。
- 前端入口与路由：仅 `/`（`ChatPage`）一个路由，其余路径重定向到 `/`；`stores/auth.ts` 的 `ensureSession()` 去重并发地完成自动登录，聊天页启动失败时展示重试面板；侧边栏退出后清 token 并重新自动登录当前设备账号。
- 前端主题：`stores/theme.ts` 管理 `light / dark / system` 三态并持久化到 localStorage，通过 `html[theme-mode='dark']` 触发 TDesign 暗色变量、`data-theme` 与 CSS 变量（`--wc-*`）切换自定义配色，`system` 跟随 `prefers-color-scheme` 变化；`index.html` 内联脚本在挂载前应用主题避免闪烁。
- 所有会话、知识库、记忆查询必须带 `user_id` 条件，避免越权。
- 运行日志统一用 loguru：`core/logging.py` 导出 `logger` 与幂等的 `setup_logging()`（CLI `main()` 与 FastAPI `create_app()` 启动时初始化，输出到 stderr，格式 `时间 | 级别 | 模块 - 消息`）；只在关键阶段打简短中文日志指明执行进度（会话准备、`load_style` / `agent` / `finalize` 节点、工具查询与返回条数、对话标题），工具异常用 `logger.warning`，不逐条打印消息内容或大段文本。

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

`ChatResponse`：`{thread_id, title, account, answer, style_prompt, tool_calls:[{name, arguments, success}], rag_hits, articles:[{title, time}], web_results:[{title, url, site, date, passage}], errors, token_usage:{prompt_tokens, completion_tokens, total_tokens}}`，`tool_calls` 按模型触发顺序记录本轮调用过的工具，`errors` 收集工具失败信息；流式 `done` 事件字段与 `ChatResponse` 一致。

对话接口错误码：`account_required` 400（首轮缺公众号）、`account_mismatch` 400（续聊传入的公众号与当前会话不一致）、`conversation_not_found` 404（thread_id 不存在或不属于当前用户）、`checkpoint_unavailable` 503（PostgreSQL 短期记忆不可用）、`llm_error` 502。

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
