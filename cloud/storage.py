"""Private S3 assets. Never treat multipart ETags as SHA256 checksums."""
import hashlib
import re
from pathlib import Path, PurePosixPath
import boto3
from botocore.config import Config


def key(value):
    if not value or value.startswith('/') or '\\' in value or any(x in ('..', '.') for x in value.split('/')):
        raise ValueError('Invalid object key')
    if any(ord(c) < 32 for c in value):
        raise ValueError('Invalid object key')
    return str(PurePosixPath(value))


def sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class Storage:
    def __init__(self, settings, *, attempt=None):
        if attempt is not None and not re.fullmatch(r'[0-9a-f]{32}', attempt):
            raise ValueError('Invalid storage attempt token')
        self.attempt = attempt
        self.bucket = settings.bucket
        self.client = boto3.client('s3', endpoint_url=settings.endpoint, region_name=settings.region,
            config=Config(signature_version='s3v4', connect_timeout=15, read_timeout=120,
                          retries={'mode':'standard','total_max_attempts':3}))

    def upload(self, path, name, content_type='application/octet-stream'):
        name = key(name)
        # A lost lease may still have an upload in flight. Its writes must never
        # replace assets referenced by the winning worker's committed manifest.
        attempt = getattr(self, 'attempt', None)
        if attempt:
            name = f'attempts/{attempt}/{name}'
        checksum = sha256(path)
        self.client.upload_file(str(path), self.bucket, name,
                                ExtraArgs={'Metadata': {'sha256': checksum}, 'ContentType': content_type})
        # Read the stored bytes back: metadata alone is not an integrity check.
        stream = self.client.get_object(Bucket=self.bucket, Key=name)['Body']
        try:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b''):
                digest.update(chunk)
            if digest.hexdigest() != checksum:
                raise ValueError('Uploaded object checksum mismatch')
        finally:
            stream.close()
        return {'key': name, 'sha256': checksum, 'bytes': Path(path).stat().st_size}

    def download(self, name, destination, expected):
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + '.part')
        try:
            self.client.download_file(self.bucket, key(name), str(partial))
            if sha256(partial) != expected:
                raise ValueError('Downloaded object checksum mismatch')
            partial.replace(destination)
        finally:
            partial.unlink(missing_ok=True)

    def signed(self, name, seconds=900):
        return self.client.generate_presigned_url('get_object', Params={'Bucket': self.bucket, 'Key': key(name)},
                                                 ExpiresIn=seconds)
