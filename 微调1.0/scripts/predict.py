"""Run one reception decision with the Qwen3-14B adapter; no business actions."""
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-path',type=Path,required=True)
    parser.add_argument('--adapter-path',type=Path,required=True)
    parser.add_argument('--data-path',type=Path,default=ROOT/'data/raw/development_probe.jsonl')
    parser.add_argument('--sample-id',required=True)
    args=parser.parse_args()
    from trading_support_ft.data import read_jsonl,to_messages
    from trading_support_ft.evaluate import load_evaluation_model
    rows=[r for r in read_jsonl(args.data_path) if r['id']==args.sample_id]
    if len(rows)!=1:raise ValueError('Sample ID must match exactly one row')
    messages=to_messages(rows[0],include_answer=False)['messages']
    import torch
    from transformers import AutoTokenizer
    tokenizer=AutoTokenizer.from_pretrained(args.model_path,local_files_only=True)
    prompt=tokenizer.apply_chat_template(messages,tokenize=False,add_generation_prompt=True,enable_thinking=False)
    if len(tokenizer(prompt,add_special_tokens=False)['input_ids'])+768>6144:
        raise ValueError('Input exceeds context budget; no silent truncation')
    model,tokenizer=load_evaluation_model(args.model_path,args.adapter_path)
    inputs=tokenizer(prompt,add_special_tokens=False,return_tensors='pt').to(model.device)
    with torch.inference_mode():
        outputs=model.generate(**inputs,max_new_tokens=768,do_sample=False,pad_token_id=tokenizer.eos_token_id)
    print(tokenizer.decode(outputs[0,inputs['input_ids'].shape[1]:],skip_special_tokens=True))

if __name__=='__main__':main()
