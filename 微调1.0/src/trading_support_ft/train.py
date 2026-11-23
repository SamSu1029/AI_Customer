from pathlib import Path
import argparse

def check_training_environment(model_path, data_dir, output_dir):
    """检查路径、输出目录与 CUDA/BF16，返回统一后的 Path 对象。"""

    # 将传入的目录统一转换成 Path 对象。
    model_path = Path(model_path)
    data_dir = Path(data_dir)
    output_dir = Path(output_dir)

    # 在加载大模型之前检查文件路径。
    if not model_path.is_dir():
        raise FileNotFoundError(f"模型目录不存在：{model_path}")

    for filename in ("train.jsonl", "validation.jsonl"):
        file_path = data_dir / filename
        if not file_path.is_file():
            raise FileNotFoundError(f"数据文件不存在：{file_path}")

    # 每次实验使用新目录，保留之前的结果。
    if output_dir.exists():
        raise FileExistsError(f"输出目录已存在，请换一个：{output_dir}")

    import torch

    # 当前训练代码按 CUDA + BF16 配置。
    if not torch.cuda.is_available():
        raise RuntimeError("当前 PyTorch 无法使用 CUDA")

    if not torch.cuda.is_bf16_supported():
        raise RuntimeError("当前设备环境不支持本配置需要的 BF16")

    return model_path, data_dir, output_dir


def check_dataset_lengths(datasets, tokenizer, max_length):
    """检查输入和目标回答的完整 token 长度，避免训练时静默截断。"""
    for split in ("train", "validation"):
        dataset = datasets[split]

        if len(dataset) == 0:
            raise ValueError(f"{split} 数据集为空")

        longest = 0

        for index, sample in enumerate(dataset):
            messages = sample["prompt"] + sample["completion"]
            token_ids = tokenizer.apply_chat_template(
                messages,
                tokenize=True,
                add_generation_prompt=False,
            )

            token_count = len(token_ids)
            longest = max(longest, token_count)

            if token_count > max_length:
                raise ValueError(
                    f"{split} 第 {index + 1} 条样例有 "
                    f"{token_count} tokens，超过上限 {max_length}"
                )

        print(f"{split} 最长样例：{longest} tokens")


def train(model_path, data_dir, output_dir):
    model_path, data_dir, output_dir = check_training_environment(
        model_path, data_dir, output_dir,
    )
    # 仅实际训练时导入依赖，查看 --help 不需要训练环境。
    import torch
    from trl import SFTConfig, SFTTrainer
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
        set_seed
    )
    from peft import (
        LoraConfig,
        TaskType,
        get_peft_model,
        prepare_model_for_kbit_training,
    )
    from .data import load_training_datasets, to_prompt_completion

    max_length = 6144

    # 在创建 LoRA 参数之前固定随机种子。
    set_seed(20261121)

    # 读取此前整理好的训练集和验证集。
    datasets = load_training_datasets(data_dir)

    # 使用框架支持的“输入 + 回答”格式。
    datasets = datasets.map(
        to_prompt_completion,
        remove_columns=["messages"],
    )
    # 基座模型使用四位量化加载。
    quantization_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=torch.bfloat16,
    )

    # 定义需要训练的 LoRA 参数。
    lora_config = LoraConfig(
        task_type=TaskType.CAUSAL_LM,
        r=16,
        lora_alpha=32,
        lora_dropout=0.05,
        target_modules=[
            "q_proj",
            "k_proj",
            "v_proj",
            "o_proj",
        ],
        bias="none",
    )

    # 加载分词器和四位量化基座。
    tokenizer = AutoTokenizer.from_pretrained(
        model_path,
        local_files_only=True,
    )

    check_dataset_lengths(datasets, tokenizer, max_length)

    model = AutoModelForCausalLM.from_pretrained(
        model_path,
        quantization_config=quantization_config,
        torch_dtype=torch.bfloat16,
        device_map={"": 0},
        local_files_only=True,
    )

    # 准备量化模型，使其适合进行参数高效训练。
    model = prepare_model_for_kbit_training(
        model,
        use_gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
    )

    model.config.use_cache = False

    # 注入 LoRA，形成实际用于训练的模型。
    peft_model = get_peft_model(model, lora_config)

    print("是否四位加载：", model.is_loaded_in_4bit)
    peft_model.print_trainable_parameters()


    training_args = SFTConfig(
        # 模型、日志的保存位置。
        output_dir=str(output_dir),
        logging_dir=str(output_dir / "logs"),
        report_to="tensorboard",

        # 训练规模。
        num_train_epochs=2,
        per_device_train_batch_size=1,
        per_device_eval_batch_size=1,
        gradient_accumulation_steps=8,

        # 参数更新。
        learning_rate=1e-4,
        warmup_ratio=0.05,
        lr_scheduler_type="cosine",

        # 数据与损失范围。
        max_length=max_length,
        completion_only_loss=True,
        assistant_only_loss=False,
        packing=False,

        # 显存与计算。
        bf16=True,
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},

        # 日志、验证和保存。
        logging_strategy="steps",
        logging_steps=1,
        eval_strategy="epoch",
        save_strategy="epoch",
        save_total_limit=2,

        # 按验证损失选择最佳 checkpoint。
        load_best_model_at_end=True,
        metric_for_best_model="eval_loss",
        greater_is_better=False,

        seed=20261121,
        data_seed=20261121,
    )



    # 批量处理时需要填充标记。
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    tokenizer.padding_side = "right"

    # 将模型、配置和数据交给训练框架。
    trainer = SFTTrainer(
        model=peft_model,
        args=training_args,
        train_dataset=datasets["train"],
        eval_dataset=datasets["validation"],
        processing_class=tokenizer,
    )

    # 正式执行训练。
    trainer.train()

    # 此时已按配置回载验证 loss 最低的 checkpoint。
    best_dir = output_dir / "best"

    trainer.save_model(str(best_dir))
    tokenizer.save_pretrained(str(best_dir))
    trainer.save_state()

    print("最佳 checkpoint：", trainer.state.best_model_checkpoint)
    print("最佳验证 loss：", trainer.state.best_metric)
    print("最终保存目录：", best_dir)



def main():
    parser = argparse.ArgumentParser(
        description="交易客服 QLoRA 训练"
    )

    parser.add_argument(
        "--model-path",
        type=Path,
        required=True,
        help="本地基础模型目录",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        required=True,
        help="包含 train.jsonl 和 validation.jsonl 的目录",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="本次实验的新输出目录",
    )

    args = parser.parse_args()

    train(
        model_path=args.model_path,
        data_dir=args.data_dir,
        output_dir=args.output_dir,
    )


if __name__ == "__main__":
    main()
