# 澄观 · 舆情分析平台

面向品牌事件的舆情监测与研判工作台，提供模拟多源输入、清洗去重、情感与观点分析、风险统计、人工处置、多 Agent 研判和 Markdown／PDF 报告。

当前本期核心功能已实现，三场景回放及一个真实多 Agent 案例已完成。真实案例使用 qwen3.8-max，4 次请求完成原文读取、角色交接、起草和独立复核，结果为有限证据下的待审核稿。生成内容须人工审核；历史基础分析仍有引用失败、观点错分和事实表述质量限制，不宣称生产可用或准确率达标。

## 目录与用途

| 用途 | 位置 |
|---|---|
| 后端代码 | `代码/backend/app/`：FastAPI、SQLite、单 worker、多 Agent 执行器 |
| 前端代码 | `代码/frontend/src/`：Vue 3、Vite、ECharts |
| 启停脚本 | `代码/start.ps1`、`代码/stop.ps1` |
| 配置与依赖 | `代码/config/model.env.example`、`代码/backend/requirements.lock`、前端 package 文件 |
| 模拟数据 | `代码/fixtures/electronics_v1/`、`代码/fixtures/agent_v1/` |
| 测试 | `代码/backend/tests/`；历史必要验证日志在 `代码/evidence/tests/` |
| 报告与验证证据 | `代码/evidence/`：已有报告、界面截图、B24 脱敏结果 |
| 工程文档 | [documents](documents/README.md)：六阶段文档及当前验收范围 |

保留已有运行目录关系，避免为目录名称调整业务代码。此项目独立维护，与仓库中的其他项目没有运行依赖。实际凭据、模型权重、虚拟环境、node_modules、运行数据库和缓存均不提交。

## 安装与启动

本机历史环境为 Windows、Python 3.12、Node.js 24；依赖版本以锁文件为准，全新环境安装尚未独立验收。无需 GPU；默认模拟模式不需要模型服务或模型权重。

在本目录打开 PowerShell：

```powershell
cd 代码
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -r backend\requirements.lock
.\.venv\Scripts\python.exe -m playwright install chromium
cd frontend
npm ci
npm run build
cd ..
.\start.ps1
```

若 `torch==2.9.1+cpu` 无法从默认索引安装，先运行 `uv pip install --python .venv\Scripts\python.exe --index-url https://download.pytorch.org/whl/cpu torch==2.9.1+cpu`，再安装锁文件。PDF 导出需要 Playwright Chromium 和可用中文字体。

打开 <http://127.0.0.1:8765>。本机演示账号为 `analyst`、`pr`、`admin`，密码均为 `Demo2026!`；仅用于本机回环演示。停止时在 `代码` 目录运行 `.\stop.ps1`。

用 analyst 载入演示事件，查看统计与来源；用 pr 执行回应研判并采纳为草稿；用 analyst 预览和导出报告。模拟 Agent 使用固定问题，详见[运行说明](代码/README.md)。不要把回放称为真实模型分析。

## 真实模型与已有结果

默认模型为 `qwen3.8-max`，关闭思考。真实模式需要自行配置服务连接和相应额度；基础真实分析还需本地向量模型。配置示例没有凭据，默认启动不会外发数据。启用方法与额度说明见[运行说明](代码/README.md)。无需安装或运行仓库中的其他项目。

本仓库提供[B24 执行摘要](代码/evidence/b24/live-once/execution-summary.json)与[研判正文及业务记录](代码/evidence/b24/live-once/result-and-business-trace.json)。这些是既有试验的脱敏证据，基础分析为 mock/fixture，Agent 为 live；未附历史运行库，不能直接在新库中打开同一任务。14 条虚构原始样本去重为 12 条，B24 聚焦 M01、M05 两条反馈。

## 完成情况与限制

- 已有功能证据：导入去重、统计风险、权限、处置草稿、三场景研判、人工采纳、报告导出及数据库一致备份恢复。
- 真实研判：一个双角色案例闭环成功，有限证据结果需人工审核，企业已采取动作等表述须核实。
- 历史基础分析：M06/M12 保留 unknown，M08 观点错分及事实强化问题未取得完整实模关闭证据；参考标签未经人工确认。
- 范围边界：模拟信源、预写 OCR/ASR 文本、站内通知、单机单 worker；无自动发布、真实平台采集或生产部署。

详见[验收与测试记录](documents/阶段5-测试计划与测试用例.md)。本次只整理已有成果并检查交付路径，不把历史测试写成本次重新执行。完整本地历史、原始诊断及未选入的证据仍在原项目保留，见[整理说明](documents/整理与交付说明.md)。
