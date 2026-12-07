"""Administrative tools; endpoint secrets are read from environment, never CLI arguments."""
import argparse
import datetime as dt
import json
import os
import re
import secrets
from sqlalchemy import select
from cloud.database import Base, connect, Endpoint, Job
from cloud.settings import Settings
from cloud.security import hash_secret


def main():
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['init-db','endpoint','revoke','retry','benchmark','preflight','usage'])
    p.add_argument('--tenant'); p.add_argument('--endpoint'); p.add_argument('--job')
    p.add_argument('--license-days',type=int,default=30)
    p.add_argument('--month',help='Usage report month YYYY-MM (UTC)')
    args = p.parse_args()
    settings = Settings.load()
    engine, Session = connect(settings.database)
    if args.action == 'init-db':
        Base.metadata.create_all(engine); print('Schema version 1 ready'); return
    if args.action == 'preflight':
        import subprocess
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError('No CUDA device in inference environment')
        subprocess.run(['nvidia-smi'],check=True)
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        subprocess.run([str(root/'.venv-demucs/bin/python'),'-c',
                        'import torch,demucs; assert torch.cuda.is_available(); print(torch.cuda.get_device_name(0))'],check=True)
        subprocess.run([os.environ.get('CONTENT_CHECKER_PYTHON', str(root/'.venv-screen/bin/python')), '-c',
                        'import torch,onnxruntime as o; assert torch.cuda.is_available(); assert torch.cuda.is_bf16_supported(), "Content checker requires BF16-capable GPU"; assert "CUDAExecutionProvider" in o.get_available_providers(); print("Content checker CUDA/BF16 environment OK")'], check=True)
        from faster_whisper import WhisperModel
        import ctranslate2
        if ctranslate2.get_cuda_device_count()<1:
            raise RuntimeError('CTranslate2 cannot access a CUDA device')
        print(json.dumps({'torch':torch.__version__,'gpu':torch.cuda.get_device_name(0),
                          'vram_bytes':torch.cuda.get_device_properties(0).total_memory,
                          'ffmpeg_gpu_encoding':'not measured; run one full pilot before scaling'}))
        return
    with Session.begin() as session:
        if args.action in ('endpoint','revoke'):
            if not all(v and re.fullmatch(r'[A-Za-z0-9_-]{1,100}',v) for v in (args.tenant,args.endpoint)):
                p.error('Provide safe --tenant and --endpoint IDs')
            row = session.get(Endpoint,(args.tenant,args.endpoint))
            if args.action == 'revoke':
                if not row: p.error('Endpoint does not exist')
                row.enabled=False
            else:
                secret=os.environ.get('CLOUD_ENDPOINT_SECRET','')
                if len(secret)<32:p.error('Set CLOUD_ENDPOINT_SECRET to a random 32+ character value')
                if args.license_days<=0:p.error('License days must be positive')
                session.merge(Endpoint(tenant=args.tenant,endpoint=args.endpoint,secret_hash=hash_secret(secret),
                    enabled=True,expires_at=dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=args.license_days)))
            print('Endpoint license updated')
        elif args.action=='retry':
            row=session.get(Job,args.job)
            if not row or row.status!='failed':p.error('Only failed jobs can be explicitly retried')
            row.status='queued';row.attempts=0;row.lease_until=None;row.lease_token=None
            print('Queued for dispatcher')
        elif args.action=='usage':
            from cloud.database import Event
            try:
                start=dt.datetime.strptime(args.month or '', '%Y-%m').replace(tzinfo=dt.timezone.utc)
            except ValueError:p.error('Provide --month YYYY-MM')
            end=(start.replace(day=28)+dt.timedelta(days=4)).replace(day=1)
            events=session.scalars(select(Event).where(Event.timestamp>=start,Event.timestamp<end))
            counts={}
            for event in events:
                k=(event.tenant,event.endpoint)
                record=counts.setdefault(k,{'tenant_id':event.tenant,'endpoint_id':event.endpoint,
                                           'heartbeat':0,'track_start':0,'track_complete':0})
                record[event.kind]+=1
            print(json.dumps({'month':args.month,'active_endpoints':len(counts),'endpoints':list(counts.values()),
                              'note':'Usage evidence for seat billing/royalty reporting; no payment is charged'},indent=2))
        else:
            rows=list(session.scalars(select(Job).where(Job.status=='completed')))
            from cloud.benchmark import timing_summary
            report=timing_summary([r.result for r in rows])
            if rows:
                from cloud.api import aware
                window=(max(aware(r.updated) for r in rows)-min(aware(r.created) for r in rows)).total_seconds()
                report['batch_wall_seconds']=window
                report['songs_per_hour']=len(rows)*3600/window if window>0 else None
                report['measurement_scope']='job_latency_seconds covers submission to cloud publication; legacy elapsed_seconds may cover processing only. FTP transfer is separate.'
            print(json.dumps(report,indent=2))


if __name__=='__main__':main()
