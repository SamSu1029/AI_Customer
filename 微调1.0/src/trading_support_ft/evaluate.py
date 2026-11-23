from pathlib import Path
import json
import argparse
from time import perf_counter


from .data import read_jsonl, to_messages
from .validation import load_validator, parse_json_reply, validate_structure


def load_evaluation_dataset(file_path):
    from datasets import load_dataset

    dataset = load_dataset(
        "json",
        data_files=str(file_path),
    )["train"]

    # 保留编号和标准答案，供程序记录与评分。
    columns_to_remove = [
        name
        for name in dataset.column_names
        if name not in ("id", "target")
    ]

    return dataset.map(
        to_messages,
        fn_kwargs={"include_answer": False},
        remove_columns=columns_to_remove,
    )

def generate_reply(model, tokenizer, messages):
    import torch

    # 把消息转换为模型使用的对话格式。
    prompt_text = tokenizer.apply_chat_template(
        messages,
        tokenize=False,
        add_generation_prompt=True,
    )

    # 转成张量，并放到模型所在设备。
    inputs = tokenizer(
        prompt_text,
        add_special_tokens=False,
        return_tensors="pt",
    ).to(model.device)

    # 推理阶段不计算梯度。
    with torch.inference_mode():
        outputs = model.generate(
            **inputs,
            max_new_tokens=768,
            do_sample=False,
            pad_token_id=tokenizer.eos_token_id,
        )

    # 只取新生成的部分，去掉前面的输入。
    input_length = inputs["input_ids"].shape[1]
    generated_ids = outputs[0, input_length:]

    return tokenizer.decode(
        generated_ids,
        skip_special_tokens=True,
    )


def run_evaluation(model, tokenizer, dataset, output_path):
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # 切换到评估模式。
    model.eval()

    # 使用 x 模式，避免覆盖已有评测结果。
    with output_path.open("x", encoding="utf-8") as file:
        for index, sample in enumerate(dataset):
            started_at = perf_counter()

            # 只把输入消息交给模型，不传 target。
            raw_reply = generate_reply(
                model,
                tokenizer,
                sample["messages"],
            )

            elapsed_seconds = perf_counter() - started_at

            record = {
                "id": sample["id"],
                "messages": sample["messages"],
                "target": sample["target"],
                "raw_reply": raw_reply,
                "elapsed_seconds": elapsed_seconds,
            }

            file.write(json.dumps(record, ensure_ascii=False) + "\n")
            file.flush()

            print(f"已完成 {index + 1}/{len(dataset)}：{sample['id']}")

    print("评测生成完成，结果保存到：", output_path)

def score_reply(raw_reply, target, validator=None):
    try:
        prediction = parse_json_reply(raw_reply)
    except (ValueError, TypeError) as error:
        return {
            "json_parse_success": False,
            "schema_valid": False,
            "exact_match": False,
            "validation_errors": [{"path": "$", "message": str(error)}],
        }

    if validator is None:
        validator = load_validator()

    errors = validate_structure(prediction, validator)
    schema_valid = not errors

    return {
        "json_parse_success": True,
        "schema_valid": schema_valid,
        "exact_match": schema_valid and prediction == target,
        "validation_errors": errors,
    }


def score_evaluation(result_path, dataset):
    records = read_jsonl(result_path)

    # 使用原始评测集中的标准答案。
    targets = {
        sample["id"]: sample["target"]
        for sample in dataset
    }

    if not targets or len(targets) != len(dataset):
        raise ValueError("评测集为空或存在重复编号")

    result_ids = [record["id"] for record in records]

    # 不能漏样例、重复样例，或者混入其他样例。
    if (
        len(result_ids) != len(set(result_ids))
        or set(result_ids) != set(targets)
    ):
        raise ValueError("结果文件的样例编号与评测集不一致")

    validator = load_validator()
    json_success_count = 0
    schema_valid_count = 0
    exact_match_count = 0
    results = []

    for record in records:
        scores = score_reply(
            record["raw_reply"],
            targets[record["id"]],
            validator=validator,
        )

        results.append({"id": record["id"], **scores})
        json_success_count += int(scores["json_parse_success"])
        schema_valid_count += int(scores["schema_valid"])
        exact_match_count += int(scores["exact_match"])

    total = len(records)

    return {
        "total": total,
        "json_parse_success_count": json_success_count,
        "schema_valid_count": schema_valid_count,
        "exact_match_count": exact_match_count,
        "json_parse_success_rate": json_success_count / total,
        "schema_valid_rate": schema_valid_count / total,
        "exact_match_rate": exact_match_count / total,
        "results": results,
    }


def load_evaluation_model(model_path, adapter_path=None):
    import torch
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
    )

    if not torch.cuda.is_available():
        raise RuntimeError("当前 PyTorch 无法使用 CUDA")

    if not torch.cuda.is_bf16_supported():
        raise RuntimeError("当前环境不支持本配置需要的 BF16")

    quantization_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=torch.bfloat16,
    )

    tokenizer = AutoTokenizer.from_pretrained(
        model_path,
        local_files_only=True,
    )

    model = AutoModelForCausalLM.from_pretrained(
        model_path,
        quantization_config=quantization_config,
        torch_dtype=torch.bfloat16,
        device_map={"": 0},
        local_files_only=True,
    )

    # 提供 adapter 路径时，加载微调后的参数。
    if adapter_path is not None:
        from peft import PeftModel

        model = PeftModel.from_pretrained(
            model,
            str(adapter_path),
            is_trainable=False,
            local_files_only=True,
        )

    model.eval()

    return model, tokenizer



def main():
    parser = argparse.ArgumentParser(
        description="交易客服模型评测"
    )

    parser.add_argument(
        "--model-path",
        type=Path,
        required=True,
        help="本地基础模型目录",
    )
    parser.add_argument(
        "--data-path",
        type=Path,
        required=True,
        help="评测 JSONL 文件",
    )
    parser.add_argument(
        "--output-path",
        type=Path,
        required=True,
        help="保存原始回答的新 JSONL 文件",
    )
    parser.add_argument(
        "--adapter-path",
        type=Path,
        default=None,
        help="可选；提供时评测微调模型，否则评测基础模型",
    )

    args = parser.parse_args()

    # 提前检查，避免加载模型后才发现结果文件已经存在。
    if args.output_path.exists():
        raise FileExistsError(
            f"结果文件已存在，请换一个：{args.output_path}"
        )

    dataset = load_evaluation_dataset(args.data_path)

    model, tokenizer = load_evaluation_model(
        args.model_path,
        adapter_path=args.adapter_path,
    )

    run_evaluation(
        model,
        tokenizer,
        dataset,
        args.output_path,
    )

    metrics = score_evaluation(args.output_path, dataset)

    print("\n评测指标：")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
