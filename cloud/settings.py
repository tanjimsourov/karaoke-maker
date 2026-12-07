import os
from dataclasses import dataclass
from urllib.parse import quote


def database_url():
    explicit = os.environ.get('CLOUD_DATABASE_URL')
    if explicit:
        return explicit
    password = quote(os.environ['POSTGRES_PASSWORD'], safe='')
    return f'postgresql+psycopg://karaoke:{password}@database/karaoke'


def broker_url():
    explicit = os.environ.get('CLOUD_BROKER_URL')
    if explicit:
        return explicit
    password = os.environ.get('REDIS_PASSWORD')
    if password is not None:
        return 'redis://:' + quote(password, safe='') + '@redis:6379/0'
    return 'redis://redis:6379/0'


def env_bool(name, default=False):
    value = os.environ.get(name, str(default)).strip().lower()
    if value not in ('true', 'false', '1', '0'):
        raise ValueError(f'{name} must be true or false')
    return value in ('true', '1')


@dataclass(frozen=True)
class Settings:
    database: str
    broker: str
    jwt_secret: str
    admin_secret: str
    bucket: str
    endpoint: str | None
    region: str
    scratch: str
    player_enabled: bool = True

    @classmethod
    def load(cls):
        jwt = os.environ.get('CLOUD_JWT_SECRET', '')
        admin = os.environ.get('CLOUD_ADMIN_SECRET', '')
        if min(len(jwt), len(admin)) < 32 or jwt == admin:
            raise ValueError('Set distinct random CLOUD_JWT_SECRET and CLOUD_ADMIN_SECRET (32+ characters)')
        return cls(database_url(), broker_url(),
                   jwt, admin, os.environ['CLOUD_BUCKET'], os.environ.get('CLOUD_S3_ENDPOINT') or None,
                   os.environ.get('AWS_DEFAULT_REGION', 'eu-central-1'), os.environ.get('CLOUD_SCRATCH', '/scratch'), env_bool('CLOUD_PLAYER_ENABLED', True))
