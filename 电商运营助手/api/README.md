# 电商运营助手后端

环境配置、初始化账号及启动命令见 [项目首页](../README.md)。API 启动后可在 `http://127.0.0.1:8000/docs` 查看接口文档。

## 从业务目标到执行结果

| 环节 | 源码入口 | 实现 |
| --- | --- | --- |
| 工作流选择 | [registry.py](app/agents/registry.py) | 注册业务工作流、Agent 及其工具白名单 |
| 创建任务 | [agent_tasks.py](app/services/agent_tasks.py) | 保存业务任务与执行记录，并登记待投递事件 |
| 可靠投递 | [outbox.py](app/services/outbox.py) | 扫描到期的发件箱记录，投递任务并处理重试 |
| 任务消费 | [tasks.py](app/worker/tasks.py) | 分发工作流执行、发件箱投递和运行巡检任务 |
| 图编排 | [graph.py](app/agents/graph.py) 与 [platform_graph.py](app/agents/platform_graph.py) | 编排专家节点、质量检查及人工审批 |
| 异步素材 | [generation_jobs.py](app/services/generation_jobs.py) | 处理图片和视频任务的领取、执行、重试、取消与素材保存 |

MySQL 保存业务状态和审批记录，Redis 承载 Celery 队列，PostgreSQL 保存 LangGraph 检查点。人工审批期间 Worker 会结束本次执行。批准后系统再投递带审批结果的消息，由 Worker 恢复原工作流。

## 队列与调度

- `maintenance` 处理发件箱投递和运行巡检。[Beat 配置](app/worker/celery_app.py) 默认每 5 秒触发一次发件箱扫描，每 30 秒触发一次运行巡检。扫描由 Worker 执行。
- `agent.workflow` 处理注册工作流，`agent` 兼容商品运营直接投递。
- `generation` 用于启用 Celery 模式后的图片与视频生成。[媒体调度器](app/worker/generation_scheduler.py) 单独扫描到期的待执行任务。

## 模型配置

- 文本模型使用 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`。工作空间内已保存的配置可能覆盖环境变量。
- 百炼图片与视频使用 `IMAGE_PROVIDER=dashscope` 和 `VIDEO_PROVIDER=dashscope`，分别通过 `QWEN_IMAGE_*` 与 `WAN_VIDEO_*` 配置模型和生成参数。
- 如需使用即梦，将对应 Provider 设为 `jimeng`，按供应商要求配置 `IMAGE_*` 或 `VIDEO_*`。访问凭据仅保存在本地配置或工作空间设置中。

运行 `scripts/check_llm.py` 会发送真实模型请求。图片或视频连接测试也可能提交供应商任务并产生费用。取消本地任务后，已提交的外部请求仍可能执行。
