"""Process configured FTP roots in order; file receipts provide durable resume."""
import argparse
import json
import os
from pathlib import Path
from ftp_cloud_batch import Remote,run,remote_path

def run_folders(config,remote,converter=None):
    folders=config.get('source_folders')
    if not isinstance(folders,list) or not folders:raise ValueError('source_folders must be a nonempty list')
    folders=list(dict.fromkeys(remote_path(p) for p in folders))
    if config.get('recursive',True):
        # A parent root already visits these exact paths. Do not schedule them twice.
        folders=[p for p in folders if not any(p.startswith(q.rstrip('/')+'/') for q in folders if q!=p)]
    results=[]
    for folder in folders:
        item={k:v for k,v in config.items() if k!='source_folders'}
        item.update(input_folder=folder,folder_wise=True,output_layout='beside-source')
        print('[ROOT START]',folder,flush=True)
        try:
            code=run(item,remote,**({'converter':converter} if converter else {}))
            results.append({'folder':folder,'exit_code':code})
        except Exception as exc:
            results.append({'folder':folder,'exit_code':2,'error':str(exc)})
        print('[ROOT FINISHED]',json.dumps(results[-1],ensure_ascii=False),flush=True)
    return results

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True)
    args=p.parse_args();cfg=json.loads(args.config.read_text(encoding='utf-8-sig'))
    from cloud_ftp_workspace import cloud_only,environment
    cloud_only();os.environ.update(environment())
    import torch
    if not torch.cuda.is_available():raise RuntimeError('CUDA required')
    os.environ['KARAOKE_DEVICE']='cuda'
    from model_queue import model_slot
    with model_slot(name='ftp-cloud-batch',timeout=0):results=run_folders(cfg,Remote(cfg))
    print('[FOLDER QUEUE FINISHED]',json.dumps(results,ensure_ascii=False),flush=True)
    return 2 if any(r['exit_code'] for r in results) else 0

if __name__=='__main__':raise SystemExit(main())
