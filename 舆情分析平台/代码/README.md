# 澄观舆情分析平台

本项目使用虚构消费电子数据。默认在 Windows 本机回环运行 API、单 worker 和构建后的网页，支持导入、风险研判、Agent 调查、人工采纳及报告导出。

## 安装与启动

准备 Python 3.12、Node.js 24 和 uv，在本目录用 PowerShell 执行。前端资源由构建命令生成。全新环境安装尚未实测。

```powershell
uv venv --python 3.12 .venv
uv pip install --python .\.venv\Scripts\python.exe --index-url https://download.pytorch.org/whl/cpu torch==2.9.1+cpu
uv pip install --python .\.venv\Scripts\python.exe -r backend\requirements.lock
Push-Location frontend
npm ci
npm run build
Pop-Location
.\start.ps1
```

锁定的 PyTorch CPU 版本从官方 CPU 索引安装。需要 PDF 导出时运行 `.\.venv\Scripts\python.exe -m playwright install chromium`，本机还需有中文字体。访问 `http://127.0.0.1:8765`，使用演示角色 `analyst`、`pr` 或 `admin`，密码均为 `Demo2026!`。完成后在本目录运行 `.\stop.ps1`。

## 默认回放

以 `analyst` 载入完整 14 条演示样本，沿用北京时间 2026-11-20 09:00–11:00 和基础 `mock/fixture`。在事件研判页选择 Agent `mock`，按场景使用以下精确问题：

- 争议梳理：当前主要争议是什么？
- 材料核对：现有材料能否支持产品存在安全问题？
- 回应建议：根据当前证据拟定回应与下一步行动。

分析师和公关可发起前两类，`pr` 可发起回应建议并采纳为待审核草稿。分析师可将同范围研判纳入专项报告。管理员可在「监测配置 → 模型预算」设置请求次数、输入及输出 token 上限。新研判取配置与平台上限的较小值，已有任务保留创建时额度。

## 可选真实模式

将 [配置示例](config/model.env.example) 复制为 `config/model.env`。自行准备可用的 OpenAI 兼容服务、密钥和本地向量模型目录。示例变量 `embedding_model` 供基础 `local` 聚类使用，`mock/fixture` 无需模型权重。默认 Agent 实模为 `qwen3.8-max`，对精确匹配的 Max 和 Flash 请求关闭思考。仅在明确要执行真实调用时开启：

```powershell
Copy-Item .\config\model.env.example .\config\model.env
# 编辑 config/model.env 后启动
.\start.ps1 -EnableLive
```

需要读取别处配置时可传 `-ModelConfigPath` 和文件的绝对路径。真实调用可能产生费用。系统中的风险值为样本演示，OCR/ASR 为预写模拟文本，回应仍须人工审核。

## 证据

- 固定回放：[争议](evidence/b5/20261124-114442-770/dispute.png) · [材料核对](evidence/b5/20261124-114442-770/check.png) · [回应](evidence/b5/20261124-114442-770/response.png) · [报告采纳](evidence/b5/20261124-114442-770/report-origin.png)。
- 报告样例：[PDF](evidence/b6/adopted-investigation-report.pdf) · [Markdown](evidence/b6/adopted-investigation-report.md)。
- B24 真实 Agent 单案例：[结果与执行记录](evidence/b24/live-once/result-and-business-trace.json) · [用量摘要](evidence/b24/live-once/execution-summary.json)。基础分析沿用 `mock/fixture`，真实 Agent 结果为受限可用。仓库提供证据文件，B24 的本机运行库另存。
- [历史验收记录](evidence/验收记录.md) · [已有验证日志](evidence/tests/)。历史证据为去除本机路径及配置来源标识的副本，保留测试状态、错误和用量。部分旧证据索引引用原工作区其他历史材料。
