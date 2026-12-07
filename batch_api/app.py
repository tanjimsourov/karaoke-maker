import hmac, os, re, shutil, sqlite3, threading, time, uuid
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import Depends, FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
ROOT=Path(os.environ.get("BATCH_API_DATA","/app/batch-data")).resolve(); DB=ROOT/"jobs.sqlite3"
MAX_UPLOAD=int(os.environ.get("BATCH_MAX_UPLOAD_BYTES",str(4*1024**3))); MAX_FILES=int(os.environ.get("BATCH_MAX_FILES","20")); RETENTION=int(os.environ.get("BATCH_RETENTION_SECONDS",str(7*86400))); TOKEN=os.environ.get("BATCH_API_TOKEN","")
STOP=threading.Event(); WORKER=None

def db():
 ROOT.mkdir(parents=True,exist_ok=True); c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row
 c.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY,status TEXT NOT NULL,filename TEXT NOT NULL,size INTEGER NOT NULL,created REAL NOT NULL,updated REAL NOT NULL,error TEXT,output TEXT)"); c.commit(); return c

def clean_old():
 with db() as c:
  for row in c.execute("SELECT id,filename FROM jobs WHERE status='processing'").fetchall():
   source=ROOT/row['id']/'input'/row['filename']
   if source.is_file():c.execute("UPDATE jobs SET status='queued',updated=? WHERE id=?",(time.time(),row['id']))
   else:c.execute("UPDATE jobs SET status='failed',error=?,updated=? WHERE id=?",("Input file is missing during startup recovery",time.time(),row['id']))
  for row in c.execute("SELECT id FROM jobs WHERE created < ? AND status IN ('completed','failed')",(time.time()-RETENTION,)).fetchall():
   shutil.rmtree(ROOT/row['id'],ignore_errors=True); c.execute("DELETE FROM jobs WHERE id=?",(row['id'],))

def take_job():
 with db() as c:
  c.execute("BEGIN IMMEDIATE"); row=c.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
  if row: c.execute("UPDATE jobs SET status='processing',updated=? WHERE id=? AND status='queued'",(time.time(),row['id']))
  return row['id'] if row else None

def run_job(job_id):
 with db() as c: job=c.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone()
 if not job:return
 workspace=ROOT/job_id
 try:
  source=workspace/'input'/job['filename']; output=workspace/'output'; output.mkdir(parents=True,exist_ok=True)
  from process_job import convert_song
  result=convert_song(source,{"language":os.environ.get("KARAOKE_LANGUAGE","da"),"model":os.environ.get("KARAOKE_SERVER_MODEL","htdemucs"),"threads":int(os.environ.get("KARAOKE_SERVER_THREADS","2")),"gpu_slots":1,"encoder":os.environ.get("CLOUD_ENCODER","libx264"),"output_dir":str(output)})
  target=output/(Path(job['filename']).stem+"_Karaoke.mp4"); shutil.copy2(result,target)
  with db() as c:c.execute("UPDATE jobs SET status='completed',output=?,updated=? WHERE id=?",(target.name,time.time(),job_id))
 except Exception as exc:
  with db() as c:c.execute("UPDATE jobs SET status='failed',error=?,updated=? WHERE id=?",(str(exc)[:2000],time.time(),job_id))


def worker_loop():
 while not STOP.is_set():
  job=take_job()
  if job:run_job(job)
  else:STOP.wait(1)

@asynccontextmanager
async def lifespan(_app):
 global WORKER
 if not TOKEN:raise RuntimeError("BATCH_API_TOKEN must be configured")
 clean_old(); WORKER=threading.Thread(target=worker_loop,daemon=True); WORKER.start(); yield; STOP.set()
 if WORKER:WORKER.join(timeout=10)
app=FastAPI(title="Karaoke Batch API",version="1.0.0",lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware,allowed_hosts=os.environ.get("BATCH_ALLOWED_HOSTS","localhost,127.0.0.1,testserver").split(","))

def authenticate(authorization: str|None=Header(default=None)):
 if not authorization or not hmac.compare_digest(authorization,"Bearer "+TOKEN):raise HTTPException(401,"Invalid bearer token",headers={"WWW-Authenticate":"Bearer"})

def get_job(job_id):
 try:uuid.UUID(job_id)
 except ValueError:raise HTTPException(404,"Job not found")
 with db() as c:row=c.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone()
 if not row:raise HTTPException(404,"Job not found")
 return dict(row)

@app.get("/health")
def health():return {"status":"ok"}
@app.post("/v1/jobs",status_code=202)
async def submit(file:UploadFile=File(...),_auth:None=Depends(authenticate)):
 with db() as c:
  if c.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','processing')").fetchone()[0]>=MAX_FILES:raise HTTPException(429,"Server queue is full")
 if file.size is not None and file.size>MAX_UPLOAD:raise HTTPException(413,"Upload exceeds configured size limit")
 content_length=file.headers.get('content-length')
 if content_length:
  try:declared_size=int(content_length)
  except ValueError:raise HTTPException(400,"Invalid Content-Length")
  if declared_size>MAX_UPLOAD:raise HTTPException(413,"Upload exceeds configured size limit")
 filename=Path((file.filename or "").replace("\\","/")).name
 if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _().-]{0,180}\.mp4",filename,re.I):raise HTTPException(400,"Upload must have a safe .mp4 filename")
 job_id,size=str(uuid.uuid4()),0; workspace=ROOT/job_id; incoming=workspace/'input'; incoming.mkdir(parents=True,mode=0o700)
 try:
  with (incoming/filename).open('xb') as out:
   while chunk:=await file.read(1024*1024):
    size+=len(chunk)
    if size>MAX_UPLOAD:raise HTTPException(413,"Upload exceeds configured size limit")
    out.write(chunk)
  if not size:raise HTTPException(400,"Empty upload")
  with db() as c:
   active=c.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','processing')").fetchone()[0]
   if active>=MAX_FILES:raise HTTPException(429,"Server queue is full")
   now=time.time();c.execute("INSERT INTO jobs(id,status,filename,size,created,updated) VALUES(?,?,?,?,?,?)",(job_id,'queued',filename,size,now,now))
  return {"job_id":job_id,"status":"queued","status_url":f"/v1/jobs/{job_id}"}
 except Exception:shutil.rmtree(workspace,ignore_errors=True);raise
 finally:await file.close()
@app.get("/v1/jobs/{job_id}",dependencies=[Depends(authenticate)])
def status(job_id):
 j=get_job(job_id);return {"job_id":j['id'],"status":j['status'],"filename":j['filename'],"error":j['error'],"download_url":f"/v1/jobs/{job_id}/output" if j['status']=='completed' else None}
@app.get("/v1/jobs/{job_id}/output",dependencies=[Depends(authenticate)])
def download(job_id):
 j=get_job(job_id)
 if j['status']!='completed' or not j['output']:raise HTTPException(409,"Output is not ready")
 base=(ROOT/job_id/'output').resolve();path=(base/j['output']).resolve()
 if not path.is_relative_to(base) or not path.is_file():raise HTTPException(404,"Output not found")
 return FileResponse(path,media_type="video/mp4",filename=path.name)
