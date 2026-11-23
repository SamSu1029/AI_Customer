"""Download official Qwen3-14B files and verify the frozen file identity; no model loading."""
import argparse,json,os,shutil,time
from pathlib import Path
from verify_model_files import ROOT,verify

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--destination',required=True)
    a=p.parse_args()
    dest=Path(a.destination).resolve()
    if dest.name != 'Qwen3-14B':
        raise ValueError('Destination must end in Qwen3-14B to avoid mixing model versions')
    manifest=json.loads((ROOT/'configs/model_file_identity.json').read_text(encoding='utf-8'))
    total=sum(f['size'] for f in manifest['files'].values())
    dest.mkdir(parents=True,exist_ok=True)
    completed=sum(f['size'] for name,f in manifest['files'].items() if (dest/name).is_file() and (dest/name).stat().st_size==f['size'])
    free=shutil.disk_usage(dest).free
    needed=total-completed+6*1024**3
    if free < needed:
        raise RuntimeError(f'Insufficient free disk: {free/1024**3:.2f} GiB; require {needed/1024**3:.2f} GiB including reserve. Do not delete old results automatically.')
    os.environ['MODELSCOPE_CACHE']=str(dest.parent/'.modelscope_cache_qwen14')
    from modelscope.hub.snapshot_download import snapshot_download
    print('Model:',manifest['model_id'],flush=True)
    print('Frozen HF revision:',manifest['hf_revision'],flush=True)
    print('Destination:',dest,flush=True)
    print(f'Required files: {len(manifest["files"])}; total {total/10**9:.2f} GB / {total/1024**3:.2f} GiB',flush=True)
    print('SDK selects master; downloaded contents must match the frozen file hashes.',flush=True)
    started=time.monotonic()
    snapshot_download(manifest['model_id'],revision='master',local_dir=str(dest),allow_patterns=list(manifest['files']),max_workers=3)
    print('Download complete; hashing all required files...',flush=True)
    report=verify(dest,manifest)
    report.update(source='ModelScope',sdk_revision_selection='master',elapsed_seconds=time.monotonic()-started)
    result=dest.parent/'Qwen3-14B_download_verified.json'
    result.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('QWEN14_ALL_MODEL_FILES_VERIFIED:',result,flush=True)
    print(f'Remaining free disk: {shutil.disk_usage(dest).free/1024**3:.2f} GiB',flush=True)

if __name__=='__main__':
    main()
