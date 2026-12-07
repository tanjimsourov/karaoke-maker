"""Karaoke conversion API server (FastAPI)."""
import json
import os
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from process_job import JOBS, save_jobs, process_job

API_DIR = Path(__file__).resolve().parent
JOBS_FILE = API_DIR / 'jobs.json'

app = FastAPI(title='Karaoke API', version='1.0.0')


class ConvertRequest(BaseModel):
    input_folder: str
    output_folder: str
    source_files: list[str] | None = None


@app.post('/convert')
def convert(req: ConvertRequest):
    job_id = str(uuid.uuid4())
    source_files = req.source_files or []
    JOBS[job_id] = {
        'job_id': job_id,
        'status': 'queued',
        'progress': 0.0,
        'input_folder': req.input_folder,
        'output_folder': req.output_folder,
        'source_files': source_files,
        'completed_songs': [],
        'failed_songs': [],
        'created_at': time.time(),
    }
    save_jobs(JOBS)
    thread = threading.Thread(
        target=process_job,
        args=(job_id, req.input_folder, req.output_folder, source_files),
        daemon=True,
    )
    thread.start()
    return {'job_id': job_id, 'status': 'queued', 'song_count': len(source_files)}


@app.get('/status/{job_id}')
def status(job_id: str):
    if job_id not in JOBS:
        raise HTTPException(status_code=404, detail='Job not found')
    return JOBS[job_id]


@app.get('/status')
def all_status():
    return list(JOBS.values())


@app.get('/download/{job_id}/{song_name}')
def download(job_id: str, song_name: str):
    if job_id not in JOBS:
        raise HTTPException(status_code=404, detail='Job not found')
    job = JOBS[job_id]
    for entry in job.get('completed_songs', []):
        if entry['song'] == song_name:
            return {'download_url': entry['output'], 'song': song_name}
    raise HTTPException(status_code=404, detail='Song not found or not completed')


@app.get('/')
def root():
    return {
        'service': 'karaoke-api',
        'endpoints': [
            'POST /convert',
            'GET /status/{job_id}',
            'GET /status',
            'GET /download/{job_id}/{song_name}',
        ],
    }
