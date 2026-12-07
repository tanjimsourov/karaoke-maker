import os
import shutil
import threading
import datetime as dt
from pathlib import Path
from celery import Celery
from cloud.settings import Settings, broker_url
from cloud.database import connect, Job, PendingCleanup, utcnow
from sqlalchemy import select, delete, update
from cloud.storage import Storage
from cloud.jobs import claim, renew, transition, fail, recoverable

app = Celery('karaoke', broker=broker_url())
app.conf.update(task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1,
                task_ignore_result=True, broker_connection_retry_on_startup=True,
                broker_transport_options={'visibility_timeout': 86400},
                beat_schedule={'recover-jobs': {'task': 'cloud.dispatch', 'schedule': 60.0}},
                task_routes={'cloud.gpu': {'queue': 'gpu'}, 'cloud.cpu': {'queue': 'cpu'},
                             'cloud.dispatch': {'queue': 'control'}})


def enqueue(job_id, stage):
    app.send_task('cloud.' + stage, args=[job_id], queue=stage)


@app.task(name='cloud.dispatch')
def dispatch():
    settings = Settings.load()
    _, Session = connect(settings.database)
    # Drain published checkpoints even when broker submission is unavailable.
    cleanup_checkpoints(Session, Storage(settings))
    for job_id, stage in recoverable(Session):
        enqueue(job_id, stage)


def cleanup_checkpoints(Session, store, job_id=None):
    # Publication and this outbox are committed together. Object deletion is
    # idempotent, so overlapping dispatchers are safe and outages are retryable.
    with Session() as session:
        query = select(PendingCleanup).where(PendingCleanup.next_attempt <= utcnow()).order_by(
            PendingCleanup.next_attempt).limit(20)
        if job_id is not None:
            query = select(PendingCleanup).where(PendingCleanup.job_id == job_id)
        pending = [(row.job_id, row.object_key, row.attempts) for row in session.scalars(query)]
    for identity, object_key, attempts in pending:
        try:
            store.client.delete_object(Bucket=store.bucket, Key=object_key)
        except Exception:
            with Session.begin() as session:
                session.execute(update(PendingCleanup).where(
                    PendingCleanup.job_id == identity, PendingCleanup.object_key == object_key).values(
                        attempts=attempts + 1,
                        next_attempt=utcnow() + dt.timedelta(seconds=min(3600, 60 * 2 ** min(attempts, 6)))))
            continue
        with Session.begin() as session:
            session.execute(delete(PendingCleanup).where(
                PendingCleanup.job_id == identity, PendingCleanup.object_key == object_key))


def process(job_id, stage):
    from cloud.engine import infer, publish, restore, checkpoint, cleanup
    settings = Settings.load()
    _, Session = connect(settings.database)
    token = claim(Session, job_id, stage)
    if not token:
        return
    stop, lost = threading.Event(), threading.Event()
    def heartbeat():
        while not stop.wait(30):
            try:
                if not renew(Session, job_id, token):
                    lost.set(); return
            except Exception:
                lost.set(); return
    thread = threading.Thread(target=heartbeat, daemon=True); thread.start()
    # Every claim owns its scratch directory, including overlapping expired claims.
    root = Path(settings.scratch).resolve() / (job_id + token)
    cleaned = False
    try:
        store = Storage(settings, attempt=token)
        with Session() as session:
            row = session.get(Job, job_id)
            request, previous = dict(row.request), row.checkpoint
            created = row.created
        if stage == 'gpu':
            cleanup(root, Path(settings.scratch))
            infer(root, request, store)
            asset = checkpoint(root, store, f'checkpoints/{request["tenant_id"]}/{job_id}.tar')
            if lost.is_set():
                raise RuntimeError('Lost lease')
            cleanup(root, Path(settings.scratch))
            cleaned = True
            transition(Session, job_id, token, checkpoint=asset)
            enqueue(job_id, 'cpu')
        else:
            if not previous:
                raise ValueError('Missing GPU checkpoint')
            cleanup(root, Path(settings.scratch))
            restore(root, store, previous)
            manifest = publish(root, job_id, request, store)
            from cloud.api import aware
            from cloud.database import utcnow
            manifest['metrics']['job_latency_seconds'] = (utcnow()-aware(created)).total_seconds()
            if lost.is_set():
                raise RuntimeError('Lost lease')
            transition(Session, job_id, token, manifest=manifest)
            # Checkpoints are transient; source and published assets stay private/persistent.
            cleanup_checkpoints(Session, store, job_id)
    except Exception as exc:
        # Do not leak FTP/S3 credentials or command URLs in persisted errors.
        fail(Session, job_id, token, type(exc).__name__ + ': processing stage failed; inspect worker console')
        raise
    finally:
        stop.set(); thread.join(timeout=5)
        if not cleaned:
            cleanup(root, Path(settings.scratch))


@app.task(name='cloud.gpu')
def gpu(job_id):
    process(job_id, 'gpu')


@app.task(name='cloud.cpu')
def cpu(job_id):
    process(job_id, 'cpu')
