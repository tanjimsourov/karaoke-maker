"""Karaoke GPU status API: live batch + utilization metrics for the React page."""
import json
import os
import re
import subprocess
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

app = FastAPI()
LOG = Path(os.environ.get('KARAOKE_LOG', '/workspace/deploy/logs/batch-run.log'))
CFG = Path(os.environ.get('KARAOKE_CFG', '/workspace/pro/config/ftp-gpu.h100.json'))
FOLDERS = Path(os.environ.get('KARAOKE_FOLDERS', '/workspace/deploy/logs/folders.json'))
TARGET = 96.0
START = time.time()

# Baseline upload count at app start (done-since-start = delta)
def _upload_count():
    try:
        return LOG.read_text(encoding='utf-8', errors='replace').count('[UPLOAD] ')
    except OSError:
        return 0

BASELINE = _upload_count()

@app.get('/api/status')
def status():
    cfg = {}
    try:
        cfg = json.loads(CFG.read_text(encoding='utf-8'))
    except Exception:
        pass
    lines = []
    try:
        lines = LOG.read_text(encoding='utf-8', errors='replace').splitlines()[-400:]
    except OSError:
        pass
    # Current folders from recent [INPUT]/[UPLOAD] lines
    folders = set()
    in_flight_recent = []
    for ln in lines:
        m = re.search(r'\[(?:INPUT|UPLOAD|DOWNLOAD|CONVERT)\]\s*(/.+?\.mp4)', ln)
        if m:
            folders.add(str(Path(m.group(1)).parent))
    # Songs in flight: count live karaoke.py processes via host /proc
    inflight = 0
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            cmd = Path(f'/proc/{pid}/cmdline').read_bytes().decode('utf-8', 'replace')
        except OSError:
            continue
        if 'karaoke.py' in cmd and 'run' in cmd:
            inflight += 1
    # CPU busy % (5s delta over host /proc/stat)
    def cpu_read():
        parts = Path('/proc/stat').read_text().splitlines()[0].split()[1:]
        parts = [int(x) for x in parts[:8]]
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        return sum(parts), idle
    t1, i1 = cpu_read()
    time.sleep(2.0)
    t2, i2 = cpu_read()
    cpu_pct = max(0.0, min(100.0, (1 - (i2 - i1) / max(1, t2 - t1)) * 100))
    # GPU
    gpu_pct = vram_used = vram_total = 0.0
    try:
        out = subprocess.run(['nvidia-smi', '--query-gpu=utilization.gpu,memory.used,memory.total',
                              '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=15)
        vals = [x.strip() for x in out.stdout.splitlines()[0].split(',')]
        gpu_pct, vram_used, vram_total = float(vals[0]), float(vals[1]) / 1024, float(vals[2]) / 1024
    except Exception:
        pass
    # RAM from host
    ram_total = ram_avail = 0.0
    try:
        mi = Path('/proc/meminfo').read_text()
        ram_total = int(re.search(r'MemTotal:\s+(\d+)', mi).group(1)) / 1048576
        ram_avail = int(re.search(r'MemAvailable:\s+(\d+)', mi).group(1)) / 1048576
    except Exception:
        pass
    uploads_now = _upload_count()
    done_since_start = max(0, uploads_now - BASELINE)
    folders_list = []
    try:
        folders_list = json.loads(FOLDERS.read_text(encoding='utf-8'))
    except Exception:
        pass
    recent = [l for l in lines if l.startswith('[')][-25:]
    return JSONResponse({
        'updated': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'config_folder': cfg.get('input_folder', ''),
        'folders_planned': folders_list,
        'folders_active': sorted(folders),
        'workers': cfg.get('workers'),
        'gpu_slots': cfg.get('gpu_slots'),
        'songs_in_flight': inflight,
        'uploads_total': uploads_now,
        'done_since_monitor_start': done_since_start,
        'monitor_uptime_s': round(time.time() - START, 0),
        'cpu_pct': round(cpu_pct, 1),
        'gpu_pct': gpu_pct,
        'vram_used_gb': round(vram_used, 1),
        'vram_total_gb': round(vram_total, 1),
        'ram_used_gb': round(ram_total - ram_avail, 1),
        'ram_total_gb': round(ram_total, 1),
        'target_pct': TARGET,
        'recent': recent,
    })

@app.get('/status', response_class=HTMLResponse)
@app.get('/', response_class=HTMLResponse)
def page():
    return HTML_PAGE

HTML_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Karaoke GPU Live Status</title>
<script crossorigin src="https://unpkg.com/react@18/umd/react.production.min.js"></script>
<script crossorigin src="https://unpkg.com/react-dom@18/umd/react-dom.production.min.js"></script>
<script src="https://unpkg.com/@babel/standalone/babel.min.js"></script>
<style>
body{margin:0;background:#0b1020;color:#e8ecf7;font-family:Segoe UI,Arial,sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:18px}
h1{font-size:20px;margin:0 0 4px}.sub{color:#8b93ab;font-size:12px;margin-bottom:16px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
.card{background:#141b33;border:1px solid #232c4d;border-radius:10px;padding:14px}
.card h2{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:#8b93ab;margin:0 0 8px}
.big{font-size:30px;font-weight:700}
.bar{height:8px;background:#0b1020;border-radius:4px;margin-top:8px;overflow:hidden}
.fill{height:100%;border-radius:4px;background:linear-gradient(90deg,#3b82f6,#22d3ee)}
.fill.hit{background:linear-gradient(90deg,#22c55e,#84cc16)}
.fill.warn{background:linear-gradient(90deg,#f59e0b,#f97316)}
.target{color:#8b93ab;font-size:11px;margin-top:4px}
.folders{font-size:13px;line-height:1.55;word-break:break-all;color:#c7cfe6}
pre{background:#0b1020;border:1px solid #232c4d;border-radius:8px;padding:10px;font-size:11px;
overflow:auto;max-height:260px;white-space:pre-wrap;color:#9fb0d8}
.pill{display:inline-block;background:#1c2748;border:1px solid #2c3a66;border-radius:999px;
padding:2px 10px;font-size:11px;margin:2px 4px 2px 0;color:#9fe8c7}
.pill.live{border-color:#22c55e;color:#86efac}
</style></head><body><div id="root"></div>
<script type="text/babel">
const {useState,useEffect} = React;
function Bar({label,val,target}){
  const cls = val>=target-1?'hit':(val>=target-20?'':'warn');
  return <div className="card"><h2>{label}</h2>
    <div className="big">{val}%</div>
    <div className="bar"><div className={`fill ${cls}`} style={{width:Math.min(100,val)+'%'}}/></div>
    <div className="target">target {target}%</div></div>;
}
function App(){
  const [s,setS]=useState(null);
  useEffect(()=>{const t=setInterval(async()=>{
    try{const r=await fetch('/api/status');setS(await r.json());}catch(e){}
  },2000);return()=>clearInterval(t)},[]);
  if(!s)return <div className="wrap"><h1>Karaoke GPU Live Status</h1>
    <div className="sub">connecting...</div></div>;
  return (<div className="wrap">
    <h1>Karaoke GPU Live Status &mdash; RTX 5080</h1>
    <div className="sub">updated {s.updated} · monitor up {Math.round(s.monitor_uptime_s/60)} min</div>
    <div className="grid">
      <div className="card"><h2>Songs done (since monitor start)</h2><div className="big">{s.done_since_monitor_start}</div>
        <div className="target">{s.uploads_total} total uploads</div></div>
      <div className="card"><h2>Songs in flight</h2><div className="big">{s.songs_in_flight}</div>
        <div className="target">workers {s.workers} · gpu_slots {s.gpu_slots}</div></div>
      <Bar label="GPU utilization" val={s.gpu_pct} target={s.target_pct}/>
      <Bar label="CPU utilization" val={s.cpu_pct} target={s.target_pct}/>
      <div className="card"><h2>VRAM</h2><div className="big">{s.vram_used_gb} <span style={{fontSize:'14px',color:'#8b93ab'}}>/ {s.vram_total_gb} GB</span></div>
        <div className="bar"><div className="fill" style={{width:(s.vram_used_gb/Math.max(1,s.vram_total_gb)*100)+'%'}}/></div>
        <div className="target">target 15.3 GB in use</div></div>
      <div className="card"><h2>RAM</h2><div className="big">{s.ram_used_gb} <span style={{fontSize:'14px',color:'#8b93ab'}}>/ {s.ram_total_gb} GB</span></div>
        <div className="bar"><div className="fill" style={{width:(s.ram_used_gb/Math.max(1,s.ram_total_gb)*100)+'%'}}/></div>
        <div className="target">avail {s.ram_total_gb - s.ram_used_gb} GB</div></div>
    </div>
    <div className="grid" style={{marginTop:12}}>
      <div className="card"><h2>FTP folders active</h2>
        {s.folders_active.length? s.folders_active.map(f=><span key={f} className="pill live">{f}</span>)
          : <span className="pill">no active folder yet</span>}
        <h2 style={{marginTop:10}}>Config folder</h2>
        <div className="folders">{s.config_folder||'-'}</div></div>
      <div className="card"><h2>Planned folders ({s.folders_planned.length})</h2>
        <div className="folders">{s.folders_planned.slice(0,30).join(' · ')||'enumerating...'}</div></div>
    </div>
    <div className="card" style={{marginTop:12}}><h2>Batch log tail</h2>
      <pre>{(s.recent||[]).join('\\n')}</pre></div>
  </div>);
}
ReactDOM.createRoot(document.getElementById('root')).render(<App/>);
</script></body></html>"""
