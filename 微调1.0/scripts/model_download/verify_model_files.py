"""校验离线模型文件与固定HF版本的实际内容；下载来源可以是魔搭，不靠同名判断一致。"""
import argparse
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parent


def verify(folder,manifest):
    """逐文件核对大小、SHA256或Git blob SHA1；只有完整一致才允许离线加载。"""
    folder=Path(folder).resolve(); verified={}
    for name,expected in manifest['files'].items():
        path=(folder/name).resolve()
        if not path.is_relative_to(folder) or not path.is_file(): raise ValueError('Missing/outside model file: '+name)
        if path.stat().st_size!=expected['size']: raise ValueError('Incomplete model file: '+name)
        sha256=hashlib.sha256(); git=hashlib.sha1()
        git.update(('blob '+str(expected['size'])+'\0').encode())
        with path.open('rb') as file:
            for block in iter(lambda:file.read(8*1024*1024),b''):
                sha256.update(block); git.update(block)
        actual=sha256.hexdigest() if expected['algorithm']=='sha256' else git.hexdigest()
        if actual!=expected['hash'] or sha256.hexdigest()!=expected['modelscope_sha256']:
            raise ValueError('Model content differs from pinned version: '+name)
        verified[name]={'size':expected['size'],'sha256':sha256.hexdigest()}
        print('Verified: '+name,flush=True)
    return {'model_id':manifest['model_id'],'hf_revision':manifest['hf_revision'],
            'model_dir':str(folder),'files':verified,'all_required_files_verified':True}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model-dir',required=True); p.add_argument('--output')
    args=p.parse_args()
    manifest=json.loads((ROOT/'configs/model_file_identity.json').read_text(encoding='utf-8'))
    report=verify(args.model_dir,manifest)
    if args.output:
        out=Path(args.output); out.parent.mkdir(parents=True,exist_ok=True)
        out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('ALL_MODEL_FILES_VERIFIED',flush=True)
