"""Qwen3-14B non-thinking QLoRA pilot: frozen 200 train / 40 validation, two epochs."""
import argparse
import gc
import hashlib
import json
import math
import shutil
import subprocess
import sys
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-path', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / 'src'))
    from trading_support_ft.data import load_training_datasets, to_prompt_completion
    from trading_support_ft.train import check_training_environment
    model_path, data_dir, out = check_training_environment(args.model_path, root/'data/raw', args.output_dir)
    out.mkdir(parents=True, exist_ok=False)
    if shutil.disk_usage(out).free < 3 * 1024**3:
        raise RuntimeError('Less than 3 GiB free disk; inspect storage before training')
    import torch
    from transformers import AutoTokenizer, AutoModelForCausalLM, BitsAndBytesConfig, TrainerCallback, set_seed
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training, PeftModel, get_peft_model_state_dict
    from trl import SFTConfig, SFTTrainer

    def save(name, value):
        (out/name).write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')

    verification = model_path.parent/'Qwen3-14B_download_verified.json'
    if verification.is_file():
        save('model_verification.json', json.loads(verification.read_text(encoding='utf-8')))

    (out/'environment.txt').write_text(subprocess.check_output([sys.executable,'-m','pip','freeze'], text=True), encoding='utf-8')
    save('input_hashes.json', {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in [Path(__file__),root/'src/trading_support_ft/train.py',data_dir/'train.jsonl',data_dir/'validation.jsonl']})
    expected_data_hashes = {
        'train.jsonl':'a2f96c736f36707a80f6d5c9d8d4eb150aca456993ee3494541630adaf0e8523',
        'validation.jsonl':'a3cd14cdbb269cbaa4238a3c006483f0b9c7d80b498fb2bf288bb12edf7bcab4',
    }
    for name, expected_hash in expected_data_hashes.items():
        if hashlib.sha256((data_dir/name).read_bytes()).hexdigest() != expected_hash:
            raise RuntimeError(f'Frozen dataset changed: {name}; review before rerunning')
    set_seed(20261121)
    tokenizer = AutoTokenizer.from_pretrained(model_path, local_files_only=True)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = 'right'
    if json.loads((model_path/'config.json').read_text(encoding='utf-8')).get('num_hidden_layers') != 40:
        raise RuntimeError('Expected the selected Qwen3-14B model with 40 layers')
    data = load_training_datasets(data_dir).map(to_prompt_completion, remove_columns=['messages'])
    # Render once with the same non-thinking prefix used by the 14B baseline.
    # SFTTrainer handles tokenization, completion masking and the training loop.
    def render_sample(sample):
        prompt = tokenizer.apply_chat_template(sample['prompt'], tokenize=False,
            add_generation_prompt=True, enable_thinking=False)
        full = tokenizer.apply_chat_template(sample['prompt']+sample['completion'],
            tokenize=False, add_generation_prompt=False, enable_thinking=False)
        if not prompt.rstrip().endswith('<think>\n\n</think>') or not full.startswith(prompt):
            raise RuntimeError('Training/inference non-thinking prefix mismatch')
        completion = full[len(prompt):]
        answer = sample['completion'][0]['content']
        if completion != answer + tokenizer.eos_token + '\n':
            raise RuntimeError('Unexpected answer or end-of-turn layout')
        # TRL 0.23.1 appends EOS when completion does not end with eos_token.
        # Remove only the template newline AFTER EOS, preserving the JSON body.
        completion = completion.removesuffix('\n')
        if completion != answer + tokenizer.eos_token:
            raise RuntimeError('Completion must end in exactly the expected EOS')
        return {'prompt':prompt, 'completion':completion}

    data = data.map(render_sample, load_from_cache_file=False)
    selection = {}
    for split, count in [('train',200),('validation',40)]:
        lengths = [len(tokenizer(s['prompt']+s['completion'], add_special_tokens=False)['input_ids']) for s in data[split]]
        if not lengths or max(lengths)>6144:
            raise RuntimeError(f'{split}: empty data or sequence exceeds 6144; no silent truncation')
        print(f'{split} longest: {max(lengths)} tokens', flush=True)
        if len(lengths) != count:
            raise RuntimeError(f'Expected {count} {split} samples, got {len(lengths)}')
        indices = list(range(len(lengths)))
        selection[split] = [{'row_index':i,'tokens':lengths[i]} for i in indices]
        data[split] = data[split].select(indices)
    save('sample_selection.json', selection)
    save('template_config.json', {'model':'Qwen/Qwen3-14B', 'enable_thinking':False,
        'chat_template_sha256':hashlib.sha256(tokenizer.chat_template.encode()).hexdigest(),
        'supervised':'JSON answer and turn end; system/user/assistant header/empty think prefix ignored',
        'rendered_example':data['validation'][0]})

    def load_base():
        return AutoModelForCausalLM.from_pretrained(model_path, local_files_only=True, device_map={'':0}, torch_dtype=torch.bfloat16,
            quantization_config=BitsAndBytesConfig(load_in_4bit=True,bnb_4bit_quant_type='nf4',bnb_4bit_use_double_quant=True,bnb_4bit_compute_dtype=torch.bfloat16))

    torch.cuda.reset_peak_memory_stats()
    model = prepare_model_for_kbit_training(load_base(), use_gradient_checkpointing=True, gradient_checkpointing_kwargs={'use_reentrant':False})
    model.config.use_cache = False
    model = get_peft_model(model, LoraConfig(task_type='CAUSAL_LM',r=16,lora_alpha=32,lora_dropout=0.05,target_modules=['q_proj','k_proj','v_proj','o_proj'],bias='none'))
    model.print_trainable_parameters()
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    print(f'T = {trainable:,} trainable LoRA parameters', flush=True)
    if any('lora_' not in n for n,p in model.named_parameters() if p.requires_grad):
        raise RuntimeError('Unexpected trainable base parameter')
    before = {n:p.detach().cpu().clone() for n,p in model.named_parameters() if p.requires_grad}
    gradient_records = []

    class GradientCheck(TrainerCallback):
        def on_pre_optimizer_step(self, args, state, control, model=None, **kwargs):
            gradients = [p.grad for p in model.parameters() if p.requires_grad and p.grad is not None]
            if not gradients or not all(bool(torch.isfinite(g).all()) for g in gradients):
                raise RuntimeError('Missing or nonfinite LoRA gradients')
            if not any(bool((g != 0).any()) for g in gradients):
                raise RuntimeError('All LoRA gradients are zero')
            gradient_records.append({'step':state.global_step+1,'finite_nonzero_gradients':True})

    config = SFTConfig(output_dir=str(out/'checkpoints'),logging_dir=str(out/'logs'),report_to='tensorboard',num_train_epochs=2,
        per_device_train_batch_size=1,per_device_eval_batch_size=1,gradient_accumulation_steps=8,
        learning_rate=1e-4,warmup_ratio=0.05,lr_scheduler_type='cosine',max_length=6144,
        completion_only_loss=True,assistant_only_loss=False,packing=False,bf16=True,
        gradient_checkpointing=True,gradient_checkpointing_kwargs={'use_reentrant':False},
        logging_steps=1,logging_nan_inf_filter=False,eval_strategy='epoch',
        save_strategy='epoch',save_total_limit=2,load_best_model_at_end=True,
        metric_for_best_model='eval_loss',greater_is_better=False,seed=20261121,data_seed=20261121)
    trainer = SFTTrainer(model=model,args=config,train_dataset=data['train'],eval_dataset=data['validation'],processing_class=tokenizer,callbacks=[GradientCheck()])
    mask_report=[]
    for split, processed in [('train',trainer.train_dataset),('validation',trainer.eval_dataset)]:
        for i, sample in enumerate(processed):
            prompt_ids=tokenizer(data[split][i]['prompt'],add_special_tokens=False)['input_ids']
            generation_ids=prompt_ids
            ids=sample['input_ids']
            expected_ids=tokenizer(data[split][i]['prompt']+data[split][i]['completion'],add_special_tokens=False)['input_ids']
            if ids != expected_ids:
                raise RuntimeError('Trainer changed or truncated rendered sequence')
            if ids[:len(prompt_ids)] != prompt_ids or ids[:len(generation_ids)] != generation_ids:
                raise RuntimeError('Prompt token prefix mismatch')
            batch=trainer.data_collator([sample])
            labels=batch['labels'][0]
            boundary=len(prompt_ids)
            if boundary >= len(ids) or not bool((labels[:boundary] == -100).all()):
                raise RuntimeError('Prompt is supervised or completion is empty')
            if len(generation_ids) >= len(ids):
                raise RuntimeError('Assistant answer body is empty')
            if not torch.equal(labels[boundary:len(ids)],batch['input_ids'][0,boundary:len(ids)]):
                raise RuntimeError('Completion labels do not match target tokens')
            if not bool((labels[len(ids):] == -100).all()):
                raise RuntimeError('Padding is supervised')
            mask_report.append({'split':split,'row':i,'prompt_tokens':boundary,
                'nonthinking_prefix_in_prompt':True,
                'supervised_answer_and_end_tokens':len(ids)-boundary})
    save('loss_mask_check.json',mask_report)
    print('LOSS_MASK_CHECK_PASSED: prompt ignored, completion supervised',flush=True)
    save('effective_training_args.json',config.to_dict())
    del batch, labels
    gc.collect(); torch.cuda.empty_cache()
    started=time.monotonic()
    result=trainer.train()
    elapsed=time.monotonic()-started
    if trainer.state.global_step != 50 or len(gradient_records) != 50:
        raise RuntimeError('Expected 50 optimizer steps for 200 rows x 2 epochs / accumulation 8')
    if not math.isfinite(result.training_loss) or any(not math.isfinite(float(row[key])) for row in trainer.state.log_history for key in ('loss','eval_loss','grad_norm') if key in row):
        raise RuntimeError('Nonfinite training metric')
    changed=sum(not torch.equal(before[n],p.detach().cpu()) for n,p in model.named_parameters() if p.requires_grad)
    if changed == 0:
        raise RuntimeError('LoRA parameters did not update')
    best=out/'best'
    trainer.save_model(str(best)); tokenizer.save_pretrained(best); trainer.save_state()
    expected={n:p.detach().cpu().clone() for n,p in get_peft_model_state_dict(model).items()}
    report={'scope':'200-sample QLoRA pilot; validation used for checkpoint selection, not independent quality evaluation',
        'model':'Qwen/Qwen3-14B','enable_thinking':False,'T':trainable,'optimizer_steps':trainer.state.global_step,'train_samples':200,'validation_samples':40,'epochs':2,'changed_parameter_tensors':changed,'gradient_checks':gradient_records,
        'train_runtime_seconds':elapsed,'training_loss':result.training_loss,'best_eval_loss':trainer.state.best_metric,
        'best_checkpoint':trainer.state.best_model_checkpoint,
        'training_peak_allocated_gib':torch.cuda.max_memory_allocated()/1024**3,
        'training_peak_reserved_gib':torch.cuda.max_memory_reserved()/1024**3,
        'experiment_notes':'Fresh base model, no smoke adapter loaded. Same frozen 200/40 dataset as 4B pilot; known handoff-policy label ambiguity retained and reported, not resolved by training. Non-thinking template and EOS normalization match passed 14B smoke. Supervision covers JSON and EOS only; 4B trainer also supervised the assistant header, so this is not a pure parameter-count comparison.'}
    save('training_checks.json',report)
    del trainer,model,before
    gc.collect();torch.cuda.empty_cache()
    reloaded=PeftModel.from_pretrained(load_base(),str(best),is_trainable=False,local_files_only=True)
    actual=get_peft_model_state_dict(reloaded)
    if set(actual)!=set(expected) or not all(torch.equal(actual[n].detach().cpu(),p) for n,p in expected.items()):
        raise RuntimeError('Reloaded adapter differs from saved tensors')
    reloaded.eval()
    inputs=tokenizer(data['validation'][0]['prompt'],add_special_tokens=False,return_tensors='pt')['input_ids'].to('cuda')
    with torch.inference_mode():
        logits=reloaded(input_ids=inputs[:,-16:]).logits
    if not bool(torch.isfinite(logits).all()):
        raise RuntimeError('Nonfinite logits after reload')
    report.update(reload_forward_scope='last 16 prompt tokens only; full length forward/backward checked during training',status='PASSED',adapter_reload_equal=True,reload_forward_finite=True,loss_mask_check=True)
    save('training_report.json',report)
    print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
    print('BEST_ADAPTER: '+str(best),flush=True)
    print('TRAINING_COMPLETE: '+str(out/'training_report.json'),flush=True)


if __name__=='__main__':
    main()
