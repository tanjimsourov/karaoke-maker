"""SMC unified local batch. Originals are read only; review remains a separate decision."""
from __future__ import annotations
import argparse
import contextlib
import csv
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

BASE = Path(__file__).resolve().parent
SCHEMA = "smc-unified-1"

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False)

def file_hash(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def content_digest(path):
    path = Path(path)
    if not path.exists():
        return "MISSING"
    if path.is_file():
        return file_hash(path)
    h = hashlib.sha256()
    for item in sorted(path.rglob("*")):
        if item.is_file() and not any(p.startswith(".") for p in item.relative_to(path).parts):
            h.update(str(item.relative_to(path)).replace("\\", "/").encode())
            h.update(file_hash(item).encode())
    return h.hexdigest()

def command(args, timeout):
    completed = subprocess.run([str(x) for x in args], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
        text=True, encoding="utf-8", errors="replace", check=False)
    if completed.returncode:
        raise RuntimeError(f"{Path(args[0]).name} failed: {completed.stderr[-1200:]}")
    return completed.stdout

def connect(path):
    db = sqlite3.connect(str(path))
    db.row_factory = sqlite3.Row
    db.executescript('''PRAGMA journal_mode=WAL;
      CREATE TABLE IF NOT EXISTS assets(
        path TEXT PRIMARY KEY, asset_id TEXT NOT NULL, size INTEGER,
        mtime_ns INTEGER, ordinal INTEGER UNIQUE, batch INTEGER, active INTEGER);
      CREATE TABLE IF NOT EXISTS stages(
        asset_id TEXT, stage TEXT, signature TEXT, status TEXT,
        result_json TEXT, error TEXT, attempts INTEGER, elapsed_s REAL,
        updated_at TEXT, PRIMARY KEY(asset_id,stage,signature));
      CREATE TABLE IF NOT EXISTS reviews(
        asset_id TEXT, policy_version TEXT, decision TEXT, reviewer TEXT,
        scope TEXT, reason TEXT, reviewed_at TEXT,
        PRIMARY KEY(asset_id,policy_version));
      CREATE TABLE IF NOT EXISTS review_audit(
        asset_id TEXT, policy_version TEXT, decision TEXT, reviewer TEXT,
        scope TEXT, reason TEXT, reviewed_at TEXT);
      CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT);
    ''')
    return db

@contextlib.contextmanager
def single_worker(path):
    stream = Path(path).open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if path.stat().st_size == 0:
                stream.write(b"0"); stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        stream.close()
        raise RuntimeError("Another worker owns this output folder.")
    try:
        yield
    finally:
        if os.name == "nt":
            stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(stream, fcntl.LOCK_UN)
        stream.close()

def scan(db, cfg, verify=False):
    root = Path(cfg["source_folder"]).resolve()
    output = Path(cfg["output_folder"]).resolve()
    if not root.is_dir():
        raise ValueError(f"Source folder does not exist: {root}")
    if output == root or root in output.parents:
        raise ValueError("Output folder must be outside the source tree.")
    worker_index,worker_count = worker_settings(cfg)
    if cfg.get("inventory_manifest"):
        entries = []
        seen_paths,seen_ordinals = set(),set()
        with Path(cfg["inventory_manifest"]).open(encoding="utf-8-sig") as handle:
            for line,text in enumerate(handle,1):
                if not text.strip():
                    continue
                item = json.loads(text)
                aid = item.get("asset_id","")
                if not isinstance(aid,str) or len(aid)!=64 or any(c not in "0123456789abcdef" for c in aid):
                    raise ValueError(f"Invalid manifest asset hash at line {line}.")
                if int(aid,16) % worker_count != worker_index:
                    continue
                p = Path(item["path"]).resolve()
                if root not in p.parents or not p.is_file():
                    raise ValueError(f"Manifest source is missing or outside the source tree: {p}")
                for field in ("size","mtime_ns","ordinal","batch"):
                    if not isinstance(item.get(field),int) or isinstance(item[field],bool):
                        raise ValueError(f"Invalid manifest {field} at line {line}.")
                if item["size"]<0 or item["ordinal"]<1 or item["batch"]<1:
                    raise ValueError(f"Invalid manifest numeric values at line {line}.")
                if str(p) in seen_paths or item["ordinal"] in seen_ordinals:
                    raise ValueError(f"Duplicate manifest path or ordinal at line {line}.")
                seen_paths.add(str(p)); seen_ordinals.add(item["ordinal"])
                before = p.stat()
                if (before.st_size,before.st_mtime_ns)!=(item["size"],item["mtime_ns"]):
                    raise ValueError(f"Manifest source changed; renew the inventory snapshot: {p}")
                if verify and file_hash(p)!=aid:
                    raise ValueError(f"Manifest source hash changed; renew the inventory snapshot: {p}")
                after = p.stat()
                if (after.st_size,after.st_mtime_ns)!=(before.st_size,before.st_mtime_ns):
                    raise ValueError(f"Source changed while checking manifest: {p}")
                entries.append((str(p),aid,item["size"],item["mtime_ns"],item["ordinal"],item["batch"]))
        with db:
            db.execute("UPDATE assets SET active=0")
            # Clear only inventory paths; hash-keyed analysis and review history
            # survive refreshed manifests and changes to worker assignment.
            db.execute("DELETE FROM assets")
            db.executemany("INSERT INTO assets VALUES(?,?,?,?,?,?,1)",entries)
        return len(entries)
    extensions = {str(x).lower() for x in cfg["extensions"]}
    files = sorted((p for p in (root.rglob("*") if cfg["recursive"] else root.iterdir())
                    if p.is_file() and not p.is_symlink() and p.suffix.lower() in extensions),
                   key=lambda p: str(p).casefold())
    ordinal = db.execute("SELECT COALESCE(MAX(ordinal),0) FROM assets").fetchone()[0]
    with db:
        db.execute("UPDATE assets SET active=0")
        for p in files:
            path = str(p.resolve()); s = p.stat()
            old = db.execute("SELECT * FROM assets WHERE path=?", (path,)).fetchone()
            unchanged = old and old["size"] == s.st_size and old["mtime_ns"] == s.st_mtime_ns
            digest = old["asset_id"] if unchanged and not verify else file_hash(p)
            after = p.stat()
            if (s.st_size, s.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise RuntimeError(f"File changed during inventory: {p}")
            if old:
                idx, batch = old["ordinal"], old["batch"]
            else:
                ordinal += 1; idx = ordinal
                batch = (idx - 1) // cfg["batch_size"] + 1
            db.execute("INSERT OR REPLACE INTO assets VALUES(?,?,?,?,?,?,1)",
                       (path,digest,s.st_size,s.st_mtime_ns,idx,batch))
    return len(files)

def worker_settings(cfg):
    index,count = cfg.get("worker_index",0),cfg.get("worker_count",1)
    if not isinstance(index,int) or isinstance(index,bool) or not isinstance(count,int) or isinstance(count,bool):
        raise ValueError("Worker index and count must be integers.")
    if count<1 or index<0 or index>=count:
        raise ValueError("Worker count must be positive and index within its range.")
    return index,count

def probe(path, cfg):
    info = json.loads(command([cfg["ffprobe"],"-v","error","-show_format",
                              "-show_streams","-of","json",path], 120))
    streams = info.get("streams", [])
    duration = float(info.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or duration <= 0 or duration > cfg["max_duration_seconds"]:
        raise ValueError("Missing, invalid or over-limit media duration; review file manually.")
    video = any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
                for s in streams)
    audio = any(s.get("codec_type") == "audio" for s in streams)
    if Path(path).suffix.lower() == ".mp4" and not video:
        raise ValueError("MP4 has no playable video stream.")
    raw_tags = dict(info.get("format", {}).get("tags", {}))
    for stream in streams:
        for k, v in stream.get("tags", {}).items():
            raw_tags.setdefault(k,v)
    source_tags = {k.lower(): {"value":v,"source":"container_tag"} for k,v in raw_tags.items()}
    return {"status":"complete","duration_seconds":duration,"has_video":video,
            "has_audio":audio,"source_tags":source_tags}

def signatures(cfg, taxonomy):
    packages = {}
    for name in ("nudenet","onnxruntime-gpu","opencv-python-headless","openvino",
                 "openvino-genai","librosa","torch","torchvision","transformers","accelerate"):
        try: packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError: packages[name] = "not_installed"
    visual = cfg["visual"]
    common = {"runner":file_hash(BASE / "batch.py"),"schema":SCHEMA}
    params = {
        "probe": {"ffprobe":cfg["ffprobe"],"max_duration":cfg["max_duration_seconds"]},
        "visual": {"config":visual,"code":file_hash(BASE.parent / "content_checker" / "visual.py"),
          "nudity_weights":content_digest(visual["nudenet"]["model_path"]) if visual["nudenet"]["enabled"] else None,
          "violence_weights":content_digest(visual["violence"]["model_dir"]) if visual["violence"]["enabled"] else None,
          "packages":packages},
        "music": {"config":cfg["music"],"code":file_hash(BASE / "music.py"),
          "taxonomy":taxonomy,"ffmpeg":cfg["ffmpeg"],"packages":packages,
          "weights":content_digest(cfg["music"]["clap_model_path"]) if cfg["music"]["clap_enabled"] else None}}
    return {stage: hashlib.sha256(dumps({**common,**value}).encode()).hexdigest()
            for stage,value in params.items()}

def cached(db, asset_id, stage, sig):
    return db.execute("SELECT * FROM stages WHERE asset_id=? AND stage=? AND signature=?",
                      (asset_id,stage,sig)).fetchone()

def run_stage(db, asset_id, stage, sig, action, max_attempts=3, retry_errors=False):
    old = cached(db,asset_id,stage,sig)
    if old and (old["status"] in {"complete","not_applicable"} or
                (old["attempts"] >= max_attempts and not retry_errors)):
        return old
    start = time.monotonic()
    try:
        result = action(); status = result["status"]
        if status not in {"complete","partial","not_applicable"}:
            raise ValueError(f"Unexpected stage status {status!r}")
        payload = dumps(result); error = None
    except Exception as exc:
        status,payload,error = "error",None,f"{type(exc).__name__}: {exc}"[:2000]
    with db:
        db.execute("INSERT OR REPLACE INTO stages VALUES(?,?,?,?,?,?,?,?,?)",
          (asset_id,stage,sig,status,payload,error,(old["attempts"] if old else 0)+1,
           round(time.monotonic()-start,3),now()))
    return cached(db,asset_id,stage,sig)

def process_asset(db, row, cfg, sigs, visual, music, retry_errors=False):
    path = Path(row["path"]); aid = row["asset_id"]
    stat = path.stat()
    if (stat.st_size,stat.st_mtime_ns) != (row["size"],row["mtime_ns"]):
        raise RuntimeError("Source changed after inventory; rerun inventory.")
    p = run_stage(db,aid,"probe",sigs["probe"],lambda:probe(path,cfg),
                  cfg["max_attempts"],retry_errors)
    if p["status"] != "complete": return
    meta = json.loads(p["result_json"])
    run_stage(db,aid,"visual",sigs["visual"],
        lambda: visual.analyse(path,meta["duration_seconds"]) if meta["has_video"] else
                {"status":"not_applicable","review_status":"NOT_APPLICABLE","findings":[]},
        cfg["max_attempts"],retry_errors)
    def analyse_music():
        if not cfg["music"].get("enabled", True):
            return {"status":"not_applicable","reason":"Music metadata analysis disabled"}
        if not meta["has_audio"]:
            raise ValueError("No audio stream; music analysis unavailable.")
        with tempfile.TemporaryDirectory(prefix="audio_",dir=cfg["temp_folder"]) as directory:
            wav = Path(directory) / "audio.wav"
            command([cfg["ffmpeg"],"-nostdin","-v","error","-y","-i",path,
                     "-map","0:a:0","-vn","-ac","1","-ar","48000",
                     "-c:a","pcm_s16le","-threads",str(cfg["ffmpeg_threads"]),wav],
                    cfg["ffmpeg_timeout_seconds"])
            return music.analyse(wav,meta["source_tags"])
    run_stage(db,aid,"music",sigs["music"],analyse_music,cfg["max_attempts"],retry_errors)
    after = path.stat()
    if (after.st_size,after.st_mtime_ns) != (row["size"],row["mtime_ns"]):
        with db:
            db.execute("DELETE FROM stages WHERE asset_id=?",(aid,))
        raise RuntimeError("Source changed during analysis; results invalidated. Rerun inventory.")

class UnavailableAnalyzer:
    """Keep one failed model initialization from suppressing the other branch."""
    def __init__(self, message):
        self.message = message

    def analyse(self, *args, **kwargs):
        raise RuntimeError(self.message)

def initialize_analyzers(cfg, taxonomy):
    analyzers, errors = {}, []
    for stage in ("visual", "music"):
        try:
            if stage == "visual":
                from visual import VisualAnalyzer
                analyzers[stage] = VisualAnalyzer(cfg["visual"])
            else:
                if not cfg["music"].get("enabled", True):
                    analyzers[stage] = None
                    continue
                from music import MusicAnalyzer
                analyzers[stage] = MusicAnalyzer(cfg["music"], taxonomy)
                if hasattr(analyzers[stage], "preflight"):
                    analyzers[stage].preflight()
        except Exception as exc:
            message = f"{stage} model initialization failed: {type(exc).__name__}: {exc}"
            errors.append(message)
            analyzers[stage] = UnavailableAnalyzer(message)
    return analyzers["visual"], analyzers["music"], errors

def import_reviews(db, path, policy):
    allowed = {"APPROVED","CONFIRMED_EXPLICIT","PENDING"}
    with Path(path).open(encoding="utf-8-sig",newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"asset_id","decision","reviewer","scope","reason","policy_version"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("Review CSV is missing required columns.")
        rows = list(reader)
    seen = set()
    for row in rows:
        if None in row or any(row.get(field) is None for field in required):
            raise ValueError("Malformed review CSV row.")
        if row["asset_id"] in seen:
            raise ValueError("Duplicate asset hash in review CSV; submit one decision per asset.")
        seen.add(row["asset_id"])
        if row.get("decision") not in allowed or row.get("policy_version") != policy:
            raise ValueError("Invalid review decision or policy version.")
        if not row.get("reviewer","").strip() or not row.get("reason","").strip():
            raise ValueError("Reviewer and reason are required.")
        if row.get("scope") not in {"full_video_and_audio","full_audio","partial"}:
            raise ValueError("Review scope must be full_video_and_audio, full_audio or partial.")
        assets = db.execute("SELECT path FROM assets WHERE asset_id=? AND active=1",(row["asset_id"],)).fetchall()
        if not assets:
            raise ValueError("Review hash is not in the active inventory.")
        for asset in assets:
            media = Path(asset["path"])
            before = media.stat()
            digest = file_hash(media)
            after = media.stat()
            if digest != row["asset_id"] or (before.st_size,before.st_mtime_ns) != (after.st_size,after.st_mtime_ns):
                raise ValueError("Review media changed; rescan and review the actual current bytes.")
    with db:
        for row in rows:
            values = (row["asset_id"],policy,row["decision"],row["reviewer"],row["scope"],row["reason"],now())
            db.execute("INSERT OR REPLACE INTO reviews VALUES(?,?,?,?,?,?,?)",values)
            db.execute("INSERT INTO review_audit VALUES(?,?,?,?,?,?,?)",values)
    return len(rows)

def make_record(db, row, cfg, sigs):
    results,stages = {},{}
    for stage,sig in sigs.items():
        old = cached(db,row["asset_id"],stage,sig)
        stages[stage] = {"status":old["status"] if old else "pending",
                         "error":old["error"] if old else None,
                         "signature":sig,"elapsed_s":old["elapsed_s"] if old else None}
        results[stage] = json.loads(old["result_json"]) if old and old["result_json"] else {}
    review_row = db.execute("SELECT * FROM reviews WHERE asset_id=? AND policy_version=?",
                           (row["asset_id"],cfg["policy_version"])).fetchone()
    review = dict(review_row) if review_row else {"decision":"PENDING"}
    # Export may run without inventory. Never reuse an approval for a path whose
    # current size/mtime no longer match the inventoried bytes. Use --verify-hashes
    # for deliberate full rehashing, including same-size/same-mtime replacements.
    source_error = None
    try:
        current = Path(row["path"]).stat()
        if (current.st_size,current.st_mtime_ns) != (row["size"],row["mtime_ns"]):
            source_error = "Source changed since inventory; rescan before using this record."
    except OSError as exc:
        source_error = f"Source unavailable: {type(exc).__name__}: {exc}"
    stages["source"] = {"status":"error" if source_error else "complete",
                        "error":source_error,"signature":None,"elapsed_s":None}
    review["applicable"] = bool(review_row) and not source_error
    technical_complete = all(s["status"] in {"complete","not_applicable"} for s in stages.values())
    scope = "full_video_and_audio" if results["probe"].get("has_video",True) else "full_audio"
    decision = review["decision"]
    if source_error: label = "INCOMPLETE"
    elif decision == "CONFIRMED_EXPLICIT": label = "RED_CONFIRMED"
    elif decision == "APPROVED" and review.get("scope") == scope and technical_complete:
        label = "GREEN_REVIEWED"
    elif not technical_complete: label = "INCOMPLETE"
    elif results["visual"].get("findings"): label = "ORANGE_REVIEW"
    else: label = "UNVERIFIED_NO_FLAG"
    return {"schema_version":SCHEMA,"asset_id":row["asset_id"],"path":row["path"],
      "batch":row["batch"],"status":label,"playback_eligible":label == "GREEN_REVIEWED",
      "policy_version":cfg["policy_version"],"review":review,"stages":stages,
      "source_integrity":{"status":"changed_or_unavailable" if source_error else "unchanged_stat",
                          "check":"size_and_mtime","error":source_error},
      "analysis":results,"lyrics_status":"human_reviewed" if label=="GREEN_REVIEWED" else "not_automatically_assessed"}

def safe_cell(value):
    if value is None: return ""
    if isinstance(value,(bool,int,float)): return value
    value = str(value)
    return "'"+value if value.lstrip().startswith(("=","+","-","@")) else value

def export(db, cfg, sigs):
    out = Path(cfg["output_folder"])
    rows = db.execute("SELECT * FROM assets WHERE active=1 ORDER BY ordinal").fetchall()
    headers = ["batch","asset_id","filename","status","playback_eligible","estimated_bpm",
               "genre_suggestions","mood_suggestions","findings_count","findings_json",
               "visual_status","music_status","reviewer","error"]
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.cell import WriteOnlyCell
    book = Workbook(write_only=True); sheet = book.create_sheet("Unified review")
    sheet.freeze_panes = "D2"
    from openpyxl.utils import get_column_letter
    for idx,width in enumerate([10,35,45,26,18,18,38,38,16,65,18,18,24,65],1):
        sheet.column_dimensions[get_column_letter(idx)].width = width
    header_cells = []
    for h in headers:
        c=WriteOnlyCell(sheet,value=h); c.font=Font(name="Aptos",size=12,bold=True,color="FFFFFF")
        c.fill=PatternFill("solid",fgColor="243E60"); header_cells.append(c)
    sheet.append(header_cells)
    json_tmp=out/"catalog.jsonl.tmp"; csv_tmp=out/"unified_review.csv.tmp"
    counts={}; review_headers=["asset_id","decision","reviewer","scope","reason","policy_version"]
    template_tmp=out/"review_template.csv.tmp"
    with json_tmp.open("w",encoding="utf-8") as jf, csv_tmp.open("w",encoding="utf-8-sig",newline="") as cf, template_tmp.open("w",encoding="utf-8-sig",newline="") as rf:
        writer=csv.writer(cf); writer.writerow(headers)
        reviews=csv.writer(rf); reviews.writerow(review_headers)
        seen=set()
        for row in rows:
            record=make_record(db,row,cfg,sigs); jf.write(dumps(record)+"\n")
            music=record["analysis"]["music"]; visual=record["analysis"]["visual"]
            suggestions=music.get("suggestions",{})
            labels=lambda group:", ".join(str(x.get("label",x.get("id",""))) for x in suggestions.get(group,[]))
            findings=visual.get("findings",[])
            values=[row["batch"],row["asset_id"],Path(row["path"]).name,record["status"],record["playback_eligible"],
              music.get("measurements",{}).get("estimated_bpm"),labels("genres"),labels("moods"),len(findings),
              dumps(findings)[:30000],record["stages"]["visual"]["status"],record["stages"]["music"]["status"],
              record["review"].get("reviewer",""),"; ".join(s["error"] for s in record["stages"].values() if s["error"])]
            values=[safe_cell(v) for v in values]; writer.writerow(values)
            fill={"RED_CONFIRMED":"F6C4C4","ORANGE_REVIEW":"FFE2A6","GREEN_REVIEWED":"DCF0DC"}.get(record["status"],"ECEFF3")
            cells=[]
            for v in values:
                c=WriteOnlyCell(sheet,value=v); c.fill=PatternFill("solid",fgColor=fill)
                c.font=Font(name="Aptos",size=12); cells.append(c)
            sheet.append(cells); counts[record["status"]]=counts.get(record["status"],0)+1
            if row["asset_id"] not in seen:
                reviews.writerow([row["asset_id"],"PENDING","","partial","",cfg["policy_version"]]); seen.add(row["asset_id"])
    sheet.auto_filter.ref=f"A1:N{len(rows)+1}"
    book.save(out/"unified_review.tmp.xlsx")
    for temp,final in [(json_tmp,out/"catalog.jsonl"),(csv_tmp,out/"unified_review.csv"),
                       (template_tmp,out/"review_template.csv"),(out/"unified_review.tmp.xlsx",out/"unified_review.xlsx")]:
        temp.replace(final)
    (out/"summary.json").write_text(dumps({"generated_at":now(),"counts":counts,
        "active_paths":len(rows),"unique_media":len(seen),"schema":SCHEMA}),encoding="utf-8")
    print(dumps({"report":str(out/"unified_review.xlsx"),"counts":counts}),flush=True)

def load_config(path):
    cfg=json.loads(Path(path).read_text(encoding="utf-8-sig"))
    for key in ("output_folder","temp_folder","source_folder","taxonomy_file"):
        p=Path(cfg[key]); cfg[key]=str((Path(path).resolve().parent/p).resolve()) if not p.is_absolute() else str(p)
    for group,key in [(cfg["visual"]["nudenet"],"model_path"),
                      (cfg["visual"]["violence"],"model_dir"),(cfg["music"],"clap_model_path")]:
        p=Path(group[key]); group[key]=str((Path(path).resolve().parent/p).resolve()) if not p.is_absolute() else str(p)
    if cfg.get("inventory_manifest"):
        p=Path(cfg["inventory_manifest"])
        cfg["inventory_manifest"]=str((Path(path).resolve().parent/p).resolve()) if not p.is_absolute() else str(p)
    if cfg["batch_size"]<1 or cfg["max_attempts"]<1: raise ValueError("Invalid batch or retry limit.")
    worker_settings(cfg)
    return cfg

def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config",default=str(BASE/"config.json"))
    ap.add_argument("--batch",type=int); ap.add_argument("--limit",type=int)
    for option in ("scan-only","check","export-only","verify-hashes","retry-errors"):
        ap.add_argument("--"+option,action="store_true")
    ap.add_argument("--import-reviews")
    args=ap.parse_args(argv)
    if args.limit is not None and args.limit<1: ap.error("--limit must be positive")
    if args.batch is not None and args.batch<1: ap.error("--batch must be positive")
    cfg=load_config(args.config); out=Path(cfg["output_folder"])
    out.mkdir(parents=True,exist_ok=True); Path(cfg["temp_folder"]).mkdir(parents=True,exist_ok=True)
    taxonomy=json.loads(Path(cfg["taxonomy_file"]).read_text(encoding="utf-8"))
    with single_worker(out/"worker.lock"), contextlib.closing(connect(out/"progress.sqlite3")) as db:
        if args.verify_hashes or (not args.export_only and not args.import_reviews):
            print(f"Inventory: {scan(db,cfg,args.verify_hashes)} media files",flush=True)
        sigs=signatures(cfg,taxonomy)
        if args.import_reviews:
            print(f"Imported {import_reviews(db,args.import_reviews,cfg['policy_version'])} reviews")
        elif not args.scan_only and not args.export_only:
            command([cfg["ffmpeg"],"-version"],30); command([cfg["ffprobe"],"-version"],30)
            print("Loading local models once. No downloads during the batch.",flush=True)
            visual,music,model_errors=initialize_analyzers(cfg,taxonomy)
            for message in model_errors:
                print(message,flush=True)
            if args.check:
                if model_errors:
                    raise RuntimeError("Preflight failed: " + "; ".join(model_errors))
                print("Preflight passed. Run a representative pilot before all batches."); return 0
            query="SELECT * FROM assets WHERE active=1"; params=[]
            if args.batch is not None: query+=" AND batch=?"; params.append(args.batch)
            query+=" ORDER BY ordinal"
            processed=0; seen=set(); failures=0
            worker_index,worker_count=worker_settings(cfg)
            for row in db.execute(query,params).fetchall():
                if int(row["asset_id"],16)%worker_count!=worker_index: continue
                if row["asset_id"] in seen: continue
                seen.add(row["asset_id"])
                old=[cached(db,row["asset_id"],s,g) for s,g in sigs.items()]
                if all(x and x["status"] in {"complete","not_applicable"} for x in old): continue
                try:
                    process_asset(db,row,cfg,sigs,visual,music,args.retry_errors)
                    results=[cached(db,row["asset_id"],s,g) for s,g in sigs.items()]
                    if not all(r and r["status"] in {"complete","not_applicable"} for r in results):
                        failures += 1
                except Exception as exc:
                    failures += 1
                    with (out/"batch_errors.log").open("a",encoding="utf-8") as log:
                        log.write(f"{now()} {row['path']} {exc}\n")
                    print(f"File error: {Path(row['path']).name}: {exc}",flush=True)
                processed+=1
                print(f"Saved {processed} | batch {row['batch']} | {Path(row['path']).name}",flush=True)
                if args.limit is not None and processed>=args.limit: break
        export(db,cfg,sigs)
    return 2 if locals().get("failures", 0) else 0

if __name__=="__main__":
    try: raise SystemExit(main())
    except KeyboardInterrupt: print("Stopped. Completed stages are saved; rerun to resume."); raise SystemExit(130)
    except Exception as exc: print(f"ERROR: {exc}",file=sys.stderr); raise SystemExit(1)
