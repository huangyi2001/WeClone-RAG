# WeClone-RAG

基于 RAG 的公众号博主对话 Agent：把公众号历史文章导入为本地知识库，让用户以聊天方式与指定公众号的「博主」对话。

## 技术栈

- 后端：Python 3.13、FastAPI、SQLAlchemy 2.0
- Agent：LangGraph + LangChain（OpenAI 兼容协议，默认腾讯云 TokenHub）
- 向量库：LanceDB（本地目录，默认 `data/lancedb`）,根据情况选择其他的向量库。
- 数据库：PostgreSQL 或 SQLite（业务表 + LangGraph checkpoint）
- 流式：内存事件总线 + SSE
- 前端：Vue 3 + Vite + TypeScript + TDesign + markdown-it

## 环境要求

- Python >= 3.13
- Node.js（建议 18+）
- 数据库：SQLite（零配置）或 PostgreSQL
- 模型接口密钥：对话与向量（默认腾讯云 TokenHub）

## 配置

复制 `.env.example` 为项目根目录的 `.env` 后按需修改（`.env` 不入库；环境变量优先于 `.env`）：

### 前端请求地址

前端后端地址不写死在代码里，由 `frontend/` 下的环境变量文件控制（参考 `frontend/.env.example`，可复制为 `frontend/.env.local` 覆盖，`.env.local` 不入库）：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `VITE_API_BASE` | 空 | 浏览器请求前缀。留空表示同源请求 `/api/v1/...`（开发时走 Vite 代理，部署时由 Nginx 转发）；前后端不同域名时填后端地址，如 `https://api.example.com`（末尾斜杠会自动去掉） |
| `VITE_PROXY_TARGET` | `http://127.0.0.1:8000` | 仅开发服务器（`npm run dev`）生效，`/api` 代理的后端地址；也可用同名环境变量临时覆盖 |

`VITE_API_BASE` 是构建时注入的，修改后需重新执行 `npm run build`。

## 部署方式

### 本地开发

1. 安装后端依赖（项目根目录执行）：

   ```bash
   pip install -r requirments.txt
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

   - 访问 http://127.0.0.1:5173（`/api` 已代理到 `http://127.0.0.1:8000`，请先启动后端；后端端口不同时在 `frontend/.env.local` 设置 `VITE_PROXY_TARGET=http://127.0.0.1:端口`）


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

### 导入命令

```bash
python3 -m app.cli ingest "/path/to/[nickname](20270102).jsonl"
python3 -m app.cli ingest "/path/to/jsonl_dir"                  # 递归导入目录下所有 .jsonl（忽略隐藏目录）
python3 -m app.cli ingest "/path/to/articles.jsonl" --batch-size 32
```

`--batch-size` 为每批请求向量接口的文本条数，默认取 `.env` 的 `EMBEDDING_BATCH_SIZE`（默认 32）。

导入后可验证：

```bash
python3 -m app.cli stats                  # 查看向量库各来源的记录条数
python3 -m app.cli rag_query "怎么看财富"   # 用一句问句验证检索结果
python3 -m app.cli optimize               # 合并 LanceDB 碎片、清理旧数据文件（可选）
```

为有文章但还没有博主风格提示词（`blogger_styles` 表）的公众号生成风格：

```bash
python3 -m app.cli generate_style                # 处理全部缺失的公众号
python3 -m app.cli generate_style --account 金渐成  # 只处理指定公众号，可重复传入
```

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
