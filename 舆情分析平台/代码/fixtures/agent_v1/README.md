# Agent固定回放 v1

这是显式脚本动作，不是真实模型或自主决策证据。不匹配输入即以MOCK_NOT_SUPPORTED停止，不向live切换。

输入仅支持：基础分析mock、向量fixture，事件包含electronics_v1/raw.jsonl完整14条原文（external_id及SHA-256完全匹配，无新增/缺失），时间字符串为2026-11-20T09:00:00+08:00至2026-11-20T11:00:00+08:00。实际内部来源ID、事件ID、run ID和冻结时间可不同；脚本不使用风险值或聚类标签作事实断言，不假装验证其质量。包含迟到数据、原文变动、事件分割或其他问题时不支持本回放。

三种问题必须逐字匹配：

- dispute：当前主要争议是什么？
- check：现有材料能否支持产品存在安全问题？
- response：根据当前证据拟定回应与下一步行动。

通过B2 create_investigation以agent_mode=mock创建，再调用agent_runner.execute_investigation(job_id)。B4接入前无新增HTTP入口。本批不启动服务。

decisions.json中的占位符只绑定本次M01内部ID/hash/原文、snapshot_hash、材料交接ID及执行器刚生成的候选ID/hash和复核包ID；没有表达式执行或用户指定路径。三场景为不同固定工具序列，仍真实执行本地工具、交接、候选保存和复核检查。mock每步计决策/工具预算，但没有远端请求用量；模型标识为explicit-fixture-agent-v1。

输出始终包含固定回放和材料范围限制。统计依然来自基础分析，不从本脚本生成。真实模型遵从性、内容质量和时延留待另行授权验证。
