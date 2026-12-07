"""Database leases prevent duplicate deliveries during broker redelivery/restarts."""
import datetime as dt
import uuid
from sqlalchemy import select, update, or_
from cloud.database import Job, Track, PendingCleanup, utcnow

LEASE_SECONDS = 180


def claim(Session, job_id, stage):
    token = uuid.uuid4().hex
    now = utcnow()
    with Session.begin() as session:
        result = session.execute(update(Job).where(Job.id == job_id, Job.stage == stage,
            Job.status.in_(['queued', 'running']), Job.attempts < 3,
            or_(Job.lease_until.is_(None), Job.lease_until < now)).values(
                status='running', lease_token=token, lease_until=now + dt.timedelta(seconds=LEASE_SECONDS),
                attempts=Job.attempts + 1, updated=now))
        return token if result.rowcount == 1 else None


def renew(Session, job_id, token):
    now = utcnow()
    with Session.begin() as session:
        result = session.execute(update(Job).where(Job.id == job_id, Job.lease_token == token,
            Job.status == 'running', Job.lease_until > now).values(
                lease_until=now + dt.timedelta(seconds=LEASE_SECONDS), updated=now))
        return result.rowcount == 1


def transition(Session, job_id, token, checkpoint=None, manifest=None):
    with Session.begin() as session:
        row = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
        expires = row.lease_until if row else None
        # SQLite returns naive UTC dates; PostgreSQL preserves their timezone.
        if expires is not None and expires.tzinfo is None:
            expires = expires.replace(tzinfo=dt.timezone.utc)
        if (not row or row.lease_token != token or row.status != 'running'
                or expires is None or expires <= utcnow()):
            raise RuntimeError('Job lease lost; refusing publication')
        row.updated = utcnow()
        row.lease_until = row.lease_token = None
        if checkpoint is not None:
            row.checkpoint = checkpoint
            row.stage, row.status, row.attempts = 'cpu', 'queued', 0
        else:
            if manifest is None:
                raise ValueError('Publication requires a manifest')
            session.merge(Track(id=row.id, tenant=row.tenant, title=row.request['title'], artist=row.request['artist'],
                                language=manifest['language'], bpm=manifest.get('bpm'),isrc=manifest.get('isrc'),manifest=manifest))
            row.result = {'track_id': row.id, 'assets': manifest['assets'], 'metrics': manifest['metrics']}
            row.status = 'completed'
            if row.checkpoint:
                session.merge(PendingCleanup(job_id=row.id, object_key=row.checkpoint['key']))
            row.checkpoint = None


def fail(Session, job_id, token, error):
    with Session.begin() as session:
        row = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if row and row.lease_token == token:
            row.error = error[:1000]
            row.status = 'failed' if row.attempts >= 3 else 'queued'
            row.lease_until = row.lease_token = None
            row.updated = utcnow()


def recoverable(Session):
    now = utcnow()
    with Session.begin() as session:
        # A repeatedly killed worker still has a bounded retry count.
        session.execute(update(Job).where(Job.status == 'running', Job.attempts >= 3,
            Job.lease_until < now).values(status='failed', error='Worker lease expired after maximum attempts'))
        return [(r.id, r.stage) for r in session.scalars(select(Job).where(
            Job.status.in_(['queued', 'running']), Job.attempts < 3,
            or_(Job.lease_until.is_(None), Job.lease_until < now)))]
