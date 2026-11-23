"""Qwen3-14B non-thinking adapter evaluation; reuse the handwritten project's scorer."""
import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
REVISION = "40c069824f4251a91eefaf281ebe4c544efd3e18"


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description="Qwen3-14B non-thinking adapter evaluation (no training)")
    parser.add_argument("--model-path", type=Path, required=True)
    parser.add_argument("--data-path", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--adapter-path", type=Path, required=True)
    args = parser.parse_args()
    if not args.model_path.is_dir() or not args.data_path.is_file():
        parser.error("Model directory or evaluation file does not exist")
    if args.output_dir.exists():
        parser.error("Use a new output directory to preserve previous results")

    for name in ("adapter_config.json", "adapter_model.safetensors"):
        if not (args.adapter_path / name).is_file():
            parser.error(f"Missing adapter file: {args.adapter_path / name}")

    import torch
    from transformers import AutoTokenizer, set_seed
    from trading_support_ft.evaluate import (
        load_evaluation_dataset, load_evaluation_model, score_evaluation,
    )

    dataset = load_evaluation_dataset(args.data_path)
    ids = [row["id"] for row in dataset]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("Empty dataset or duplicate IDs")
    tokenizer = AutoTokenizer.from_pretrained(args.model_path, local_files_only=True)
    prompts = []
    lengths = []
    for row in dataset:
        if [m["role"] for m in row["messages"]] != ["system", "user"]:
            raise ValueError(f"Unexpected input roles: {row['id']}")
        # This flag is the difference from the 4B Instruct-2507 entry point.
        prompt = tokenizer.apply_chat_template(
            row["messages"], tokenize=False, add_generation_prompt=True,
            enable_thinking=False,
        )
        if not prompt.rstrip().endswith("<think>\n\n</think>"):
            raise ValueError("Non-thinking template suffix missing; check tokenizer version")
        length = len(tokenizer(prompt, add_special_tokens=False)["input_ids"])
        if length + 768 > 6144:
            raise ValueError(f"Context budget exceeded without truncation: {row['id']}")
        prompts.append(prompt)
        lengths.append(length)

    args.output_dir.mkdir(parents=True)
    manifest = {
        "status": "started", "scope": "development diagnostic, not independent test",
        "model": "Qwen/Qwen3-14B", "expected_revision": REVISION,
        "model_path": str(args.model_path), "data_path": str(args.data_path),
        "data_sha256": sha256(args.data_path), "entry_sha256": sha256(Path(__file__)),
        "scorer_sha256": sha256(ROOT / "src/trading_support_ft/evaluate.py"),
        "schema_sha256": sha256(ROOT / "data/raw/reception_decision_schema.json"),
        "enable_thinking": False, "adapter": str(args.adapter_path), "seed": 20261121,
        "quantization": "NF4 double quantization, BF16 compute",
        "do_sample": False, "max_new_tokens": 768, "input_tokens": lengths,
        "packages": {p: importlib.metadata.version(p) for p in
                     ["torch", "transformers", "peft", "bitsandbytes", "datasets"]},
    }
    manifest["adapter_sha256"] = {
        name: sha256(args.adapter_path / name)
        for name in ("adapter_config.json", "adapter_model.safetensors")
    }
    manifest["adapter_config"] = json.loads((args.adapter_path / "adapter_config.json").read_text(encoding="utf-8"))
    evidence = args.model_path.parent / "Qwen3-14B_download_verified.json"
    if evidence.is_file():
        manifest["download_verification"] = json.loads(evidence.read_text(encoding="utf-8"))
    save_json(args.output_dir / "run_config.json", manifest)
    print(f"Input check passed: {len(dataset)} samples, max {max(lengths)} tokens", flush=True)
    set_seed(20261121)
    started = perf_counter()
    model, tokenizer = load_evaluation_model(args.model_path, adapter_path=args.adapter_path)
    manifest["model_load_seconds"] = perf_counter() - started
    manifest["gpu"] = torch.cuda.get_device_name(0)
    torch.cuda.reset_peak_memory_stats()
    result_path = args.output_dir / "predictions.jsonl"
    with result_path.open("x", encoding="utf-8") as stream:
        for index, (row, prompt) in enumerate(zip(dataset, prompts)):
            torch.cuda.synchronize()
            started = perf_counter()
            inputs = tokenizer(prompt, add_special_tokens=False, return_tensors="pt").to(model.device)
            with torch.inference_mode():
                outputs = model.generate(**inputs, max_new_tokens=768, do_sample=False,
                                         pad_token_id=tokenizer.eos_token_id)
            generated = outputs[0, inputs["input_ids"].shape[1]:]
            reply = tokenizer.decode(generated, skip_special_tokens=True)
            torch.cuda.synchronize()
            record = {
                "id": row["id"], "messages": row["messages"], "target": row["target"],
                "raw_reply": reply, "elapsed_seconds": perf_counter() - started,
                "input_tokens": lengths[index], "generated_tokens": len(generated),
                "reached_token_limit": len(generated) >= 768,
            }
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            stream.flush()
            print(f"Completed {index + 1}/{len(dataset)}: {row['id']} ({record['elapsed_seconds']:.1f}s)", flush=True)
            del inputs, outputs, generated
    metrics = score_evaluation(result_path, dataset)
    save_json(args.output_dir / "metrics.json", metrics)
    manifest.update(status="completed",
                    peak_allocated_gib=torch.cuda.max_memory_allocated() / 1024**3,
                    peak_reserved_gib=torch.cuda.max_memory_reserved() / 1024**3)
    save_json(args.output_dir / "run_config.json", manifest)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    print(f"ADAPTER_EVALUATION_COMPLETE: {args.output_dir}")


if __name__ == "__main__":
    main()
