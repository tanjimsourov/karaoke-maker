"""Wait for one verified FTP export; download only, without local conversion."""
import argparse
import ftplib
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import time
import winreg


def credentials(site):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                       'Software\\Martin Prikryl\\WinSCP 2\\Sessions\\' + site) as key:
        values = {n: winreg.QueryValueEx(key, n)[0]
                  for n in ('Password', 'UserName', 'HostName', 'PortNumber')}
    data = [(~(v ^ 0xA3)) & 255 for v in bytes.fromhex(values['Password'])]
    flag = data[0]
    i = 2 if flag == 255 else 0
    length = data[i]
    i += 1
    skip = data[i]
    i += 1 + skip
    password = bytes(data[i:i + length]).decode('utf-8')
    if flag == 255:
        prefix = values['UserName'] + values['HostName']
        if not password.startswith(prefix):
            raise ValueError('Unsupported saved credential format')
        password = password[len(prefix):]
    return values, password


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--site', default='ftpAIApi@185.183.33.18')
    parser.add_argument('--hours', type=float, default=6)
    args = parser.parse_args()
    destination = args.destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    folder = str(PurePosixPath(args.source).parent / 'karaoke')
    identity = hashlib.sha256(args.source.encode()).hexdigest()[:24]
    receipt_path = folder + '/.karaoke-status/' + identity + '.json'
    status = destination / 'download-status.json'
    def record(state, **extra):
        status.write_text(json.dumps(dict(status=state, updated=time.time(), **extra),
                                     ensure_ascii=False, indent=2), encoding='utf-8')
    settings, password = credentials(args.site)
    deadline = time.monotonic() + args.hours * 3600
    record('waiting_for_completed_export')
    while time.monotonic() < deadline:
        try:
            with ftplib.FTP(encoding='latin-1') as ftp:
                ftp.connect(settings['HostName'], int(settings['PortNumber']), timeout=60)
                ftp.login(settings['UserName'], password)
                buf = io.BytesIO()
                ftp.retrbinary('RETR ' + receipt_path, buf.write)
                receipt = json.loads(buf.getvalue())
                remote = PurePosixPath(receipt['output'])
                if receipt['source'] != args.source or str(remote.parent) != folder:
                    raise ValueError('Unexpected export identity')
                if remote.suffix.lower() != '.mp4' or any(c in remote.name for c in '\\:\r\n'):
                    raise ValueError('Unsafe output filename')
                target = destination / remote.name
                if target.exists():
                    if hashlib.file_digest(target.open('rb'), 'sha256').hexdigest() == receipt['sha256']:
                        record('downloaded_verified', path=str(target)); return
                    raise FileExistsError('Existing output has different checksum')
                partial = target.with_suffix('.mp4.part')
                record('downloading', path=str(target))
                with partial.open('wb') as stream:
                    ftp.retrbinary('RETR ' + str(remote), stream.write)
                with partial.open('rb') as stream:
                    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                if partial.stat().st_size != receipt['bytes'] or digest != receipt['sha256']:
                    raise ValueError('Downloaded MP4 failed integrity check')
                partial.rename(target)
                record('downloaded_verified', path=str(target), sha256=digest, bytes=receipt['bytes'])
                return
        except ftplib.error_perm as error:
            if not str(error).startswith('550'):
                record('failed', reason='FTP permission/authentication error'); raise
        except (OSError, EOFError, ftplib.error_temp):
            record('waiting_retry')
        time.sleep(30)
    record('timed_out_without_completed_export')


if __name__ == '__main__':
    main()
