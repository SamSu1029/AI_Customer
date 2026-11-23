import json
from pathlib import Path


def read_jsonl(file_path):
    """
    读取 JSONL 文件，返回样例列表。

    file_path：样例文件的路径。
    返回值：列表，其中每个字典对应一条完整样例。

    此处只负责读取，不修改样例，也不把待审核数据转为训练集。
    """
    samples = []

    with open(file_path, "r", encoding="utf-8") as file:
        for line in file:
            # 跳过空行，避免把空字符串当成 JSON 解析。
            if line.strip():
                samples.append(json.loads(line))

    return samples


def to_messages(sample, include_answer=False):
    # 复制输入消息，避免追加答案时修改原始样例。
    messages = [dict(message) for message in sample["model_messages"]]

    if include_answer:
        messages.append({
            "role": "assistant",
            "content": json.dumps(
                sample["target"],
                ensure_ascii=False,
                sort_keys=True,
            ),
        })

    return {"messages": messages}

def load_training_datasets(data_dir):
    from datasets import load_dataset

    # 读取训练集和验证集。
    dataset_dict = load_dataset(
        "json",
        data_files={
            "train": str(data_dir / "train.jsonl"),
            "validation": str(data_dir / "validation.jsonl"),
        },
    )

    # 转换成训练框架需要的消息格式。
    return dataset_dict.map(
        to_messages,
        fn_kwargs={"include_answer": True},
        remove_columns=dataset_dict["train"].column_names,
    )

def to_prompt_completion(sample):
    messages = sample["messages"]

    if len(messages) != 3 or [
        message["role"] for message in messages
    ] != ["system", "user", "assistant"]:
        raise ValueError("训练样例必须包含 system、user、assistant 三条消息")

    return {
        "prompt": messages[:2],
        "completion": messages[2:],
    }
