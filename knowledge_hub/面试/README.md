# Knowledge Hub 项目全解与面试资料

这套资料用于全面理解企业知识平台的业务和技术，再把理解转成面试表达。内容按当前代码核对，明确区分已实现、已有验证和生产演进。更新日期：2026-12-02。

**先打开 [离线图文阅读版](D:/PythonProject/knowledge_hub/面试/Knowledge-Hub-面试阅读版.html)。** 无需启动项目或联网；包含 9 篇正文、12 张图解和 3 组流程步骤讲解，支持搜索、章节目录、追问折叠、图片放大与打印当前材料。

## 推荐顺序

| 顺序 | 材料 | 要学会什么 |
| --- | --- | --- |
| 1 | [业务与系统地图](D:/PythonProject/knowledge_hub/面试/01-企业项目讲解.md) | 业务角色、流程、模型 / Agent / Graph / Worker 的区别 |
| 2 | [数据模型与权限](D:/PythonProject/knowledge_hub/面试/04-数据模型与权限.md) | 单元、修订、切片、发布、四维 OR 授权、历史依据 |
| 3 | [导入 Graph 逐节点](D:/PythonProject/knowledge_hub/面试/05-导入Graph逐节点.md) | 7 个节点的输入、动作、输出、失败与 State 变化 |
| 4 | [检索 Graph 与问答 Agent](D:/PythonProject/knowledge_hub/面试/06-检索Graph与问答Agent.md) | 并行召回、两层融合、重排、补查循环、预算与生成 |
| 5 | [知识运营与对外集成](D:/PythonProject/knowledge_hub/面试/07-知识运营与对外集成.md) | FAQ、缺口诊断 Agent、补充复测、看板与纯检索接口 |
| 6 | [工程运行与生产设计](D:/PythonProject/knowledge_hub/面试/08-工程运行与生产设计.md) | 启动、任务可靠性、进度、资源、排障、评测与恢复 |
| 7 | [源码导读与实战演练](D:/PythonProject/knowledge_hub/面试/09-源码导读与实战演练.md) | 源码路线、接口地图、真实进度截图、六个带答案练习 |
| 8 | [面试口述与追问](D:/PythonProject/knowledge_hub/面试/02-面试口述与追问.md) | 开场、32 个追问、问题处理案例、演示路线 |
| 9 | [简历项目描述](D:/PythonProject/knowledge_hub/面试/03-简历项目描述.md) | 项目成果、岗位侧重、职责和真实测量口径 |

数字文件名前缀保留既有链接兼容性；阅读版按上表学习顺序排列。

## 文件说明

| 目录 / 文件 | 用途 |
| --- | --- |
| 9 篇 Markdown | 正式正文，由项目顾问统一维护 |
| Knowledge-Hub-面试阅读版.html | 单文件离线阅读版，内嵌图像与流程交互 |
| 图解/图解定义.json、12 张 SVG | 图解内容与可独立打开的矢量图 |
| 图解/流程讲解.json | 导入、检索、Agent 的教学步骤与示例状态；不是运行日志 |
| 图片/ | 既有验收与本机导入进度截图，正文说明验证边界 |
| 工具/ | 图解与 HTML 生成工具，不参与业务应用 |
| 归档/ | 改版前资料备份，包含 2026-11-30 版本 |

HTML 可以单文件分享；源码和工程证据不会随 HTML 打包。本机源链接基于 `D:/PythonProject/knowledge_hub`，其他电脑应在对应仓库查找。材料不包含真实密码、Token 或模型密钥。

## 更新方式

在项目根目录执行：

```powershell
.\backend\.venv\Scripts\python.exe .\面试\工具\build_diagrams.py
.\backend\.venv\Scripts\python.exe .\面试\工具\生成阅读版.py
```

先修改正文、图解定义和流程讲解，再重新生成。图解脚本只用 Python 标准库；HTML 脚本使用当前虚拟环境已有的 markdown-it-py 和 BeautifulSoup。

本次改版只更新学习资料及其生成工具，没有改业务代码、启动额外模型任务或重新执行全套验收。

本轮校核覆盖正文与源码入口、本地链接、图解渲染、流程数据、HTML 唯一标识与初始化依赖、JavaScript 语法。已修复新增数据篇与阅读器元数据的 ID 冲突。内置浏览器策略拒绝本地 file 协议，因此未完成浏览器实际点击与响应式布局验收；没有将离线结构检查冒充页面验收。
