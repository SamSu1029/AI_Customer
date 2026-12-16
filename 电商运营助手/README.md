# 电商运营助手

面向店铺运营人员的工作台，支持管理店铺、商品和竞品，生成商品诊断与创意草稿，审核后保存方案，并跟踪图片与视频生成任务。

以商品优化为例，运营人员选定商品并提交目标，系统读取商品和竞品资料，生成诊断与创意草稿。质量检查通过后，工作流暂停等待审批。运营人员可以直接批准、编辑后批准或驳回。批准后，Worker 根据原有检查点继续执行。

## 目录与阅读入口

| 目录 | 内容 |
| --- | --- |
| [api](api/) | FastAPI、SQLAlchemy、Alembic、LangGraph、Celery，含迁移、评测集与测试 |
| [web](web/) | Next.js、React、TypeScript 前端 |
| [面试宝典 V2](面试宝典V2/) | 19 篇项目讲解，含 [项目讲述稿](面试宝典V2/00_电商运营助手项目讲述稿.md) 和 [脱稿路线](面试宝典V2/01_脱稿路线和自然转场.md) |
| [docker-compose.yml](docker-compose.yml) | MySQL 8.4、Redis 7、PostgreSQL 16 本地依赖 |

从 [工作流注册表](api/app/agents/registry.py) 可以查看七类业务目标与 Agent 的对应关系。任务投递、执行和审批恢复的入口见 [后端说明](api/README.md)。

## 本地启动

以下命令使用 PowerShell，起始目录为仓库中的 `电商运营助手`。需要 Python 3.12、uv、Node.js 22、npm 和 Docker Compose。Compose 只启动三个基础服务，API、前端和任务进程需单独运行。

### 1. 准备本地配置

```powershell
Copy-Item .env.example .env
Copy-Item api/.env.example api/.env
Copy-Item web/.env.example web/.env.local
```

仅在首次配置时复制。将示例中的占位符换成自己的随机值。根目录与 API 需要共用同一个服务的密码，三个服务之间应使用不同密码。连接串中的密码如含特殊字符，请做 URL 编码。

| 根目录 `.env` | `api/.env` | 默认本机端口 |
| --- | --- | --- |
| `MYSQL_ROOT_PASSWORD` | `DATABASE_URL` 中的密码 | 3306 |
| `REDIS_PASSWORD` | `REDIS_URL` 中的密码 | 6379 |
| `AGENT_POSTGRES_PASSWORD` | `AGENT_CHECKPOINT_PASSWORD` | 5433 |

为 `api/.env` 中的 `AUTH_SECRET_KEY` 单独生成随机密钥。若修改端口、数据库名或用户名，请同步修改对应的连接配置。前端默认连接 `http://127.0.0.1:8000`。

### 2. 初始化依赖和首个账户

```powershell
docker compose up -d --wait
Set-Location api
uv sync --locked --extra dev
uv run alembic upgrade head
$env:BOOTSTRAP_EMAIL = Read-Host "管理员邮箱"
$env:BOOTSTRAP_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host "管理员密码" -AsSecureString)).Password
try { uv run python scripts/bootstrap_user.py }
finally { Remove-Item Env:BOOTSTRAP_PASSWORD, Env:BOOTSTRAP_EMAIL }
```

初始化脚本创建首个 Owner 及默认工作空间。用已存在的邮箱再次执行时，保留原密码。

### 3. 启动 API 和后台进程

在 `api` 目录下打开独立终端，每个终端运行一行。下面的 Worker 参数适用于 Windows 本地运行。

```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
uv run celery -A app.worker.celery_app:celery_app worker -l info --pool=solo -n maintenance@%h -Q maintenance
uv run celery -A app.worker.celery_app:celery_app worker -l info --pool=solo -n business@%h -Q generation,agent,agent.workflow
uv run celery -A app.worker.celery_app:celery_app beat -l info
uv run python -m app.worker.generation_scheduler
```

同一环境只需一个 Beat。最后一个进程专门处理到期的素材生成任务。默认 `TASK_QUEUE_BACKEND=inline` 仅影响素材生成，Agent 工作流仍需 Redis、Worker 和 Beat。可通过 `http://127.0.0.1:8000/health` 检查 API。

### 4. 启动前端

在 `web` 目录运行以下命令，然后访问 `http://localhost:3000` 并使用刚创建的账号登录。

```powershell
npm ci
npm run dev
```

## 模型与测试

使用文本模型前，在 `api/.env` 或工作空间设置中填写可用的模型地址、密钥和模型名。图片与视频适配器的配置见 [后端说明](api/README.md)。**模型连接测试和实际生成可能产生费用**，请勿将真实密钥或本地配置提交到仓库。

- 后端在 `api` 目录运行 `uv run --extra dev python -m pytest -q`。测试使用内存数据库和模型替身。
- 前端在 `web` 目录运行 `npm run build`。
