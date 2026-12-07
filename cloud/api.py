"""Tenant-scoped API. S3 URLs are signed by the storage service, not a dummy CDN HMAC."""
import datetime as dt
import hashlib
import hmac
import json
import uuid
from typing import Literal
import jwt
from fastapi import FastAPI, Depends, HTTPException, Header, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from pathlib import Path
from cloud.database import connect, Endpoint, Job, Track, Event, PendingCleanup, utcnow
from cloud.security import verify_secret, RateLimiter
from cloud.settings import Settings
from cloud.storage import Storage, key


class Auth(BaseModel):
    tenant_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,100}$')
    endpoint_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,100}$')
    api_secret: str = Field(min_length=16, max_length=256)


class Submission(BaseModel):
    tenant_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,100}$')
    source_key: str = Field(max_length=1000)
    source_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    title: str = Field(min_length=1, max_length=300)
    artist: str = Field(min_length=1, max_length=300)
    language: str = Field(default='auto', pattern=r'^(auto|[a-z]{2,3})$')
    source_type: Literal['mp3', 'mp4', 'zoom', 'singking'] = 'mp4'
    delivery: Literal['mp4', 'stream', 'both'] = 'both'
    model: Literal['htdemucs', 'htdemucs_ft'] = 'htdemucs'
    recipe_revision: str = Field(default='1', pattern=r'^[A-Za-z0-9_.-]{1,80}$')
    isrc: str | None = Field(default=None,pattern=r'^[A-Z]{2}[A-Z0-9]{3}[0-9]{7}$')
    beats_per_bar: int | None = Field(default=None,ge=2,le=12)
    first_downbeat_ms: int | None = Field(default=None,ge=0)
    lyrics_key: str | None = None
    lyrics_sha256: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


class Heartbeat(BaseModel):
    event_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,64}$')
    endpoint_id: str = Field(max_length=100)
    track_id: str | None = None
    event_type: Literal['heartbeat', 'track_start', 'track_complete']
    timestamp: dt.datetime


def aware(value):
    return value.replace(tzinfo=dt.timezone.utc) if value.tzinfo is None else value


def create_app(settings=None, storage=None, enqueue=None, limiter=None):
    settings = settings or Settings.load()
    engine, Session = connect(settings.database)
    storage = storage or Storage(settings)
    limiter = limiter or RateLimiter(settings.broker)
    app = FastAPI(title='VoxNova Karaoke Cloud', version='1.0.0')
    bearer = HTTPBearer()
    app.state.Session = Session

    def admin(x_admin_key: str = Header(default=''), authorization: str=Header(default='')):
        if not x_admin_key and authorization.startswith('Bearer '):
            x_admin_key=authorization[7:]
        if not hmac.compare_digest(x_admin_key, settings.admin_secret):
            raise HTTPException(403, 'Administrator credentials required')

    def claims(creds: HTTPAuthorizationCredentials = Depends(bearer)):
        try:
            data = jwt.decode(creds.credentials, settings.jwt_secret, algorithms=['HS256'],
                              audience='karaoke-player', issuer='karaoke-cloud',
                              options={'require': ['exp', 'iat', 'sub', 'tenant', 'aud', 'iss']})
        except jwt.PyJWTError:
            raise HTTPException(401, 'Invalid or expired token')
        with Session() as session:
            endpoint = session.get(Endpoint, (data['tenant'], data['sub']))
            if not endpoint or not endpoint.enabled or (endpoint.expires_at and aware(endpoint.expires_at) <= utcnow()):
                raise HTTPException(403, 'Endpoint license inactive')
        return data

    @app.get('/health')
    def health():
        with Session() as session:
            session.execute(select(func.count()).select_from(Job))
        return {'status': 'ok'}

    @app.get('/metrics', dependencies=[Depends(admin)], response_class=PlainTextResponse)
    def metrics():
        with Session() as session:
            rows = session.execute(select(Job.status, func.count()).group_by(Job.status)).all()
            pending = session.scalar(select(func.count()).select_from(PendingCleanup))
            retrying = session.scalar(select(func.count()).select_from(PendingCleanup).where(PendingCleanup.attempts > 0))
        return ('# TYPE karaoke_jobs gauge\n' + ''.join(f'karaoke_jobs{{status="{status}"}} {count}\n' for status, count in rows)
                + f'# TYPE karaoke_cleanup_pending gauge\nkaraoke_cleanup_pending {pending}\n'
                + f'# TYPE karaoke_cleanup_retrying gauge\nkaraoke_cleanup_retrying {retrying}\n')

    @app.post('/v1/auth/token')
    def token(req: Auth, request: Request):
        try:
            allowed = limiter.allow(request.client.host if request.client else 'unknown')
        except Exception:
            raise HTTPException(503, 'Authentication temporarily unavailable')
        if not allowed:
            raise HTTPException(429, 'Too many login attempts; retry after one minute')
        with Session() as session:
            endpoint = session.get(Endpoint, (req.tenant_id, req.endpoint_id))
            if not endpoint or not verify_secret(req.api_secret, endpoint.secret_hash):
                raise HTTPException(401, 'Invalid credentials')
            if not endpoint.enabled or (endpoint.expires_at and aware(endpoint.expires_at) <= utcnow()):
                raise HTTPException(403, 'Endpoint license inactive')
        now = utcnow()
        value = jwt.encode({'sub': req.endpoint_id, 'tenant': req.tenant_id, 'iat': now,
                            'exp': now + dt.timedelta(hours=1), 'aud': 'karaoke-player', 'iss': 'karaoke-cloud'},
                           settings.jwt_secret, algorithm='HS256')
        return {'access_token': value, 'token_type': 'Bearer', 'expires_in': 3600}

    @app.post('/v1/jobs', status_code=202, dependencies=[Depends(admin)])
    def submit(req: Submission):
        data = req.model_dump()
        for field in ('source_key', 'lyrics_key'):
            if data[field]:
                try:
                    if not key(data[field]).startswith('sources/' + req.tenant_id + '/'):
                        raise ValueError()
                except ValueError:
                    raise HTTPException(422, 'Source assets must be inside sources/<tenant>/')
        if bool(req.lyrics_key) != bool(req.lyrics_sha256):
            raise HTTPException(422, 'Lyrics key and checksum must be supplied together')
        if (req.beats_per_bar is None)!=(req.first_downbeat_ms is None):
            raise HTTPException(422, 'Supply meter and first downbeat together, or omit both')
        identity = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        with Session() as session:
            job = session.scalar(select(Job).where(Job.tenant == req.tenant_id, Job.identity == identity))
            if not job:
                job = Job(id=uuid.uuid4().hex, tenant=req.tenant_id, identity=identity, request=data)
                session.add(job)
                try:
                    session.commit()
                except IntegrityError:
                    session.rollback()
                    job = session.scalar(select(Job).where(Job.tenant == req.tenant_id, Job.identity == identity))
            # DB is authoritative; dispatcher recovers jobs even if broker is offline here.
            if enqueue and job.status == 'queued':
                try:
                    enqueue(job.id, 'gpu')
                except Exception:
                    pass
            return {'job_id': job.id, 'status': job.status}

    @app.get('/v1/jobs/{job_id}')
    def job_status(job_id: str, user=Depends(claims)):
        with Session() as session:
            row = session.get(Job, job_id)
            if not row or row.tenant != user['tenant']:
                raise HTTPException(404, 'Job not found')
            return {'job_id': row.id, 'status': row.status, 'stage': row.stage,
                    'attempts': row.attempts, 'result': row.result}

    @app.get('/v1/admin/jobs/{job_id}', dependencies=[Depends(admin)])
    def admin_job(job_id: str):
        with Session() as session:
            row = session.get(Job, job_id)
            if not row:
                raise HTTPException(404, 'Job not found')
            return {'job_id':row.id, 'status':row.status, 'stage':row.stage, 'attempts':row.attempts,
                    'result':row.result, 'error':row.error}

    @app.get('/v1/catalog/tracks')
    def catalog(q: str = '', language: str | None = None, isrc: str | None=None,
                bpm_min: float | None=Query(None,ge=0,le=500),bpm_max: float | None=Query(None,ge=0,le=500),
                limit: int = Query(25, ge=1, le=100),
                offset: int = Query(0, ge=0), user=Depends(claims)):
        statement = select(Track).where(Track.tenant == user['tenant'])
        if q:
            statement = statement.where(Track.title.icontains(q, autoescape=True) | Track.artist.icontains(q, autoescape=True))
        if language:
            statement = statement.where(Track.language == language)
        if isrc:statement=statement.where(Track.isrc==isrc)
        if bpm_min is not None:statement=statement.where(Track.bpm>=bpm_min)
        if bpm_max is not None:statement=statement.where(Track.bpm<=bpm_max)
        with Session() as session:
            return [{'track_id': t.id, 'title': t.title, 'artist': t.artist, 'language': t.language,
                     'bpm':t.bpm,'isrc':t.isrc}
                    for t in session.scalars(statement.order_by(Track.id).offset(offset).limit(limit))]

    @app.get('/v1/tracks/{track_id}/manifest')
    def manifest(track_id: str, user=Depends(claims)):
        with Session() as session:
            track = session.get(Track, track_id)
            if not track or track.tenant != user['tenant']:
                raise HTTPException(404, 'Track not found')
            data = json.loads(json.dumps(track.manifest))
        for asset in data['assets'].values():
            asset['url'] = storage.signed(asset['key'])
        data['url_expires_in'] = 900
        return data

    @app.post('/v1/telemetry/heartbeat', status_code=202)
    def heartbeat(req: Heartbeat, user=Depends(claims)):
        if req.endpoint_id != user['sub']:
            raise HTTPException(403, 'Endpoint mismatch')
        if req.timestamp.tzinfo is None or abs((req.timestamp - utcnow()).total_seconds()) > 86400:
            raise HTTPException(422, 'Timestamp must include timezone and be within 24 hours')
        event_id = hashlib.sha256((user['tenant'] + ':' + req.event_id).encode()).hexdigest()
        with Session() as session:
            if req.track_id:
                track = session.get(Track, req.track_id)
                if not track or track.tenant != user['tenant']:
                    raise HTTPException(404, 'Track not found')
            if not session.get(Event, event_id):
                session.add(Event(id=event_id, tenant=user['tenant'], endpoint=user['sub'], track=req.track_id,
                                  kind=req.event_type, timestamp=req.timestamp))
                try:
                    session.commit()
                except IntegrityError:
                    session.rollback()
        return {'status': 'accepted'}

    @app.get('/player', include_in_schema=False)
    def player():
        if not settings.player_enabled:
            raise HTTPException(404, 'Player disabled')
        return FileResponse(Path(__file__).with_name('player.html'))

    return app


def application():
    return create_app()
