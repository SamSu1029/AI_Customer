# 检索 Graph 与问答 Agent · 跟踪一个问题的全部过程

> 学习目标：把一次用户提问拆成业务轮次、Agent 动作、图节点、检索候选和模型请求，解释每一层为什么存在。核对日期：2026-12-02。

## 01 · 从发送问题开始

前端先持有 Conversation，再向 `POST /api/v1/conversations/{id}/turns` 提交 question 与 idempotency_key。API 校验会话归属、chat.ask 和运行前提，创建 QueryTurn 与 Task；原样重复提交通过幂等标识识别。

提交入口先尝试精确 FAQ；未命中才进入后台链。Worker 还会尝试语义 FAQ；未命中再执行问答。默认 `DEFAULT_QUERY_MODE="agent_v1"`，因此新的正常问答走受控 Agent 路径。代码保留 basic 路径，阅读时不能把它误认为所有当前提问的唯一入口。

![问答端到端时序](图解/03-问答时序.svg)

| 层次 | 做什么 | 数据或入口 |
| --- | --- | --- |
| API | 身份、幂等、归属、精确 FAQ、受理 | query_api.submit_turn |
| Worker | 认领 attempt、语义 FAQ、选执行方式 | query_worker._run_claimed |
| 问答 Agent | 路由、分点、选择受控工具、结束 | prepare_agent |
| 检索工具 | 当前权限下执行内部检索图 | AgentTools.search_knowledge |
| 生成 | 按授权依据组织答案和引用 | stream_agent_answer |
| 提交与展示 | 保存结果、用量、依据，发送事件、拉取终态 | query_service、task_api、Query.vue |

源码：[query_api.py](D:/PythonProject/knowledge_hub/backend/app/query_api.py)、[query_worker.py](D:/PythonProject/knowledge_hub/backend/app/query_worker.py)。FAQ 详情放在运营篇。

## 02 · 路由为什么有 simple、agent、clarify

`Route` 是结构化输出：route、query、最多 3 个 points、clarification。query 可利用当前有权的历史补全指代。分点必须来自用户当前问题中的独立待回答事项，不应把“员工、试用期、今年”等背景词机械拆成多个问题。

| 提问 | 可能路由 | 后续动作 |
| --- | --- | --- |
| “员工住宿每日上限多少？” | simple | 直接调用一次 search_knowledge，再根据结果回答 |
| “住宿上限多少，报销几天内提交？” | agent | 登记 q1/q2，决策先查什么、是否补查 |
| “这个可以报吗？”且历史无对象 | clarify | 返回具体澄清问题，结束本轮等待用户补充 |

这是有约束的模型选择，不能承诺每次同一句话必定输出同一路由。单事实问题也可能因为需要补查选择 agent；simple 表示一次知识工具检索通常足够，不代表只调用一次模型，也不表示绕开 HyDE、重排或权限。

```json
{
  "route": "agent",
  "query": "员工住宿上限是多少，报销在几天内提交？",
  "points": ["住宿上限是多少", "报销在几天内提交"],
  "clarification": ""
}
```

这是教学路由样例。服务端会验证结构并筛选分点，再建立 q1、q2 映射。

## 03 · 检索 Graph 的实际结构

![检索 Graph 的并行分支、汇合与重排](图解/08-检索Graph.svg)

注册的处理节点包括 `SearchMilvus`、`SearchHyde`、`FuseRRF`、`Rerank`。basic 模式还注册前置 `LoadContextAndRewrite`；Agent 模式由外层完成历史/路由与问题准备，进入检索图时不再重复执行该前置节点。

```python
# graph.py 中的关键结构
builder.add_edge(entry, SearchMilvus.name)
builder.add_edge(entry, SearchHyde.name)
builder.add_edge([SearchMilvus.name, SearchHyde.name], FuseRRF.name)
builder.add_edge(FuseRRF.name, Rerank.name)
builder.add_edge(Rerank.name, END)
```

两个检索分支并行执行，列表形式的汇合边等待两路结束，再触发一次 RRF。它不是先直接检索失败再尝试 HyDE。输出是筛选后的原文依据，最终答案生成在图外。

<div data-walkthrough="query"></div>

### State 中的重要字段

| 字段 | 谁写入 | 后面用于什么 |
| --- | --- | --- |
| task_id、attempt_id | 调用方 | 检查当前任务与身份 |
| original_query、rewritten_query、history | basic 前置节点或 Agent 外层 | 召回与历史依赖 |
| allowed_revisions、denied_revisions | 当前 PG 权限查询 | 可读召回范围与受限探测范围 |
| direct_chunks | SearchMilvus | 直接分支候选 ID/hash/分数 |
| hyde_chunks、hyde_warning | SearchHyde | 假设召回候选与不确定性 |
| retrieved_chunks | FuseRRF | 融合后的最多 10 个候选 |
| reranked_chunks | Rerank | 含 PG 原文和标题的最终依据 |
| retrieval_audit、warnings | 各阶段汇总 | 解释结果、诊断不确定性与成本 |

源码：[graph.py](D:/PythonProject/knowledge_hub/backend/app/workflows/query/graph.py)、[state.py](D:/PythonProject/knowledge_hub/backend/app/workflows/query/state.py)、[nodes.py](D:/PythonProject/knowledge_hub/backend/app/workflows/query/nodes.py)。

## 04 · 前置上下文与问题改写

basic 的 `LoadContextAndRewrite` 从数据库读取原问题、可读范围和可用历史；有历史才尝试改写。例如上一轮问住宿标准，这轮问“那报销多久内提交”，改写补足话题。改写期间若历史依据被撤销，后续检查不能继续使用失效依赖。

默认 Agent 路径由 route 结合历史输出 query，避免再调用同一个前置改写节点。历史会登记为本轮依赖，即使最终只是提出澄清，也不能把曾使用的历史当作没有影响。

页面历史可以分页查看；模型上下文只取最近最多 10 轮中的有效内容，再控制每轮长度和 JSON 字节数。`_history_for_prompt` 当前限制约 8,000 UTF-8 字节，Agent 请求另受整体输入预算约束。这些是工程限额，不是精确 token 计算。

## 05 · SearchMilvus：dense 和 sparse 怎么配合

问题通过 BGE-M3 得到 dense 与 sparse 表示，分别提交 Milvus ANN 请求，均携带可读发布修订过滤。dense 使用语义相近程度，sparse 提供学习得到的词项信号，能补充一些名称、术语等匹配信息。

当前每路候选上限 10，使用 `WeightedRanker(0.8, 0.2)` 做分支内部混合，返回最多 10 个候选。Milvus ranker 处理不同度量的分数，不能把最终分数简单解释成“原始余弦×0.8＋原始稀疏内积×0.2”，也不能解释成答案正确概率。

```text
教学表达：
问题向量 → dense 候选 ┐
                     ├─ 加权混合 → 直接分支候选
问题稀疏表示 → sparse ┘
共同过滤：revision_id 属于当前允许范围
```

返回核心为 chunk_id、unit_id、revision_id、content_hash、score。正文读取在后续 PG 复核环节完成，不能直接信任索引副本。

源码：[search.py](D:/PythonProject/knowledge_hub/backend/app/workflows/query/search.py)、[milvus.py](D:/PythonProject/knowledge_hub/backend/app/integrations/milvus.py)。

## 06 · SearchHyde：假设文字为什么能帮助召回

聊天模型先根据问题生成一段可能包含答案表达方式的假设文本；当前实现把问题与截取的假设文本一起编码，再做同样的混合召回。例如“多久报销”可以借助“差旅结束、自然日、提交材料”等表达找到制度段落。

假设文本不是真实答案，不能作为引用。最终证据仍必须是检索到、通过权限与 hash 核验的真实切片。HyDE 失败时可保留直接分支结果，并写 warning；后续可能标成待核实，不能把外部模型失败等同“库里没有资料”。

它增加一次生成与一次编码/召回，效果与延迟需要对比评测。当前没有完整消融结果证明所有问题都受益。对外纯检索与运营诊断检索不走这条 HyDE 分支。

## 07 · FuseRRF：为什么有两层融合

第一层是各分支内部的 dense/sparse 加权混合；第二层才是直接分支与 HyDE 分支之间的 RRF。RRF 根据排名融合，不直接比较两路原始分数。

| 教学候选 | 直接排名 | HyDE 排名 | RRF = 各路 1/(60+rank) 之和 |
| --- | --- | --- | --- |
| C1 | 1 | 2 | 1/61＋1/62 ≈ 0.03252 |
| C2 | 2 | 无 | 1/62 ≈ 0.01613 |
| C3 | 无 | 1 | 1/61 ≈ 0.01639 |

这个例子融合后为 C1、C3、C2。同一 chunk 跨分支出现按 ID 去重并累加，同时核验身份字段与 hash 一致。保留最多 10 个候选，再交重排。RRF 分数只是排序信号，不能说 0.03 代表 3% 的正确率。

## 08 · Rerank：拿到原文后再次判断相关性

重排节点先从 PG 核验候选：unit/revision 对应、当前发布、阅读授权、Chunk.content_hash。通过后读取真实正文与 title_path。把“问题＋候选正文”发送重排服务，按分数排序，执行最低分阈值并截取 top_k。

重排请求期间权限可能变化，所以返回后再核验。Agent 场景还会先限制候选输入字节；如果预算裁剪候选，要记录 limited，不能假装完整检查了全部资料。

当前结果有独立的重排相关性、混合召回分数与 RRF 排序分数，各自语义不同。阈值是配置参数，需结合模型与问题集评测，不能把所有分数统一按一个阈值比较。

### 如何区分资料不足和无权访问

问答链还有受限探测：对不可读范围做受限的标识/分数探测，帮助判断“存在可能相关但无权的知识”。受限正文不提供给回答模型，不作为答案依据。该探测失败或范围变化时需要保留不确定性。

| 结果 | 产品含义 | 不能混同 |
| --- | --- | --- |
| answered | 有可用依据和回答 | 不代表逐句事实已自动证明 |
| no_evidence | 当前链路足够确定，但资料不足 | 不等于依赖超时 |
| restricted / partial_restricted | 存在受限依据，全部或部分无法回答 | 不应该创建“补更多资料”的同类缺口 |
| indeterminate | 尚不能可靠判断覆盖情况 | 可能由范围变化、警告或预算限制引起 |
| technical_error | 本轮技术执行失败 | 用户可显式重试，但不是所有故障自动重跑 |

源码：[query_result.py](D:/PythonProject/knowledge_hub/backend/app/query_result.py)。

## 09 · 问答 Agent 的决策循环

![问答 Agent：观察、工具与停止条件](图解/09-Agent决策.svg)

模型输出一个动作，服务端校验后显式分发工具；结果转成新的观察，再询问下一步。外层在 `prepare_agent` 中，不是额外注册的一张自主 LangGraph。

| 动作 | 参数 | 服务端约束 |
| --- | --- | --- |
| search_knowledge | question、subquestion_id | 只允许 q1/q2/q3 已登记分点，工具内执行当前 ACL 检索 |
| read_context | anchor_ref、before、after | 锚点必须本轮已返回，同修订邻近片段；前后各最多 2 片 |
| finish | 各分点与 references | 必须查过该点，引用属于该点已返回的依据 |
| clarify | clarification | 必要条件不足时提出具体追问，结束本轮 |

```json
{
  "name": "search_knowledge",
  "arguments": {"question": "员工报销提交期限", "subquestion_id": "q2"}
}
```

该例表示模型的函数动作，不是前端 API 请求。模型不能传任意用户 ID、SQL、文件路径或调用未注册的工具。`read_context` 是按已确认锚点到 PG 读取附近原文，不是全库再搜一遍。

<div data-walkthrough="agent"></div>

### 一个跨文档问题的教学轨迹

1. 路由登记 q1“住宿上限”和 q2“报销期限”。
2. 搜索 q1，得到 C1；搜索 q2，得到 C8。
3. C8 缺少适用条件时，按 C8 锚点补读同修订 C9。
4. finish 明确 q1 用 C1、q2 用 C8/C9；服务端检查映射。
5. 原文依据交给最终生成，输出两项事实及对应引用。

这是可能的执行路径，不是宣称每次都会固定执行三次工具。简单问题会直接查一次；有足够依据可以更早结束，资料不足或预算耗尽则保留未解决点。

## 10 · 预算与结构纠正

| 当前限制 | 控制的东西 |
| --- | --- |
| 4 次知识工具 | 搜索和上下文补读共同计数 |
| 6 次 decision | 限制循环决策次数 |
| 16 次受计数管理的模型调用 | 路由、决策、HyDE、重排、生成等，重排也计入 |
| 每 attempt 120 秒 | 执行预算；不包含此前排队，不是请求 SLA |
| 输入 12,000 UTF-8 JSON 字节 | 不是精确 token 计数 |
| 单次申请输出最多 2,000 tokens | 各阶段还可以申请更少 |

问答路由/决策对缺动作、解析、必要字段缺失或校验错误等限定 code，初次失败后最多再纠正 3 次。纠正仍占原预算，未知动作、多动作、截断、API 错误不是全部自动三次重试。已执行工具与最终正文不会因为结构纠正而整轮重放。运营诊断目前没有启用同样的三次纠正参数。

若已取得部分依据，预算或结构异常可能产生不确定/部分结果；完全没有可用依据时可能技术失败。预算检查不能保证立即强制中止正在进行的所有本地编码或外部请求。

源码：[agent_budget.py](D:/PythonProject/knowledge_hub/backend/app/workflows/query/agent_budget.py)、[agent_flow.py](D:/PythonProject/knowledge_hub/backend/app/workflows/query/agent_flow.py)、[agent_tools.py](D:/PythonProject/knowledge_hub/backend/app/workflows/query/agent_tools.py)。

## 11 · 最终答案、引用与图片怎样形成

最终生成使用问题、可用历史和编号真实依据。模型组织表达、综合条件，但不能把 HyDE 文本或不存在的规则当原文。服务端解析引用编号，并映射为本轮切片定位；依据不存在、失效或编号不符合契约时不能照单展示。

可见引用与完整生成依据分开保存。输入过模型的历史与切片可能比最终引用更多，撤权检查要覆盖这些依赖。当前没有逐句语义蕴含验证，因此“有引用”只说明能够追溯，不自动证明每句话都被原文支持。

图片取自实际引用切片关联的资源，受权限与来源检查。模型没有引用含图切片时，不展示对应图片属于正常行为。查询“文档测了哪些转换能力”和查询“图片中央写了什么”可能引用不同片段，不能仅按图片出现与否判断回归。

源码：[answer.py](D:/PythonProject/knowledge_hub/backend/app/workflows/query/answer.py)、[query_images.py](D:/PythonProject/knowledge_hub/backend/app/query_images.py)、[query_agent_execution.py](D:/PythonProject/knowledge_hub/backend/app/query_agent_execution.py)。

## 12 · 流式是怎样到达页面的

模型真实增量 → Worker `answer_delta` → Redis Stream → API SSE → 前端缓冲/逐帧绘制。它包含后端真实流和前端显示优化两部分；平滑不能提高模型生成速度，也不消除排队时间。

每个流属于 task_id＋attempt_id。断线按游标和任务快照恢复，前端不能将旧 attempt 增量拼到新回答。最终结果以服务端完成快照为准；事件过期、缺口或发送失败时需回查状态。

SSE 转发/回放也复核身份和依据。浏览器断开通常不等于业务任务立即取消；用户显式取消和重新提交/重试各有不同语义。问答阶段事件的粒度与导入七节点明细不同，不能声称两者都有完全相同的节点开始结束时间表。

前端入口：[queryApi.ts](D:/PythonProject/knowledge_hub/frontend/src/queryApi.ts)、[Query.vue](D:/PythonProject/knowledge_hub/frontend/src/views/Query.vue)、[ChatMarkdown.vue](D:/PythonProject/knowledge_hub/frontend/src/views/ChatMarkdown.vue)。

## 13 · 本章自测

1. Agent 模式为什么没有再执行 LoadContextAndRewrite？
2. dense/sparse 混合与 RRF 融合分别发生在哪里？
3. simple 为什么仍可能产生多次模型调用？
4. 模型传来一个从未返回过的 anchor_ref 能否读取？
5. HyDE 超时能否直接判断知识缺口？
6. 回答有 [1] 是否等于逐句事实验证成功？

<details>
<summary>参考判断</summary>

Agent 路由已经结合历史准备 query。分支内部混合 dense/sparse，分支之间再做 RRF。simple 省去循环补查，但搜索工具仍可能做 HyDE 和重排，之后还需生成。未知锚点被拒绝。HyDE 超时留下链路不确定性。引用可追溯与语义支持正确是不同验证层次。

</details>

继续阅读[知识运营与对外集成](D:/PythonProject/knowledge_hub/面试/07-知识运营与对外集成.md)。
