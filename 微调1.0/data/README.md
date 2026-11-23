# 数据来源与划分

数据为合成案例，不是真实客户记录。原始业务范围来自交易客服需求；样例由既有项目生成并作代理证据复核。`source.human_review`为`not_performed`，不能冒称全量人工标注已完成。

| 文件 | 样例数 | 原始案例组 | 用途 |
|---|---:|---:|---|
| raw/train.jsonl | 200 | 40 | 训练 |
| raw/validation.jsonl | 40 | 10 | 验证loss与选checkpoint |
| raw/development_probe.jsonl | 12 | 6 | 开发诊断，来自训练集 |

训练与验证原始组无交集。探针不能加到240条之上称为252条独立数据；本版没有独立测试集。详见`reports/data_audit.json`，该检查不等同完整语义去重。

字段包括id、root_case_id、来源与规则版本、context、model_messages和target。业务历史被序列化在user消息中；实际模型输入角色为system/user，训练时追加assistant目标。上下文中的工具返回均为模拟证据，不是真实查询。

Schema见raw/reception_decision_schema.json；业务规则写在当次model_messages中。保留原始来源哈希字段，它们指向历史契约，不意味着运行时依赖其他项目。当前实际Schema哈希及文件哈希见reports/source_manifest.json。

未解决事项：交接规则“可”与标签必选性有歧义；标签全量人工复核尚未完成。该版本保持原数据以复现已有实验，未经说明不得改标签后沿用旧指标。
