# WeClone-RAG

基于 RAG 的公众号博主对话 Agent：把公众号历史文章导入为本地知识库，让用户以聊天方式与指定公众号的「博主」对话。回答由 LangGraph ReAct Agent 结合知识库检索（RAG）、按标题获取文章全文与联网搜索生成，按博主语气输出，并在末尾附上实际引用文章的 Markdown 链接。

## 项目简介

- **知识库**：从 JSONL 导入公众号文章，按行切块并调用向量接口写入本地 LanceDB（`kb_chunks` 表）；按 `md5` / `link` / `公众号 + 标题 + 时间` 判重，重复导入不会重复插入文章或重复生成向量。
- **对话 Agent**：LangGraph ReAct 循环，模型可自主调用 `search_rag`（知识库检索，命中附带标题、原文链接与上下文）、`search_articles`（按标题获取公众号文章全文）、`search_yuanbao`（元宝联网搜索）；仅引用真正用到的资料，并在回答末尾逐条列出 `[文章标题](原文链接)`。
- **博主风格**：按公众号维护博主风格提示词，生成对话时注入系统提示词，前端可选择公众号对话。
- **流式对话**：SSE 流式输出思考状态、工具调用过程与回答正文，支持取消生成；自动生成对话标题，保留多轮历史与 LangGraph checkpoint。
- **用户与鉴权**：JWT（access + refresh 轮换）、bcrypt 密码哈希；前端无登录页，按浏览器设备自动创建/恢复匿名账号进入对话。
- **其他**：历史对话列表与删除、token 用量统计、意见反馈。

## 技术栈

- 后端：Python 3.13、FastAPI、SQLAlchemy 2.0 async、Pydantic v2、Typer CLI
- Agent：LangGraph + LangChain（OpenAI 兼容协议，默认腾讯云 TokenHub）
- 向量库：LanceDB（本地目录，默认 `data/lancedb`）
- 数据库：PostgreSQL 或 SQLite（业务表 + LangGraph checkpoint）
- 流式：内存事件总线 + SSE
- 前端：Vue 3 + Vite + TypeScript + TDesign + markdown-it

## 目录结构

```text
backend/app/           FastAPI 后端（api / schemas / services / agents / rag / models / core / cli）
backend/tests/         后端测试
backend/migrations/    数据库迁移
frontend/              Vue 3 前端
data/                  本地数据（SQLite、LanceDB 等，不入库）
app -> backend/app     根目录符号链接，便于在根目录直接执行 python3 -m app.cli 与 uvicorn
```

## 环境要求

- Python >= 3.13
- Node.js（建议 18+）
- 数据库：SQLite（零配置）或 PostgreSQL
- 模型接口密钥：对话与向量（默认腾讯云 TokenHub）

## 配置

复制 `.env.example` 为项目根目录的 `.env` 后按需修改（`.env` 不入库；环境变量优先于 `.env`）：

| 变量 | 说明 |
|---|---|
| `ENVIRONMENT` / `DEBUG` | 运行环境（`dev` / `test` / `prod`）与调试开关，生产建议 `prod` + `false` |
| `DATABASE_URL` | 数据库连接串；SQLite 示例 `sqlite+aiosqlite:///data/db/weclone_rag.db`（相对路径按项目根目录解析，自动创建目录） |
| `JWT_SECRET_KEY` | 必填，JWT 签名密钥，可用 `python3 -c "import secrets; print(secrets.token_hex(32))"` 生成 |
| `ACCESS_TOKEN_EXPIRE_MINUTES` / `REFRESH_TOKEN_EXPIRE_DAYS` | access / refresh token 有效期 |
| `LLM_PROVIDER` / `LLM_MODEL` / `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_TEMPERATURE` | 对话模型（默认 `hy4-flash`） |
| `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` / `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` / `EMBEDDING_DIMENSION` / `EMBEDDING_BATCH_SIZE` | 向量模型（默认 `kinfra-text-embedding-0.6b`，1024 维）；更换模型时必须同步 `EMBEDDING_DIMENSION` 与现有向量表维度，否则需删除 `data/lancedb` 后重新导入 |
| `YUANBAO_SEARCH_API_KEY` / `YUANBAO_SEARCH_URL` / `YUANBAO_SEARCH_COUNT` | 元宝联网搜索（可选，未配置时联网搜索工具返回失败，不影响其他功能） |
| `LANCEDB_URI` / `LANCEDB_TABLE` | LanceDB 目录（默认 `data/lancedb`）与表名（默认 `kb_chunks`） |
| `REQUEST_TIMEOUT` / `MAX_RETRIES` | 模型 / 向量接口请求超时（秒）与重试次数 |

## 部署方式

### 本地开发

1. 安装后端依赖（项目根目录执行）：

   ```bash
   pip install -e ".[test]"
   ```

2. 初始化数据表（ORM 表与 LangGraph checkpoint 表，已存在则跳过）：

   ```bash
   python3 -m app.cli init_db
   ```

3. 启动后端：

   ```bash
   python3 -m uvicorn app.main:app --reload --port 8000
   ```

   - 接口文档：http://127.0.0.1:8000/docs
   - 根目录 `app` 是指向 `backend/app` 的符号链接，无需手动设置 `PYTHONPATH`

4. 启动前端：

   ```bash
   cd frontend
   npm install
   npm run dev
   ```

   - 访问 http://127.0.0.1:5173（`/api` 已代理到 `http://127.0.0.1:8000`，请先启动后端）
   - 打开页面会按当前设备自动创建/恢复匿名账号并直接进入对话，无需手动登录

5. 导入知识库数据（见下一节），导入后前端「公众号」列表即可选择该公众号对话。

### 生产部署

1. 准备 `.env`：设置 `ENVIRONMENT=prod`、`DEBUG=false`、强随机 `JWT_SECRET_KEY`、生产数据库与模型密钥。
2. 初始化数据表并导入知识库：

   ```bash
   python3 -m app.cli init_db
   python3 -m app.cli ingest "/path/to/jsonl_dir"
   ```

3. 启动后端：

   ```bash
   python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```

   - 流式事件总线目前是**进程内内存实现**，请以**单 worker** 运行（不要加 `--workers N`），否则 SSE 订阅可能落到其他进程导致收不到事件；如需多进程/多实例，需先将事件总线替换为 Redis Streams 等外部中间件。
   - 可用 systemd / supervisor 守护进程，示例 systemd 单元：

     ```ini
     [Unit]
     Description=WeClone-RAG API
     After=network.target

     [Service]
     WorkingDirectory=/path/to/WeClone-RAG
     ExecStart=/path/to/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
     Restart=always

     [Install]
     WantedBy=multi-user.target
     ```

4. 构建并托管前端：

   ```bash
   cd frontend
   npm install
   npm run build
   ```

   产物在 `frontend/dist`，由 Nginx 等静态服务器托管，并将 `/api` 反向代理到后端。SSE 需关闭代理缓冲：

   ```nginx
   server {
       listen 80;
       server_name your.domain;

       root /path/to/WeClone-RAG/frontend/dist;
       index index.html;

       location / {
           try_files $uri $uri/ /index.html;
       }

       location /api/ {
           proxy_pass http://127.0.0.1:8000;
           proxy_http_version 1.1;
           proxy_set_header Host $host;
           proxy_set_header X-Real-IP $remote_addr;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_set_header Connection "";
           proxy_buffering off;
           proxy_cache off;
           proxy_read_timeout 3600s;
       }
   }
   ```

5. 数据与备份：`data/`（SQLite 文件、LanceDB 目录）与 `.env` 需挂载到持久化磁盘并纳入备份；内置 LanceDB 向量表可通过 `python3 -m app.cli optimize` 合并碎片。

## 导入知识库（ingest 数据格式与说明）

### 数据格式

数据源为 JSONL 文件（UTF-8，一行一个 JSON 对象，对应一篇文章）：

| 字段 | 必填 | 说明 |
|---|---|---|
| `title` | 是 | 文章标题；缺失时该行解析失败 |
| `nickname` | 是 | 公众号名称；入库后作为 `account`，缺失时该行解析失败 |
| `markdown` | 是 | 文章正文 Markdown，向量切块来源 |
| `md5` | 否 | 文章唯一标识；缺省时用 `markdown` 内容计算 32 位 MD5 |
| `link` | 否 | 原文链接；写入 `articles.link` 与向量元数据，用于回答末尾引用链接 |
| `publish_time` | 建议 | 发布时间，支持 `2022年11月05日 21:42` 与 `2024-10-22 21:12`，统一归一化为 `YYYY-MM-DD HH:MM`；缺失或无法解析时该篇跳过并记为失败 |
| `author` | 否 | 作者，写入文章表与向量元数据 |
| `is_original` | 否 | 是否原创，仅保留在原始数据中，不参与入库 |

示例（单行，实际文件中每个对象占一行）：

```json
{"md5":"0f1f8c9a0b1c2d3e4f5a6b7c8d9e0f12","title":"示例标题","author":"示例作者","nickname":"示例公众号","link":"https://mp.weixin.qq.com/s/xxxxxxxx","publish_time":"2022年11月05日 21:42","is_original":"True","markdown":"# 示例标题\n\n*原创 示例作者 示例公众号 2022年11月05日 21:42*\n\n第一段正文\n\n第二段正文"}
```

### 切块规则

- 沿用一行一个 chunk 的切块方式：每行正文单独作为一个向量化片段，不做段落合并，也不按长度切分；
- 丢弃空行、`# ` 开头的标题行（如正文开头的 `# 标题`）与 `*原创 作者 公众号 时间*` 形式的作者行；`## ` 等小标题与其余正文行保留；
- 每个 chunk 共享所属文章的元数据：`title`、`account`（取 `nickname`）、`author`、`time`、`link`、`md5`，并带 `chunk_index` 与 `source`（`JSONL 文件名#md5`）；
- 文章表的 `content` 为所有 chunk 用换行拼接的正文。

### 导入命令

```bash
python3 -m app.cli ingest "/path/to/[nickname](20270102).jsonl"
python3 -m app.cli ingest "/path/to/jsonl_dir"                  # 递归导入目录下所有 .jsonl（忽略隐藏目录）
python3 -m app.cli ingest "/path/to/articles.jsonl" --batch-size 32
```

`--batch-size` 为每批请求向量接口的文本条数，默认取 `.env` 的 `EMBEDDING_BATCH_SIZE`（默认 32）。

入库行为：

- **判重**：导入前按 `md5`、`link` 或 `公众号 + 标题 + 发布时间` 检查文章表与向量表，已存在的文章不会重复插入，已有向量的文章不会重复调用向量接口；可重复执行、可增量追加文件；
- **失败处理**：缺少有效 `publish_time`、解析失败或向量接口报错时，该篇记入失败列表并清理本次已写入的向量，其余文章继续处理；命令结束时打印失败记录并以非 0 退出码退出，修复后重跑即可续传；
- **自动建表/补列**：首次运行会自动创建数据表；旧表缺少 `articles.link` / `articles.md5` 或 `kb_chunks.link` / `kb_chunks.md5` / `kb_chunks.account` 列时会自动补齐；
- **向量维度**：向量维度由 `EMBEDDING_DIMENSION` 决定，与已存在的 `kb_chunks` 表维度不一致时会报错，需删除旧表或目录后重建。

导入后可验证：

```bash
python3 -m app.cli stats                  # 查看向量库各来源的记录条数
python3 -m app.cli rag_query "怎么看财富"   # 用一句问句验证检索结果
python3 -m app.cli optimize               # 合并 LanceDB 碎片、清理旧数据文件（可选）
```

## 常用命令

| 命令 | 说明 |
|---|---|
| `python3 -m app.cli init_db` | 创建 ORM 表与 LangGraph checkpoint 表 |
| `python3 -m app.cli ingest <path>` | 从 JSONL 导入文章并向量化 |
| `python3 -m app.cli rag_query <query>` | 命令行检索知识库（`-k` 条数，`-c` 上下文行数） |
| `python3 -m app.cli optimize` | 合并 LanceDB 小碎片并清理旧数据文件 |
| `python3 -m app.cli stats` | 查看 LanceDB 各来源记录条数 |
| `python3 -m app.cli create_user <username>` | 创建可登录用户（`--password` / `--email` / `--superuser`） |
| `python3 -m app.cli chat --user <username> <公众号> "<问题>"` | 命令行与指定公众号博主对话，支持 `--thread-id` 续聊 |
| `python3 -m app.cli graph` | 打印 LangGraph 对话流程图 |
| `python3 -m app.cli help` | 列出全部命令 |

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
