"""One launch processes the entire catalogue using one independent worker per GPU."""
import argparse
import contextlib
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import batch


def write_manifest(db, path):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w",encoding="utf-8") as stream:
        for row in db.execute("SELECT * FROM assets WHERE active=1 ORDER BY ordinal"):
            stream.write(batch.dumps(dict(row))+"\n")
    temporary.replace(path)


def transfer_stages(source, destination, assigned=None):
    with destination:
        for row in source.execute("SELECT * FROM stages"):
            if assigned is not None and row["asset_id"] not in assigned:
                continue
            destination.execute('''INSERT INTO stages VALUES(?,?,?,?,?,?,?,?,?)
              ON CONFLICT(asset_id,stage,signature) DO UPDATE SET
              status=excluded.status,result_json=excluded.result_json,error=excluded.error,
              attempts=excluded.attempts,elapsed_s=excluded.elapsed_s,updated_at=excluded.updated_at
              WHERE excluded.updated_at > stages.updated_at
                 OR (excluded.updated_at = stages.updated_at AND excluded.attempts > stages.attempts)
                 OR (excluded.updated_at = stages.updated_at AND excluded.attempts = stages.attempts
                     AND excluded.status = 'complete' AND stages.status != 'complete')''',tuple(row))


def partition_assets(asset_ids, worker_count):
    """Assign every unique content hash exactly once, independent of report batch size."""
    if worker_count < 1:
        raise ValueError("Worker count must be positive")
    assignments=[set() for _ in range(worker_count)]
    for asset_id in asset_ids:
        assignments[int(asset_id,16)%worker_count].add(asset_id)
    return assignments


def merge_saved_workers(root, master):
    """Recover saved work, including workers from a previous larger GPU count."""
    paths=list((root/"workers").glob("worker_*/progress.sqlite3"))
    for path in paths:
        with batch.single_worker(path.parent/"worker.lock"),contextlib.closing(batch.connect(path)) as worker:
            transfer_stages(worker,master)


def worker_config(cfg, index, count, manifest, root):
    result=copy.deepcopy(cfg)
    result["output_folder"]=str(root/"workers"/f"worker_{index:02d}")
    result["temp_folder"]=str(Path(cfg["temp_folder"])/f"worker_{index:02d}")
    result["inventory_manifest"]=str(manifest)
    result["worker_index"]=index; result["worker_count"]=count
    # CUDA_VISIBLE_DEVICES exposes one physical card as logical cuda:0.
    result["music"]["device"]="cuda:0"
    result["visual"]["nudenet"]["device"]="cuda:0"
    result["visual"]["violence"]["device"]="cuda:0"
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",default=str(batch.BASE/"config.json"))
    parser.add_argument("--gpus",default="0",help="Physical NVIDIA indices, e.g. 0 or 0,1")
    parser.add_argument("--limit-per-gpu",type=int,help="Pilot limit only; omit for all remaining media")
    parser.add_argument("--import-reviews")
    for option in ("scan-only","check","merge-only","verify-hashes","retry-errors"):
        parser.add_argument("--"+option,action="store_true")
    args=parser.parse_args(argv)
    devices=[x.strip() for x in args.gpus.split(",")]
    if not devices or any(not x.isdigit() for x in devices):
        parser.error("--gpus must contain unique nonnegative GPU indices")
    devices=[str(int(x)) for x in devices]
    if len(set(devices))!=len(devices):
        parser.error("--gpus must contain unique nonnegative GPU indices")
    if args.limit_per_gpu is not None and args.limit_per_gpu<1:
        parser.error("--limit-per-gpu must be positive")
    cfg=batch.load_config(args.config); root=Path(cfg["output_folder"])
    root.mkdir(parents=True,exist_ok=True)
    taxonomy=json.loads(Path(cfg["taxonomy_file"]).read_text(encoding="utf-8"))
    with batch.single_worker(root/"worker.lock"),contextlib.closing(batch.connect(root/"progress.sqlite3")) as master:
        # Inventory is shared. Existing size/mtime signatures skip repeated full-file reads.
        if args.verify_hashes or (not args.merge_only and not args.import_reviews):
            print(f"Inventory: {batch.scan(master,cfg,args.verify_hashes)} media files",flush=True)
        # Also recovers stages if an earlier dispatcher was killed before its merge.
        # The worker lock prevents a new dispatcher racing a surviving old child.
        merge_saved_workers(root,master)
        manifest=root/"inventory.jsonl"; write_manifest(master,manifest)
        if args.import_reviews:
            print(f"Imported {batch.import_reviews(master,args.import_reviews,cfg['policy_version'])} reviews")
        children=[]; worker_paths=[]; interrupted=False
        try:
            if not args.scan_only and not args.merge_only and not args.import_reviews:
                assignments=partition_assets(
                    (row["asset_id"] for row in master.execute("SELECT DISTINCT asset_id FROM assets WHERE active=1")),
                    len(devices))
                for index,device in enumerate(devices):
                    part=worker_config(cfg,index,len(devices),manifest,root)
                    out=Path(part["output_folder"]); out.mkdir(parents=True,exist_ok=True)
                    path=out/"worker_config.json"; path.write_text(batch.dumps(part),encoding="utf-8")
                    database=out/"progress.sqlite3"; worker_paths.append(database)
                    # A changed GPU count can reuse completed results from the master.
                    with batch.single_worker(out/"worker.lock"),contextlib.closing(batch.connect(database)) as worker:
                        transfer_stages(master,worker,assignments[index])
                    env=dict(os.environ); env["CUDA_VISIBLE_DEVICES"]=device
                    env["OMP_NUM_THREADS"]=str(cfg["music"].get("torch_threads",2))
                    env["HF_HUB_OFFLINE"]="1"; env["TRANSFORMERS_OFFLINE"]="1"
                    command=[sys.executable,str(batch.BASE/"batch.py"),"--config",str(path)]
                    if args.limit_per_gpu: command += ["--limit",str(args.limit_per_gpu)]
                    if args.check: command += ["--check"]
                    if args.retry_errors: command += ["--retry-errors"]
                    log=(out/"worker.log").open("a",encoding="utf-8")
                    log.write(f"\n{batch.now()} Starting physical GPU {device}\n"); log.flush()
                    try:
                        process=subprocess.Popen(command,env=env,stdout=log,stderr=subprocess.STDOUT)
                    except BaseException:
                        log.close()
                        raise
                    children.append((process,log,index))
                    print(f"GPU {device}: {len(assignments[index])} unique media assigned; log {out/'worker.log'}",flush=True)
                while any(process.poll() is None for process,_,_ in children):
                    time.sleep(1)
        except BaseException:
            interrupted=True
            for process,_,_ in children:
                if process.poll() is None: process.terminate()
            raise
        finally:
            for process,log,_ in children:
                try: process.wait(timeout=30)
                except subprocess.TimeoutExpired: process.kill(); process.wait()
                log.close()
            # Merge only saved stages. Unfinished items remain visible as pending/incomplete.
            for path in worker_paths:
                if path.is_file():
                    with contextlib.closing(batch.connect(path)) as worker:
                        transfer_stages(worker,master)
            if not interrupted:
                batch.export(master,cfg,batch.signatures(cfg,taxonomy))
        failures=[index for p,_,index in children if p.returncode]
        if failures:
            print(f"Worker failure(s) {failures}; see worker logs. Saved stages can be resumed.",file=sys.stderr)
            return 1
    return 0


if __name__=="__main__":
    try: raise SystemExit(main())
    except KeyboardInterrupt:
        print("Stopped. Rerun the same command to resume saved stages."); raise SystemExit(130)
    except Exception as exc:
        print(f"ERROR: {exc}",file=sys.stderr); raise SystemExit(1)
