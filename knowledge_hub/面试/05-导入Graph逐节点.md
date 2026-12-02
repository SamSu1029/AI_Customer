# 文档导入 · 从点击上传到索引核验

> 学习目标：能解释每个节点读什么、产出什么，以及失败之后为什么不会直接影响正式知识。核对日期：2026-12-02。

## 01 · Graph 运行之前已经做了哪些事

前端 `ImportDrawer.vue` 收集文件；多次选取会追加到待提交列表，可移除误选项。提交时调用 `POST /api/v1/imports`，带文件、分类、submission_id、重复导入选项以及必要附件信息。

服务端校验文件数量、格式、大小和路径，计算批次指纹，处理幂等，再保存原件及业务记录。当前单批最多 20 个文档，单文档最多 20 MiB；图片附件另有规则。`synthetic` 标识是否为合成资料，不由文件名自动判断。

| 位置 | 主要动作 | 尚未意味着什么 |
| --- | --- | --- |
| API | 保存原件，创建 KnowledgeUnit、Revision、Task，尝试投递 | 文件还没全部解析成功 |
| Celery 消息 | 携带 task_id 和 attempt_id，送往 hub_ingestion | 队列里有消息不等于 Worker 已认领 |
| Worker | 原子认领当前 queued attempt，记录执行者，下载或恢复工作文件 | 还没进入第一个 Graph 节点 |
| 准备阶段 | 建立本次工作目录，恢复附件与可复用产物 | “准备文件”是外层阶段，不是第八个注册节点 |

源码：[knowledge.upload](D:/PythonProject/knowledge_hub/backend/app/knowledge.py)、[task_service.dispatch](D:/PythonProject/knowledge_hub/backend/app/task_service.py)、[execute_import](D:/PythonProject/knowledge_hub/backend/app/ingestion_service.py)。

## 02 · 真实 Graph 的节点与边

![导入 Graph：格式分支与七个处理节点](图解/07-导入Graph.svg)

`IngestionGraphRunner` 创建 `StateGraph(IngestionState)`，用 `add_node` 注册节点，用条件边分流文件类型，最后 `compile()` 得到可执行图。图只有格式分支，后面是一条公共处理链；没有模型自主选择导入工具的循环。

```python
# 从当前 graph.py 摘录关键结构
self.builder.set_entry_point(DetectDocumentType.name)
self.builder.add_conditional_edges(DetectDocumentType.name, self.route_document, {...})
self.builder.add_edge(ConvertToMarkdown.name, ProcessMarkdownImages.name)
self.builder.add_edge(ProcessMarkdownImages.name, SplitDocument.name)
self.builder.add_edge(SplitDocument.name, AttachMetadata.name)
self.builder.add_edge(AttachMetadata.name, EmbedChunks.name)
self.builder.add_edge(EmbedChunks.name, WriteMilvus.name)
self.builder.set_finish_point(WriteMilvus.name)
```

上面省略了路由目标字典，完整可运行代码见[graph.py](D:/PythonProject/knowledge_hub/backend/app/workflows/ingestion/graph.py)。PDF、DOCX、TXT 经过转换节点，MD 直接去图片处理。MD 无图片也会经过这个节点，只是没有图片描述请求。

<div data-walkthrough="ingestion"></div>

## 03 · State 是怎样传递的

`IngestionState` 是 TypedDict 描述的数据结构。节点接收当前 State，返回本节点更新的字段；Graph 合并更新，后续节点继续读。State 不放模型客户端或文件句柄。它描述一次内存执行的数据，不自动持久化为可恢复检查点。

```json
{
  "task_id": "A1（此路径实际使用 attempt_id）",
  "unit_id": "U1",
  "source_id": "R1（执行服务以 revision_id 传入）",
  "original_filename": "差旅标准.docx",
  "original_object_key": "knowledge_hub/v1/.../original.docx",
  "local_file_path": ".../A1/差旅标准.docx",
  "images": [], "chunks": [], "warnings": []
}
```

这是教学快照，省略部分字段。当前 `execute_import` 把 attempt_id 放入图内的 task_id，把 revision_id 放入 source_id；不能只看字段注释就认为它一定是数据库 Task.id。日志回查要结合外层任务与 attempt 关系。

流程中的核心变化：文件路径 → Markdown 路径 → 带图片描述的正文 → chunks → 带元数据 chunks → 带向量 chunks → 写入数量与集合名。进度与持久化由外层服务在节点前后处理。

## 04 · 节点一：detect_document_type

读取输入路径与文件名，识别支持的类型，并生成稳定文件标题。输出包括 `document_type`、`file_title`，MD 路径也在适当分支确定。空路径、非普通文件、不存在或不支持的格式会失败；文件内容大小与空正文还由上传及后续处理环节校验。

检测节点的结果驱动条件边：`pdf/docx/txt → convert_to_markdown`，`md → process_markdown_images`。这是程序条件路由，不是 LLM 路由。

源码：[detect_document_type.py](D:/PythonProject/knowledge_hub/backend/app/workflows/ingestion/nodes/detect_document_type.py)。

## 05 · 节点二：convert_to_markdown

| 格式 | 当前转换方式 | 关键产物与风险 |
| --- | --- | --- |
| PDF | MinerU 上传、轮询解析、下载产物并整理 | Markdown 和图片资源；外部服务可能超时或解析失败 |
| DOCX | Mammoth 转换并整理为 Markdown，提取图片 | 标题、表格、样式转换需要对原件抽查 |
| TXT | 按纯文本处理为后续可用表示 | 不应把文本中的 # 等误认成作者指定的 Markdown 结构 |
| MD | 跳过转换节点 | 仍要处理图片、切片与索引 |

节点主要输出 `markdown_path`。PDF 批次 ID 等信息可由 checkpoint 回调保留，重试时优先利用已有进度。外部解析任务与本地业务 Task 是两种不同任务，不能把 MinerU 批次 ID 当本地 task_id。

转换统一后续输入，不能保证复杂表格、扫描件、特殊排版完全保真。当前有已通过样例，也有暂缓的特定 PDF；文档质量要按实际来源核对。

源码：[convert_to_markdown.py](D:/PythonProject/knowledge_hub/backend/app/workflows/ingestion/nodes/convert_to_markdown.py)。

## 06 · 节点三：process_markdown_images

流程是发现图片引用、关联实际资源、受控获取图片、保存对象、按需调用视觉模型，最后把描述写入 Markdown alt，保留图片关联。人工修订还需要继承已存在的图片资源，重试要利用已保存的描述与对象。

```markdown
<!-- 教学示例：处理前 -->
![流程图](images/withdrawal.png)

<!-- 教学示例：处理后；原文目标路径保持可关联 -->
![提现状态流程：提交后等待审核，通过后进入处理中。](images/withdrawal.png)
```

描述进入文本检索，而原图片仍可在有权且被答案引用时展示。当前不是把所有图片直接存成多模态图片向量检索；主要是“图片语义转文字＋文本向量＋图片对象关联”。

视觉并发名额在同一个进程内共享，当前上限默认 16。两个导入线程不应各自放出 16 个互不限制的请求；多开进程则仍可能扩大总并发。某些图片描述失败可成为 warning，流程继续；损坏输入等错误也可能阻断，不能把所有失败都说成自动忽略。

源码：[process_markdown_images.py](D:/PythonProject/knowledge_hub/backend/app/workflows/ingestion/nodes/process_markdown_images.py)、[markdown_images.py](D:/PythonProject/knowledge_hub/backend/app/workflows/ingestion/markdown_images.py)。

## 07 · 节点四：split_document

先按 Markdown 标题层级建立章节，保留 `title_path`；忽略代码围栏中的伪标题。再处理普通长章节，目标长度 800 字符、重叠 100 字符。TXT 走纯文本切分，避免套用 Markdown 标题、表格语义。

| 情况 | 当前处理 | 代价 |
| --- | --- | --- |
| 短章节 | 保留章节块 | 很短的片段可能依赖标题或相邻段落 |
| 长普通正文 | 递归切分，补回章节标题 | 重叠减少边界信息损失，也增加索引量 |
| 表格章节 | 优先保留完整，避免二次拆开表格 | 切片可能超过 800 字符；极大表格会遇到其他上限 |
| 图片引用 | 保持引用及描述完整，记录图片对象键 | 描述长度可能影响最终切片大小 |

```json
{
  "chunk_index": 0,
  "title": "住宿标准",
  "title_path": ["差旅制度", "住宿标准"],
  "content": "## 住宿标准\n\n员工住宿上限为每人每天500元。",
  "chunk_id": "sha256(R1:0:正文) 的结果",
  "image_object_keys": []
}
```

该示例用于理解结构。实际 ID 是修订标识、全局序号和正文共同计算的 hash；同一修订同一切片重试可稳定，新建另一个修订则 ID 不同。800 是切分目标，不是绝对字数上限，更不是 800 tokens。

外层还限制每修订最多 10,000 片、单片最多 65,535 UTF-8 字节。当前参数是工程选择，尚无完整评测证明它对所有企业资料最优。

源码：[split_document.py](D:/PythonProject/knowledge_hub/backend/app/workflows/ingestion/nodes/split_document.py)、[ingestion_limits.py](D:/PythonProject/knowledge_hub/backend/app/ingestion_limits.py)。

## 08 · 节点五：attach_metadata

给每片补齐 unit_id、revision_id、source_id、file_title、original_object_key 和 content_hash。元数据连接文件、业务版本和索引，不是可有可无的标签。

外层 `execute_import` 收到该节点更新后，会上传 normalized.md 到 MinIO，并把 Revision.markdown、parsed_hash、markdown_object_key 与 Chunk 正文写入 PG。注意：这些数据库提交发生在外层服务，不是在 Graph 的 attach_metadata 函数里偷偷完成。

因此要分开理解：节点生成数据；服务层在正确的状态与权限边界提交数据。只看 graph.py 会漏掉业务持久化的关键动作。

源码：[attach_metadata.py](D:/PythonProject/knowledge_hub/backend/app/workflows/ingestion/nodes/attach_metadata.py)、[ingestion_service.py](D:/PythonProject/knowledge_hub/backend/app/ingestion_service.py)。

## 09 · 节点六：embed_chunks

每批 10 个切片，拼接“文件标题＋章节路径＋正文”作为编码文本，由本地 BGE-M3 返回 dense 和 sparse。两种向量数量都必须与输入一致，再按序写回各切片，防止向量与正文错配。

```text
文件：差旅标准
标题路径：差旅制度 / 住宿标准
正文：员工住宿上限为每人每天500元。
```

标题为脱离原文的片段补充上下文。content_hash 仍针对切片正文，不把向量数值当正文 hash。Dense 表达整体语义，sparse 是模型学习的稀疏词项表示，不能直接称为 BM25。

模型在进程内缓存，推理有锁；两个导入任务可以重叠 IO 和外部调用，但不等于本进程同时运行两次 GPU 编码。首次加载模型、CPU 内存、GPU 显存均可能影响这一阶段。

源码：[embed_chunks.py](D:/PythonProject/knowledge_hub/backend/app/workflows/ingestion/nodes/embed_chunks.py)、[embedding.py](D:/PythonProject/knowledge_hub/backend/app/integrations/embedding.py)。

## 10 · 节点七：write_milvus

根据真实 dense 向量长度确定维度，检查/创建集合与索引，再按稳定切片主键分批 upsert。当前 dense 索引为 IVF_FLAT/COSINE，sparse 为 SPARSE_INVERTED_INDEX/IP。这些是当前代码设置，不代表经过所有数据规模的最优选型。

写入后，以 source_id 查询该修订 ID/hash 清单，用 Strong 一致性读回并比较集合，匹配才算索引核验完成。当前 `replace_source_chunks` 实际执行稳定主键 upsert，不删除其他发布版本；阅读源码不能只根据方法名或旧注释猜测行为。

```text
预期：{C1: H1, C2: H2}
读回：{C1: H1, C2: H2}  → 一致
读回：{C1: H1}           → 清单不完整，不能标记 ready
```

源码：[write_milvus.py](D:/PythonProject/knowledge_hub/backend/app/workflows/ingestion/nodes/write_milvus.py)、[MilvusStorage.replace_source_chunks](D:/PythonProject/knowledge_hub/backend/app/integrations/milvus.py)。

## 11 · Graph 结束之后：ready、发布与授权

外层计算 manifest_hash，提交 `Revision.status=ready`、`Task.status=completed`，再发送终态事件。索引写入完成不等于自动发布。管理员核对后调用发布接口，并配置符合业务范围的阅读授权。

![修订处理与正式发布分开](图解/04-修订与发布.svg)

一份原来已发布 R1 的知识，编辑产生 R2 时，R2 失败不会把 R1 自动撤下。发布检查 ready、对象归属及 expected_row_version，再切换 active_revision_id。当前不按文件名自动替换旧知识。

## 12 · 进度、重试和恢复如何串起来

`on_node_start` 在执行节点前更新阶段开始时间；外层收到完成更新后记录结束时间并发布 progress。PG 保存当前 attempt 的 `ingestion_progress`，Redis Stream 承载实时通知，API 通过 SSE 转发，前端可以回查快照。

![节点进度从 Worker 到页面](图解/11-任务与进度.svg)

页面提交后自动显示批次状态；点击文件可查看节点细节。当前运行节点显示开始时间，完成节点显示完成时间。日志另有耗时；页面并非每个节点都有独立“耗时秒数”列。

当前没有启用 LangGraph checkpointer。重试不是在某条 Python 指令处原地恢复：外层重建图输入，复用已有 Markdown、冻结切片、图片描述缓存和外部解析批次，重新经过受控步骤。图的节点可由 `overrides` 替换为带恢复能力的实现，如 FrozenSplit。

| 故障 | 当前处理思路 | 需要核对 |
| --- | --- | --- |
| 投递不确定 | PG queued 且待投递，后续补发 | 重复消息由认领及 attempt 防重 |
| 解析/视觉失败 | 报错或记录可恢复进度/警告 | 原因、产物与重试资格 |
| 向量写一部分 | 不 ready，重试稳定 ID upsert 后核验 | 旧发布版本不受新修订失败直接影响 |
| Worker 退出 | 本机执行者检查识别中断，显式重试 | 旧 attempt 确实停止，避免重复工作 |
| 用户取消/权限变化 | 在检查点停止提交后续业务结果 | 已发外部请求不一定立即被物理取消 |

## 13 · 自测与实际观察

1. MD 为什么没有“转换 Markdown”，却仍有图片节点？
2. 为什么 800 字符不是每片最终绝对上限？
3. attach_metadata 后哪个函数把正文写入 PG？
4. 重试 ID 稳定是否等于重复上传不同修订也共用 ID？
5. 页面看到 completed 后，普通用户为什么仍可能读不到？

<details>
<summary>参考判断</summary>

MD 本来就是公共格式，图片处理属于所有格式的公共链。标题、表格和图片完整性会影响长度，另有字节上限。写 PG 的是 execute_import 外层。ID 稳定限定同修订、顺序与正文；新修订会不同。completed 仅说明导入完成，还需正式发布、启用与授权。

</details>

已有浏览器证据见[实战演练](D:/PythonProject/knowledge_hub/面试/09-源码导读与实战演练.md)。继续阅读[检索 Graph 与问答 Agent](D:/PythonProject/knowledge_hub/面试/06-检索Graph与问答Agent.md)。
