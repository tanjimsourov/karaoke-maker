"""Authenticated, upload-only REST service with a durable, GPU-affined job queue."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

try:
    from .pipeline import NeedsReview, convert, evidence, sha256, validate_mp4
except ImportError:
    from batch_api.pipeline import NeedsReview, convert, evidence, sha256, validate_mp4

ROOT = Path(os.environ.get('BATCH_API_DATA', '/app/batch-data')).resolve()
DB = ROOT/'jobs.sqlite3'
TOKEN = os.environ.get('BATCH_API_TOKEN', '')
MAX_UPLOAD = int(os.environ.get('BATCH_MAX_UPLOAD_BYTES', str(4*1024**3)))
MAX_FILES = int(os.environ.get('BATCH_MAX_FILES', '20'))
RETENTION = int(os.environ.get('BATCH_RETENTION_SECONDS', str(7*86400)))
MIN_FREE = int(os.environ.get('BATCH_MIN_FREE_BYTES', str(20*1024**3)))
GPU_DEVICES = [part.strip() for part in os.environ.get('BATCH_GPU_DEVICES', '0,1').split(',') if part.strip()]
WORKERS_PER_GPU = int(os.environ.get('BATCH_WORKERS_PER_GPU', '10'))
THREADS = int(os.environ.get('KARAOKE_SERVER_THREADS', '1'))
ACTIVE = ('uploading', 'queued', 'processing')
TERMINAL = ('completed', 'failed', 'needs_review', 'cleanup_pending', 'delivered')
DELIVERY_LOCK = threading.RLock()
STOP = threading.Event()


@contextmanager
def db():
    ROOT.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB, timeout=30)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def init_db():
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('''CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,status TEXT NOT NULL,filename TEXT NOT NULL,size INTEGER NOT NULL,
            created REAL NOT NULL,updated REAL NOT NULL,error TEXT,output TEXT,
            input_sha256 TEXT,output_sha256 TEXT,output_size INTEGER,request_key TEXT,gpu TEXT,
            source_type TEXT NOT NULL DEFAULT 'mp4',language TEXT NOT NULL DEFAULT 'auto')''')
        columns = {r[1] for r in c.execute('PRAGMA table_info(jobs)')}
        for name, declaration in {'input_sha256':'TEXT','output_sha256':'TEXT','output_size':'INTEGER',
                                  'request_key':'TEXT','gpu':'TEXT',
                                  'source_type':"TEXT NOT NULL DEFAULT 'mp4'",
                                  'language':"TEXT NOT NULL DEFAULT 'auto'",'retry_count':'INTEGER NOT NULL DEFAULT 0',
                                  'preferred_gpu':'TEXT'}.items():
            if name not in columns:
                c.execute(f'ALTER TABLE jobs ADD COLUMN {name} {declaration}')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS jobs_request_key ON jobs(request_key)')
        c.execute('CREATE INDEX IF NOT EXISTS jobs_status_created ON jobs(status,created)')


def clean_old():
    """Called only on exclusive server startup, before accepting requests."""
    with db() as c:
        for row in c.execute("SELECT * FROM jobs WHERE status IN ('uploading','processing','queued')").fetchall():
            workspace = ROOT/row['id']
            if row['status'] == 'uploading':
                shutil.rmtree(workspace, ignore_errors=True)
                c.execute('DELETE FROM jobs WHERE id=?', (row['id'],))
                continue
            source = workspace/'input'/row['filename']
            digest = sha256(source) if source.is_file() and source.stat().st_size == row['size'] else None
            valid = bool(digest and (not row['input_sha256'] or digest == row['input_sha256']))
            c.execute('UPDATE jobs SET status=?,gpu=NULL,error=?,updated=?,input_sha256=? WHERE id=?',
                      ('queued' if valid else 'failed', None if valid else 'Input missing or corrupt during recovery',
                       time.time(), digest if valid else row['input_sha256'], row['id']))
        for row in c.execute("SELECT * FROM jobs WHERE status='completed' AND output_sha256 IS NULL").fetchall():
            path = ROOT/row['id']/'output'/str(row['output'])
            if path.is_file():
                c.execute('UPDATE jobs SET output_sha256=?,output_size=? WHERE id=?',
                          (sha256(path), path.stat().st_size, row['id']))
            else:
                c.execute("UPDATE jobs SET status='failed',error='Output missing during recovery' WHERE id=?", (row['id'],))
        for row in c.execute("SELECT id FROM jobs WHERE updated < ? AND status IN ('failed','needs_review')",
                             (time.time()-RETENTION,)).fetchall():
            shutil.rmtree(ROOT/row['id'], ignore_errors=True)
            c.execute('DELETE FROM jobs WHERE id=?', (row['id'],))

    # A durable acknowledgement is written BEFORE deletion. Retry interrupted
    # cleanup on startup, but NEVER expire unacknowledged completed outputs.
    with db() as c:
        pending = [row['id'] for row in c.execute("SELECT id FROM jobs WHERE status='cleanup_pending'")]
    for job_id in pending:
        try:
            finish_cleanup(job_id)
        except OSError as exc:
            print(f'[CLEANUP PENDING] {job_id}: {exc}', flush=True)


def finish_cleanup(job_id):
    """Remove only the acknowledged UUID workspace; retain a tiny DB receipt."""
    with DELIVERY_LOCK:
        job = get_job(job_id)
        if job['status'] == 'delivered':
            return
        if job['status'] != 'cleanup_pending':
            raise HTTPException(409, 'No confirmed receipt for this job')
        workspace = ROOT / job['id']
        if str(uuid.UUID(job['id'])) != job['id'] or workspace.is_symlink():
            raise OSError('Unsafe cleanup workspace')
        if workspace.exists():
            shutil.rmtree(workspace)
        if workspace.exists() or workspace.is_symlink():
            raise OSError('Workspace cleanup incomplete')
        with db() as c:
            c.execute("UPDATE jobs SET status='delivered',output=NULL,error=NULL,updated=? WHERE id=? AND status='cleanup_pending'",
                      (time.time(), job_id))


def take_job(gpu):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute("SELECT id FROM jobs WHERE status='queued' AND (preferred_gpu IS NULL OR preferred_gpu=?) ORDER BY retry_count,created LIMIT 1",(gpu,)).fetchone()
        if row:
            c.execute("UPDATE jobs SET status='processing',gpu=?,updated=? WHERE id=?", (gpu,time.time(),row['id']))
            return row['id']
        return None


def gpu_memory_failure(exc, work):
    """Recognize a CUDA allocation failure; avoid retrying unrelated errors."""
    text=str(exc)
    path=work/'conversion.log'
    try:
        with path.open('rb') as log:
            log.seek(max(0,path.stat().st_size-32768))
            text+='\n'+log.read().decode(errors='replace')
    except OSError:pass
    return bool(re.search(r'CUDA out of memory|CUDA_ERROR_OUT_OF_MEMORY|CUBLAS_STATUS_ALLOC_FAILED|CUDA error: out of memory|GPU memory admission timeout',text,re.I))


def run_job(job_id, gpu, stop):
    with db() as c:
        job = c.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not job:
        return
    workspace = ROOT/job_id
    source = workspace/'input'/job['filename']
    work = workspace/'generated'
    output_dir = workspace/'output'
    pending = output_dir/'.output.part'
    try:
        output_dir.mkdir(exist_ok=True)
        if shutil.disk_usage(ROOT).free < MIN_FREE:
            raise RuntimeError('Insufficient free disk space to start conversion')
        if not source.is_file() or sha256(source) != job['input_sha256']:
            raise ValueError('Uploaded source is missing or its checksum changed')
        result = convert(source, work, {'gpu':gpu, 'threads':THREADS, 'source_type':job['source_type'],
                                        'language':job['language'], 'stop':stop,
                                        'model':os.environ.get('KARAOKE_SERVER_MODEL','htdemucs')})
        if stop.is_set():
            raise InterruptedError('Worker shutdown; job will resume')
        validate_mp4(result)
        target = output_dir/(Path(job['filename']).stem+'_Karaoke.mp4')
        digest = sha256(result)
        if target.exists():
            if sha256(target) != digest:
                raise RuntimeError('Recovered output differs from validated conversion')
        else:
            pending.unlink(missing_ok=True)
            with result.open('rb') as src, pending.open('xb') as dst:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
            if sha256(pending) != digest:
                raise RuntimeError('Output copy checksum mismatch')
            os.replace(pending, target)
        record = {**evidence(work), 'source_sha256':job['input_sha256'], 'output_sha256':digest,
                  'gpu':gpu, 'source_type':job['source_type'], 'language':job['language'],
                  'output_bytes':target.stat().st_size, 'elapsed_seconds':time.time()-job['created']}
        metadata = workspace/'evidence.json'
        temporary = workspace/'evidence.json.part'
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(temporary, metadata)
        with db() as c:
            c.execute("UPDATE jobs SET status='completed',output=?,output_sha256=?,output_size=?,error=NULL,updated=? WHERE id=?",
                      (target.name,digest,target.stat().st_size,time.time(),job_id))
    except InterruptedError as exc:
        with db() as c:
            c.execute("UPDATE jobs SET status='queued',gpu=NULL,error=?,updated=? WHERE id=?", (str(exc),time.time(),job_id))
    except NeedsReview as exc:
        with db() as c:
            c.execute("UPDATE jobs SET status='needs_review',error=?,updated=? WHERE id=?", (str(exc)[:2000],time.time(),job_id))
    except Exception as exc:
        # Retry a single explicit CUDA memory failure on the less-contended GPU.
        # Required artifacts remain required; never publish a broken file.
        alternate=GPU_DEVICES[0]
        if (gpu != alternate or len(GPU_DEVICES)==1) and job['retry_count'] < 1 and gpu_memory_failure(exc, work) and not stop.is_set():
            with db() as c:
                c.execute("UPDATE jobs SET status='queued',gpu=NULL,preferred_gpu=?,retry_count=retry_count+1,error=?,updated=? WHERE id=?",
                          (alternate,'Retrying GPU memory failure on GPU '+alternate,time.time(),job_id))
        else:
            with db() as c:
                c.execute("UPDATE jobs SET status='failed',error=?,updated=? WHERE id=?", (str(exc)[:2000],time.time(),job_id))
    finally:
        try:
            pending.unlink(missing_ok=True)
        except OSError:
            pass


def worker_loop(gpu, stop):
    while not stop.is_set():
        job = take_job(gpu)
        if job:
            run_job(job, gpu, stop)
        else:
            stop.wait(.15)


@asynccontextmanager
async def lifespan(_app):
    global STOP
    if not TOKEN:
        raise RuntimeError('BATCH_API_TOKEN must be configured')
    if (not GPU_DEVICES or len(set(GPU_DEVICES)) != len(GPU_DEVICES) or
            not 1 <= WORKERS_PER_GPU <= 20 or len(GPU_DEVICES)*WORKERS_PER_GPU > 20 or
            not 1 <= MAX_FILES <= 100 or THREADS < 1 or MAX_UPLOAD < 1 or MIN_FREE < 0):
        raise RuntimeError('Invalid batch worker or capacity configuration')
    # Single Uvicorn process; an OS lock prevents duplicate worker pools on one data directory.
    ROOT.mkdir(parents=True,exist_ok=True)
    lock = (ROOT/'service.lock').open('a+b')
    if os.name == 'posix':
        import fcntl
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            raise RuntimeError('Another batch API owns this data directory')
    STOP = threading.Event()
    workers = []
    try:
        init_db()
        clean_old()
        workers = [threading.Thread(target=worker_loop, args=(gpu, STOP), daemon=True,
                                    name=f'batch-gpu-{gpu}-{i}')
                   for gpu in GPU_DEVICES for i in range(WORKERS_PER_GPU)]
        for worker in workers:
            worker.start()
        yield
    finally:
        STOP.set()
        for worker in workers:
            worker.join(timeout=12)
        lock.close()


app = FastAPI(title='Karaoke Local Batch API', version='2.1.0', lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=os.environ.get(
    'BATCH_ALLOWED_HOSTS', 'localhost,127.0.0.1,testserver').split(','))


def authenticate(authorization: str | None = Header(default=None)):
    if not authorization or not hmac.compare_digest(authorization.encode(), ('Bearer '+TOKEN).encode()):
        raise HTTPException(401, 'Invalid bearer token', headers={'WWW-Authenticate':'Bearer'})


@app.middleware('http')
async def limit_upload(request: Request, call_next):
    # Reject unauthorized and oversized bodies before multipart parsing/spooling.
    if request.method == 'POST' and request.url.path in {'/v1/jobs','/v1/jobs/upload'}:
        if not hmac.compare_digest(request.headers.get('authorization','').encode(), ('Bearer '+TOKEN).encode()):
            return JSONResponse({'detail':'Invalid bearer token'}, status_code=401)
        try:
            size = int(request.headers['content-length'])
        except (KeyError, ValueError):
            return JSONResponse({'detail':'Content-Length required'}, status_code=411)
        overhead = 1024*1024 if request.url.path == '/v1/jobs' else 0
        if size <= 0 or size > MAX_UPLOAD+overhead:
            return JSONResponse({'detail':'Upload exceeds configured size limit or is empty'}, status_code=413)
    return await call_next(request)


def get_job(job_id):
    try:
        uuid.UUID(job_id)
    except (ValueError, AttributeError):
        raise HTTPException(404, 'Job not found')
    with db() as c:
        row = c.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not row:
        raise HTTPException(404, 'Job not found')
    return dict(row)


def metadata(filename, source_type, language):
    # Permit Danish/other Unicode names; reject path traversal and Windows-invalid names.
    if (not filename or len(filename.encode('utf-8')) > 200 or filename in {'.','..'} or
            any(c in filename for c in '\\/:*?"<>|{}') or any(ord(c)<32 for c in filename) or
            filename[-1] in ' .'):
        raise HTTPException(400, 'Unsafe filename')
    stem = Path(filename).stem
    if (not stem.strip() or stem.split('.')[0].upper() in
            {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}):
        raise HTTPException(400, 'Unsafe filename')
    suffix = Path(filename).suffix.lower()
    source_type = source_type or suffix.lstrip('.')
    if source_type not in {'mp4','mp3','zoom','singking'} or suffix != ('.mp3' if source_type=='mp3' else '.mp4'):
        raise HTTPException(400, 'Unsupported file type or source category')
    language = language or os.environ.get('KARAOKE_LANGUAGE','auto')
    if not re.fullmatch(r'auto|[a-z]{2,3}', language) or (source_type in {'zoom','singking'} and language=='auto'):
        raise HTTPException(400, 'Invalid language; screen sources need a fixed language')
    return source_type, language


def reserve(filename, size, source_type, language, digest=None, key=None):
    if not 0 < size <= MAX_UPLOAD:
        raise HTTPException(413, 'Upload exceeds configured size limit or is empty')
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        if key:
            old = c.execute('SELECT * FROM jobs WHERE request_key=?', (key,)).fetchone()
            if old:
                if (old['filename'],old['size'],old['input_sha256'],old['source_type'],old['language']) != (filename,size,digest,source_type,language):
                    raise HTTPException(409, 'Idempotency key belongs to different input/settings')
                return old['id'], old['status'], True
        active = c.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('uploading','queued','processing')").fetchone()[0]
        if active >= MAX_FILES:
            raise HTTPException(429, 'Server queue is full', headers={'Retry-After':'5'})
        reserved = c.execute("SELECT COALESCE(SUM(size),0) FROM jobs WHERE status='uploading'").fetchone()[0]
        if shutil.disk_usage(ROOT).free < MIN_FREE+reserved+size:
            raise HTTPException(507, 'Insufficient upload disk space')
        job_id, now = str(uuid.uuid4()), time.time()
        c.execute('''INSERT INTO jobs(id,status,filename,size,created,updated,input_sha256,request_key,source_type,language)
                     VALUES(?,?,?,?,?,?,?,?,?,?)''', (job_id,'uploading',filename,size,now,now,digest,key,source_type,language))
        return job_id, 'uploading', False


async def save_upload(job_id, filename, size, expected, chunks):
    workspace = ROOT/job_id
    incoming = workspace/'input'
    digest, count = hashlib.sha256(), 0
    try:
        incoming.mkdir(parents=True, mode=0o700)
        with (incoming/filename).open('xb') as out:
            async for chunk in chunks:
                count += len(chunk)
                if count > size or count > MAX_UPLOAD:
                    raise HTTPException(413, 'Upload exceeds declared size')
                if shutil.disk_usage(ROOT).free < MIN_FREE:
                    raise HTTPException(507, 'Insufficient free disk space')
                out.write(chunk)
                digest.update(chunk)
            out.flush()
            os.fsync(out.fileno())
        if count != size or (expected and digest.hexdigest()!=expected):
            raise HTTPException(422, 'Upload size/checksum mismatch')
        with db() as c:
            c.execute("UPDATE jobs SET status='queued',input_sha256=?,updated=? WHERE id=?",
                      (digest.hexdigest(),time.time(),job_id))
    except BaseException:
        shutil.rmtree(workspace, ignore_errors=True)
        with db() as c:
            c.execute("DELETE FROM jobs WHERE id=? AND status='uploading'", (job_id,))
        raise


def receipt(job_id, status):
    return {'job_id':job_id,'status':status,'status_url':f'/v1/jobs/{job_id}'}


@app.get('/health')
def health():
    return {'status':'ok','conversion_workers':len(GPU_DEVICES)*WORKERS_PER_GPU,
            'max_active_jobs':MAX_FILES, 'gpu_devices':len(GPU_DEVICES),
            'video_encoder':os.environ.get('CLOUD_ENCODER','h264_nvenc')}


@app.post('/v1/jobs/upload', status_code=202, dependencies=[Depends(authenticate)])
async def upload(request: Request):
    """Raw streaming upload, with stable source identity for safe client retries."""
    try:
        filename = unquote(request.headers.get('x-filename',''), errors='strict')
    except UnicodeError:
        raise HTTPException(400, 'Invalid filename encoding')
    source_type, language = metadata(filename,request.headers.get('x-source-type'),request.headers.get('x-language'))
    digest, key = request.headers.get('x-input-sha256',''), request.headers.get('idempotency-key','')
    if not re.fullmatch(r'[0-9a-f]{64}',digest) or not re.fullmatch(r'[0-9a-f]{64}',key):
        raise HTTPException(400, 'SHA256 and idempotency key must be 64 lowercase hex characters')
    size = int(request.headers['content-length'])
    job_id, status, existing = reserve(filename,size,source_type,language,digest,key)
    if not existing:
        await save_upload(job_id,filename,size,digest,request.stream())
        status = 'queued'
    return receipt(job_id,status)


@app.post('/v1/jobs', status_code=202, dependencies=[Depends(authenticate)])
async def submit(file: UploadFile=File(...), source_type: str|None=Form(None), language: str|None=Form(None)):
    """Legacy multipart clients remain supported; new client uses raw streaming."""
    try:
        filename = file.filename or ''
        source_type, language = metadata(filename,source_type,language)
        job_id, _, _ = reserve(filename,file.size or 0,source_type,language)
        async def chunks():
            while chunk := await file.read(1024*1024):
                yield chunk
        await save_upload(job_id,filename,file.size,None,chunks())
        return receipt(job_id,'queued')
    finally:
        await file.close()


@app.get('/v1/jobs/{job_id}',dependencies=[Depends(authenticate)])
def status(job_id):
    j = get_job(job_id)
    done = j['status']=='completed'
    return {'job_id':j['id'],'status':j['status'],'filename':j['filename'],'error':j['error'],
            'source_type':j['source_type'],'language':j['language'],'gpu':j['gpu'],
            'input_sha256':j['input_sha256'],'output_sha256':j['output_sha256'],'output_size':j['output_size'],
            'review_required':False,'approval':'automatic_unreviewed','retry_count':j['retry_count'],
            'cleanup_complete':j['status']=='delivered',
            'download_url':f'/v1/jobs/{job_id}/output' if done else None,
            'evidence_url':f'/v1/jobs/{job_id}/evidence' if done else None}


@app.get('/v1/jobs/{job_id}/output', dependencies=[Depends(authenticate)])
def download(job_id):
    # Open before releasing the receipt lock. On Linux an already-open download
    # can finish even if another verified client acknowledges the same output.
    with DELIVERY_LOCK:
        j = get_job(job_id)
        if j['status'] in {'cleanup_pending', 'delivered'}:
            raise HTTPException(410, 'Output already acknowledged')
        if j['status'] != 'completed' or not j['output']:
            raise HTTPException(409, 'Output is not ready')
        base = (ROOT/job_id/'output').resolve()
        path = (base/j['output']).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            raise HTTPException(404, 'Output not found')
        handle = path.open('rb')
        size = os.fstat(handle.fileno()).st_size
    def chunks():
        try:
            while chunk := handle.read(1024*1024):
                yield chunk
        finally:
            handle.close()
    return StreamingResponse(chunks(), media_type='video/mp4', background=BackgroundTask(handle.close),
        headers={'X-Output-SHA256':j['output_sha256'] or '', 'Content-Length':str(size),
                 'Content-Disposition':"attachment; filename*=UTF-8''"+quote(path.name,safe='')})


class DeliveryAck(BaseModel):
    output_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    output_size: int = Field(gt=0, strict=True)


@app.post('/v1/jobs/{job_id}/ack', dependencies=[Depends(authenticate)])
def acknowledge(job_id: str, received: DeliveryAck):
    """Trusted client confirms durable local save of the exact output."""
    with DELIVERY_LOCK:
        j = get_job(job_id)
        if j['status'] not in {'completed', 'cleanup_pending', 'delivered'}:
            raise HTTPException(409, 'Output is not ready for acknowledgement')
        if (received.output_sha256 != j['output_sha256'] or
                received.output_size != j['output_size']):
            raise HTTPException(409, 'Delivery checksum or size mismatch')
        if j['status'] == 'completed':
            with db() as c:
                c.execute("UPDATE jobs SET status='cleanup_pending',updated=? WHERE id=? AND status='completed'",
                          (time.time(), job_id))
        try:
            finish_cleanup(job_id)
        except OSError as exc:
            print(f'[CLEANUP PENDING] {job_id}: {exc}', flush=True)
            raise HTTPException(503, 'Receipt recorded; workspace cleanup pending', headers={'Retry-After':'5'}) from exc
        return {'job_id':job_id,'status':'delivered','cleanup_complete':True,
                'output_sha256':j['output_sha256'],'output_size':j['output_size']}


@app.get('/v1/jobs/{job_id}/evidence', dependencies=[Depends(authenticate)])
def get_evidence(job_id):
    with DELIVERY_LOCK:
        j = get_job(job_id)
        path = ROOT/j['id']/'evidence.json'
        if not path.is_file():
            raise HTTPException(404, 'Evidence not available')
        return json.loads(path.read_text(encoding='utf-8'))
