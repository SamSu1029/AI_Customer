# Knowledge Hub · 知识库管理平台

Knowledge Hub 供团队导入、维护和发布知识资料。管理员按全局、部门、角色或个人授予阅读权限。用户可在授权范围内问答并查看引用，运营人员可从问答记录提取 FAQ、跟踪知识缺口和补充任务。

## 目录

| 路径 | 内容 |
| --- | --- |
| `backend/app/` | FastAPI、Celery 任务、文档处理与检索问答 |
| `backend/migrations_v1/` | PostgreSQL 数据库迁移 |
| `frontend/` | Vue 3 应用及依赖锁文件 |
| `scripts/`、`backend/scripts/` | 启停、运行检查、种子初始化与诊断脚本 |
| [backend/.env.example](backend/.env.example) | 环境配置模板 |
| [data/samples/](data/samples/) | 合成导入与验收样例 |
| [backend/tests/](backend/tests/) | 后端测试 |
| [reports/](reports/) | 验收结果与已知问题 |
| [documents/](documents/) | 需求、设计、实现、测试和交付文档 |
| [面试/](面试/README.md) | 企业项目讲解、图文阅读版、面试口述与简历描述 |

## 本地运行

准备 Python 3.12、uv、Node.js 和 npm，以及可访问的 PostgreSQL、Redis、MinIO 和 Milvus。向量化使用 BGE-M3，依赖锁定的是 CUDA 12.8 版 PyTorch。使用项目根目录作为起点，在 PowerShell 中执行：

```powershell
Set-Location backend
uv sync --locked
Copy-Item .env.example .env
```

填写 `backend/.env`。将 JWT 密钥设置为至少 32 字符的随机值，并为初始化演示账号设置密码。MinIO、Milvus 和向量模型使用自己的配置。PDF 解析、问答、图片描述和重排还需要各自的模型或服务凭据。

数据库连接就绪后，在 `backend` 运行迁移、初始化演示账号和检查 PostgreSQL/Redis：

```powershell
uv run alembic upgrade head
uv run python -m scripts.seed_demo
uv run python -m scripts.check_runtime
Set-Location ../frontend
npm ci
```

分别在四个终端进入 `backend`，每个终端运行一行：

```powershell
uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port 18500
uv run celery -A app.worker_app:celery_app worker -Q hub_ingestion -P threads --concurrency 2 --hostname "hub-ingestion@%h" -l INFO --without-gossip --without-mingle
uv run celery -A app.worker_app:celery_app worker -Q hub_query -P solo --concurrency 1 --hostname "hub-query@%h" -l INFO --without-gossip --without-mingle
uv run celery -A app.worker_app:celery_app beat -l INFO
```

在 `frontend` 运行 `npm run dev`，打开 [前端](http://127.0.0.1:18510)，使用 `admin` 和本地配置的演示密码登录。[API 文档](http://127.0.0.1:18500/docs)可用于查看接口。生产前端构建命令是 `npm run build`。

如果本地已有监听 18532 的 PostgreSQL 转发，也可用项目根目录的 `scripts/start_local.ps1` 统一启动，以 `scripts/stop_local.ps1` 停止。脚本中原有的 SSH 转发工具对应开发环境，使用其他连接方式时按上面的终端命令启动。

## 验收

2026-11-24 约定的九项功能验收全部通过。报告列有各项范围和未测场景。[功能验收报告](reports/acceptance.md)
