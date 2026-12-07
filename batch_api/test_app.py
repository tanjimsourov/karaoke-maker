import os, shutil, tempfile, time, unittest
from pathlib import Path
from fastapi.testclient import TestClient
os.environ.setdefault("BATCH_API_TOKEN","test-token"); data=Path(tempfile.mkdtemp()); os.environ["BATCH_API_DATA"]=str(data)
from app import app, get_job, db, ROOT, clean_old, run_job
class T(unittest.TestCase):
 def setUp(self):self.context=TestClient(app);self.context.__enter__();self.c=self.context;self.h={"Authorization":"Bearer test-token"}
 def tearDown(self):self.context.__exit__(None,None,None)
 def test_auth(self):self.assertEqual(self.c.post("/v1/jobs",files={"file":("x.mp4",b"x")}).status_code,401)
 def test_filename_safety_and_status(self):
  self.assertEqual(self.c.post("/v1/jobs",headers=self.h,files={"file":("x.exe",b"x")}).status_code,400)
  r=self.c.post("/v1/jobs",headers=self.h,files={"file":("song.mp4",b"video")});self.assertEqual(r.status_code,202);j=r.json();self.assertEqual(get_job(j['job_id'])['filename'],'song.mp4')
  self.assertEqual(self.c.get(f"/v1/jobs/{j['job_id']}",headers=self.h).json()['status'],'queued');self.assertEqual(self.c.get(f"/v1/jobs/{j['job_id']}/output",headers=self.h).status_code,409)
 def test_capacity_checked_before_workspace_creation(self):
  import app as api
  old=api.MAX_FILES
  try:
   api.MAX_FILES=0
   r=self.c.post('/v1/jobs',headers=self.h,files={'file':('full.mp4',b'video')})
   self.assertEqual(r.status_code,429)
   with db() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],0)
  finally:api.MAX_FILES=old
 def test_recovery_requires_input_file(self):
  import app as api
  job_id='00000000-0000-0000-0000-000000000001';now=time.time()
  (api.ROOT/job_id/'input').mkdir(parents=True,exist_ok=True)
  old_db=api.DB;api.DB=api.ROOT/'test-recovery.sqlite3'
  try:
   c=db()
    c.execute("INSERT INTO jobs(id,status,filename,size,created,updated) VALUES(?,?,?,?,?,?)",(job_id,'processing','missing.mp4',1,now,now))
    c.close()
   clean_old()
   c=db()
    status=c.execute('SELECT status FROM jobs WHERE id=?',(job_id,)).fetchone()['status']
    c.close()
   self.assertEqual(status,'failed')
  finally:
   api.DB=old_db;shutil.rmtree(api.ROOT/job_id,ignore_errors=True);(api.ROOT/'test-recovery.sqlite3').unlink(missing_ok=True)
 def test_conversion_failure_preserves_uploaded_input(self):
  from unittest.mock import patch
  import app as api
  job_id='00000000-0000-0000-0000-000000000002';folder=api.ROOT/job_id/'input';folder.mkdir(parents=True,exist_ok=True)
  source=folder/'song.mp4';source.write_bytes(b'input');now=1
  old_db=api.DB;api.DB=api.ROOT/'test-failure.sqlite3'
  try:
   c=db()
    c.execute("INSERT INTO jobs(id,status,filename,size,created,updated) VALUES(?,?,?,?,?,?)",(job_id,'processing','song.mp4',5,now,now))
    c.close()
   with patch.dict('sys.modules',{'process_job':__import__('types').SimpleNamespace(convert_song=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('conversion failed')))}):run_job(job_id)
   self.assertTrue(source.is_file())
  finally:
   api.DB=old_db;shutil.rmtree(api.ROOT/job_id,ignore_errors=True);(api.ROOT/'test-failure.sqlite3').unlink(missing_ok=True)
if __name__=='__main__':unittest.main()
