"""Upload MP4s from the two configured local folders to the GPU API."""
import os, sys, time
from pathlib import Path
import requests
API_BASE_URL=os.environ.get("KARAOKE_BATCH_API","https://your-gpu-host:8081").rstrip("/")
API_TOKEN=os.environ.get("KARAOKE_BATCH_TOKEN","")
ROOT=Path(__file__).resolve().parents[1]/"inputs"/"six-video-benchmark"
INPUT_FOLDERS=[ROOT/"folder1",ROOT/"folder2"]
OUTPUT_FOLDERS=[p/"karaoke" for p in INPUT_FOLDERS]

def run_file(session, source, outdir):
    outdir.mkdir(parents=True,exist_ok=True)
    target=outdir/f"{source.stem}_Karaoke.mp4"
    if target.exists():
        raise FileExistsError(f"Refusing to overwrite existing output: {target}")
    with source.open("rb") as stream:
        r=session.post(f"{API_BASE_URL}/v1/jobs",files={"file":(source.name,stream,"video/mp4")},timeout=(30,3600))
    r.raise_for_status(); job_id=r.json()["job_id"]
    while True:
        r=session.get(f"{API_BASE_URL}/v1/jobs/{job_id}",timeout=30); r.raise_for_status(); job=r.json()
        if job["status"]=="completed":
            temp=target.with_name(target.name+".part")
            with session.get(f"{API_BASE_URL}/v1/jobs/{job_id}/output",stream=True,timeout=(30,3600)) as response:
                response.raise_for_status()
                with temp.open("xb") as f:
                    for chunk in response.iter_content(1024*1024):
                        if chunk: f.write(chunk)
            try: temp.rename(target)
            except FileExistsError:
                temp.unlink(missing_ok=True)
                raise FileExistsError(f"Refusing to overwrite existing output: {target}")
            print(f"Saved {target}"); return True
        if job["status"]=="failed": print(f"Failed {source}: {job.get('error')}"); return False
        if job["status"] not in {"queued","processing"}:
            raise RuntimeError(f"Unexpected job status for {source}: {job['status']!r}")
        print(f"{source.name}: {job['status']}"); time.sleep(10)

def main():
    if not API_TOKEN: print("Set KARAOKE_BATCH_TOKEN",file=sys.stderr); return 2
    session=requests.Session(); session.headers["Authorization"]=f"Bearer {API_TOKEN}"; failed=False
    for folder,out in zip(INPUT_FOLDERS,OUTPUT_FOLDERS):
        if not folder.is_dir(): print(f"Missing input folder: {folder}",file=sys.stderr); failed=True; continue
        sources=sorted((p for p in folder.iterdir() if p.is_file() and p.suffix.lower()==".mp4"),key=lambda p:(p.name.casefold(),p.name))
        targets={}
        for source in sources:
            target=f"{source.stem}_Karaoke.mp4"
            key=target.casefold()
            if key in targets:
                print(f"Output collision in {out}: {targets[key].name} and {source.name} both map to {target}",file=sys.stderr)
                failed=True
            targets[key]=source
            if (out/target).exists():
                print(f"Output already exists; refusing to overwrite: {out/target}",file=sys.stderr)
                failed=True
        if failed: continue
        for source in sources:
            try:
                if not run_file(session,source,out): failed=True
            except (requests.RequestException, KeyError, ValueError, RuntimeError, FileExistsError) as exc:
                print(f"Failed {source}: {exc}",file=sys.stderr); failed=True
    return int(failed)

if __name__=="__main__": raise SystemExit(main())
