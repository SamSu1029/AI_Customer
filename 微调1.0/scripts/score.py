"""Recompute archived metrics without loading a model or using a GPU."""
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--predictions',type=Path,required=True)
    parser.add_argument('--data-path',type=Path,default=ROOT/'data/raw/development_probe.jsonl')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    from trading_support_ft.data import read_jsonl
    from trading_support_ft.evaluate import score_evaluation
    result=score_evaluation(args.predictions,read_jsonl(args.data_path))
    text=json.dumps(result,ensure_ascii=False,indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        with args.output.open('x',encoding='utf-8') as stream:stream.write(text+'\n')
    print(text)

if __name__=='__main__':main()
