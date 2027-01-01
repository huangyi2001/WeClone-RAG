# WeClone-RAG

Agent 对话项目：RAG 知识库 + 流式对话 + 用户鉴权 + LangGraph checkpoint + 长期记忆。

## 环境要求

- Python >= 3.13
- Node.js（建议 18+）
- 根目录 `.env`（可复制 `.env.example` 后填写大模型、向量、数据库等配置）

首次使用先安装后端依赖（项目根目录执行）：

```bash
pip install -e ".[test]"
```

## 启动后端

在项目根目录执行：

```bash
python3 -m uvicorn app.main:app --reload --port 8000
```

- 接口文档：http://127.0.0.1:8000/docs
- 根目录 `app` 是指向 `backend/app` 的符号链接，无需手动设置 `PYTHONPATH`

## 启动前端

```bash
cd frontend
npm install
npm run dev
```

- 访问 http://127.0.0.1:5173（`/api` 已代理到 `http://127.0.0.1:8000`，请先启动后端）
- 打开页面会按当前设备自动创建/恢复匿名账号并直接进入对话，无需手动登录

## 构建前端

```bash
cd frontend
npm run build
```
