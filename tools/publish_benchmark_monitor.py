"""Render collected benchmark JSON as a local, automatically refreshed HTML report."""
import argparse
from datetime import datetime, timedelta, timezone
import html
import json
from pathlib import Path
import time


def render(data):
    esc=lambda v:html.escape(str(v))
    keys=[('Verified FTP uploads','uploaded_verified'),('Failed attempts','failed'),
          ('Conversion attempts started','conversion_started'),('Verified skips','skipped_verified'),
          ('Normalized copies preferred','normalized_preferred')]
    rows=''.join(f'<tr><td>{label}</td><td>{esc(data.get(key,0))}</td></tr>' for label,key in keys)
    stages=''.join(f'<tr><td>{esc(k)}</td><td>{len(v)}</td><td>{sum(v)/len(v):.1f}s</td></tr>' for k,v in data.get('stage_seconds',{}).items() if v)
    stamp=datetime.fromtimestamp(data['updated'],timezone(timedelta(hours=6))).strftime('%Y-%m-%d %H:%M:%S Dhaka')
    return f'''<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="30"><title>Karaoke GPU benchmark</title>
<style>body{{font:17px system-ui;max-width:920px;margin:40px auto;padding:0 20px;background:#f3f6fa;color:#183044}}table{{border-collapse:collapse;width:100%;background:white;margin:20px 0}}td,th{{padding:12px;border-bottom:1px solid #dce3eb;text-align:left}}h1{{font-size:28px}}small{{color:#526679}}</style></head>
<body><h1>Karaoke GPU benchmark</h1><small>Updated {stamp}. Refreshes every 30 seconds from the collected snapshot.</small>
<p>Observed queue time: {data.get('elapsed_seconds',0)/60:.1f} minutes. GPU: {esc(data.get('gpu','unavailable'))}</p>
<table>{rows}</table><h2>Completed stage measurements</h2><table><tr><th>Stage</th><th>Count</th><th>Mean wall time</th></tr>{stages}</table>
<p>Stage times can include waiting and overlap; do not sum them. Failed attempts may later be recovered. Only verified FTP publication counts as completion. This benchmark does not certify every lyric or complete vocal removal.</p></body></html>'''


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--watch-seconds',type=int,default=0)
    a=p.parse_args();deadline=time.time()+a.watch_seconds;a.output.parent.mkdir(parents=True,exist_ok=True)
    while True:
        if a.input.exists():
            try:
                data=json.loads(a.input.read_text(encoding='utf-8'));tmp=a.output.with_suffix('.tmp')
                tmp.write_text(render(data),encoding='utf-8');tmp.replace(a.output)
            except (OSError,ValueError):pass
        if time.time()>=deadline:break
        time.sleep(15)

if __name__=='__main__':main()
