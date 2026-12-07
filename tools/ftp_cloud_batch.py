"""Sequential FTP/explicit-FTPS -> existing converter -> FTP batch for GPU hosts."""
import argparse
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import ftplib
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import ssl
import subprocess
import sys
import time
import threading
import random

ROOT = Path(__file__).resolve().parents[1]
_spool_guard = threading.Lock()


def remote_path(value):
    if not value.startswith('/') or any(c in value for c in '\r\n\\') or '..' in value.split('/'):
        raise ValueError('FTP folders must be absolute POSIX paths without traversal')
    return str(PurePosixPath(value))


class Remote:
    def __init__(self, config):
        self.config = config
        self.encoding=config.get('encoding','auto')
        self._encoding='utf-8' if self.encoding=='auto' else self.encoding

    @contextmanager
    def connection(self):
        c = self.config
        ftp = ftplib.FTP_TLS(context=ssl.create_default_context()) if c.get('tls', True) else ftplib.FTP()
        ftp.encoding=self._encoding
        try:
            ftp.connect(c['host'], int(c.get('port', 21)), timeout=120)
            ftp.login(os.environ[c.get('user_env', 'KARAOKE_FTP_USER')],
                      os.environ[c.get('password_env', 'KARAOKE_FTP_PASSWORD')])
            if self.encoding=='auto' and self._encoding=='utf-8':
                try:ftp.sendcmd('OPTS UTF8 ON')
                except ftplib.error_perm:pass
            if c.get('tls', True):
                ftp.prot_p()
            ftp.set_pasv(True)
            ftp.voidcmd('TYPE I')
            yield ftp
        finally:
            ftp.close()

    def retry(self, operation):
        for attempt in range(3):
            try:
                with self.connection() as ftp:
                    return operation(ftp)
            except ftplib.error_perm as exc:
                # IIS reports temporary Windows sharing violations as 550.
                # Retry only that specific condition, never denied/missing files.
                if 'being used by another process' not in str(exc).lower() or attempt == 2:
                    raise
                print('[FTP RETRY] Temporary server file lock', flush=True)
                time.sleep(5 * (attempt + 1))
            except UnicodeDecodeError:
                if self.encoding!='auto' or self._encoding!='utf-8' or attempt==2:raise
                # Older IIS servers emit Windows-1252 directory/control text.
                # Reconnect before retrying so both commands and responses use
                # one consistent encoding; never replace undecodable letters.
                self._encoding='cp1252'
            except (OSError, EOFError, ftplib.Error):
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)

    def list(self, folder):
        def listing(f):
            try:return list(f.mlsd(folder,facts=['type','size','modify']))
            except ftplib.error_perm as exc:
                if not str(exc).startswith(('500','501','502','504')):raise
            # IIS does not advertise MLSD. Classify NLST entries via SIZE/CWD,
            # rather than parsing locale-dependent LIST dates or file names.
            original=f.pwd();rows=[]
            try:
                f.cwd(folder)
                try:names=f.nlst()
                except ftplib.error_perm as exc:
                    if str(exc).startswith('550'):return []
                    raise
                f.voidcmd('TYPE I')  # NLST switches the connection back to ASCII.
                for value in names:
                    name=PurePosixPath(value).name
                    if name in ('','.','..') or any(c in name for c in '\r\n\\'):continue
                    path=folder.rstrip('/')+'/'+name
                    try:
                        size=f.size(path)
                        if size is None:raise ValueError('FTP did not provide file size: '+path)
                    except ftplib.error_perm:
                        f.cwd(path);f.cwd(folder)
                        rows.append((name,{'type':'dir'}));continue
                    try:modified=f.sendcmd('MDTM '+path).split(' ',1)[1]
                    except ftplib.error_perm:modified=''
                    rows.append((name,{'type':'file','size':str(size),'modify':modified}))
                return rows
            finally:f.cwd(original)
        return self.retry(listing)

    def digest(self, path):
        def read(f):
            digest = hashlib.sha256()
            started = last_report = time.monotonic()
            transferred = 0
            deadline = float(self.config.get('verify_timeout_seconds', 900))
            def consume(block):
                nonlocal transferred, last_report
                now = time.monotonic()
                if now - started > deadline:
                    raise TimeoutError('FTP verification exceeded its time limit: ' + path)
                digest.update(block)
                transferred += len(block)
                if now - last_report >= 15:
                    print(f'[FTP VERIFY] {path}: {transferred / 1048576:.1f} MiB', flush=True)
                    last_report = now
            f.retrbinary('RETR ' + path, consume, blocksize=256 * 1024)
            return digest.hexdigest()
        return self.retry(read)

    def facts(self,path):
        """Refresh one source without listing/statting the entire library."""
        def read(f):
            size=f.size(path)
            if size is None:raise ValueError('FTP did not provide source size')
            try:modified=f.sendcmd('MDTM '+path).split(' ',1)[1]
            except ftplib.error_perm:modified=''
            return {'size':str(size),'modify':modified,'type':'file'}
        return self.retry(read)

    def json(self, path):
        def read(f):
            data = io.BytesIO()
            f.retrbinary('RETR ' + path, data.write)
            return json.loads(data.getvalue())
        return self.retry(read)

    def download(self, remote, local, size):
        local.parent.mkdir(parents=True, exist_ok=True)
        part=local.with_suffix('.part')
        checkpoint=local.with_suffix('.download-state.json')
        if part.is_symlink() or checkpoint.is_symlink():raise ValueError('Unsafe partial download')
        facts=self.facts(remote)
        fingerprint={'size':int(facts['size']),'modify':facts.get('modify','')}
        if fingerprint['size']!=size:raise ValueError('FTP source size changed before download')
        expected={'source':remote,'fingerprint':fingerprint}
        try:matching=json.loads(checkpoint.read_text(encoding='utf8'))==expected
        except (OSError,ValueError):matching=False
        if not matching and part.exists():part.write_bytes(b'')
        checkpoint.write_text(json.dumps(expected),encoding='utf8')
        def read(f):
            offset=part.stat().st_size if part.exists() else 0
            if offset>size:offset=0
            if offset==size:return
            try:
                with part.open('ab' if offset else 'wb') as output:
                    f.retrbinary('RETR '+remote,output.write,blocksize=256*1024,rest=offset or None)
            except ftplib.error_perm as exc:
                if not offset or not str(exc).startswith(('500','501','502','504')):raise
                # Servers without REST must restart rather than append a full
                # transfer to an existing prefix.
                with part.open('wb') as output:
                    f.retrbinary('RETR '+remote,output.write,blocksize=256*1024)
        self.retry(read)
        if part.stat().st_size != size:
            raise ValueError('Source changed or incomplete download: ' + remote)
        part.replace(local)

    def matches(self, path, sha256, size):
        if self.config.get("transfer_verification", "sha256") == "size" and not path.removesuffix(".partial").endswith(".json"):
            return int(self.facts(path)["size"]) == size
        return self.digest(path) == sha256

    def upload(self, local, remote):
        replace_checkpoint=False
        try:
            existing=self.digest(remote)
        except ftplib.error_perm as exc:
            if not str(exc).startswith('550') or 'being used by another process' in str(exc).lower():raise
        else:
            if existing==file_sha(local):return
            if '/.karaoke-status/' not in remote or not remote.endswith('.json'):
                raise FileExistsError('Refusing to replace a different FTP file: '+remote)
            replace_checkpoint=True
        def write(f):
            parent = PurePosixPath(remote).parent
            current = ''
            for component in parent.parts[1:]:
                current += '/' + component
                try:
                    f.mkd(current)
                except ftplib.error_perm:
                    f.cwd(current)  # Confirm existing directory, not an ignored permission error.
            transferred = 0
            last_report = time.monotonic()
            def progress(block):
                nonlocal transferred, last_report
                transferred += len(block)
                now = time.monotonic()
                if now - last_report >= 15:
                    print(f'[FTP UPLOAD] {remote}: {transferred / 1048576:.1f} MiB', flush=True)
                    last_report = now
            with local.open('rb') as source:
                f.storbinary('STOR ' + remote + '.partial', source, blocksize=256 * 1024, callback=progress)
        self.retry(write)
        if not self.matches(remote + '.partial', file_sha(local), local.stat().st_size):
            raise ValueError('Uploaded verification mismatch')
        # IIS/Windows cannot rename over an existing file. Only replace our
        # bookkeeping JSON; published media is never deleted or overwritten.
        # A disconnect here loses a skip receipt, never a source/final video.
        if replace_checkpoint:self.retry(lambda f:f.delete(remote))
        self.retry(lambda f: f.rename(remote + '.partial', remote))


def file_sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def prepared_source(remote,source,local,fingerprint):
    """Reuse an intact downloaded input after a failed/interrupted conversion.

    Publication still performs remote source checksum verification. A partial,
    modified, or differently fingerprinted local input never qualifies.
    """
    checkpoint=local.parent/'source-download.json'
    if local.is_symlink() or checkpoint.is_symlink():raise ValueError('Unsafe download cache')
    try:
        saved=json.loads(checkpoint.read_text(encoding='utf8'))
        if saved.get('source')==source and saved.get('fingerprint')==fingerprint and local.is_file() and local.stat().st_size==fingerprint['size']:
            sha=file_sha(local)
            if sha==saved.get('sha256'):
                print('[REUSE VERIFIED INPUT]',source,flush=True)
                return sha
    except (OSError,ValueError):pass
    print('[DOWNLOAD]',source,flush=True)
    remote.download(source,local,fingerprint['size'])
    sha=file_sha(local)
    checkpoint.write_text(json.dumps({'source':source,'fingerprint':fingerprint,'sha256':sha}),encoding='utf8')
    return sha


def select_background(config):
    folder=config.get('background_folder')
    if not folder:return config.get('background','assets/audio-bg/6.jpeg')
    from PIL import Image
    directory=Path(folder)
    if not directory.is_absolute():directory=ROOT/directory
    candidates=[]
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() not in ('.jpg','.jpeg','.png'):continue
        try:
            with Image.open(path) as image:
                w,h=image.size
                if w>=1280 and h>=720 and abs(w/h-16/9)<=.025:
                    candidates.append(path)
        except OSError:continue
    if not candidates:raise ValueError('No uncropped HD 16:9 backgrounds in '+str(directory))
    return str(random.SystemRandom().choice(candidates).resolve())


def discover(remote, folder, output, recursive, extensions=None):
    extensions=extensions or ['.mp4']
    for name, facts in sorted(remote.list(folder)):
        if name in ('.', '..') or '/' in name or '\\' in name or any(c in name for c in '\r\n'):
            continue
        path = folder.rstrip('/') + '/' + name
        if name.casefold() in ('karaoke','.karaoke-status') or path == output or path.startswith(output.rstrip('/') + '/'):
            continue
        if facts.get('type') == 'dir' and recursive:
            yield from discover(remote, path, output, recursive, extensions)
        elif facts.get('type') == 'file' and PurePosixPath(name).suffix.lower() in extensions:
            yield path, {'size': int(facts['size']), 'modify': facts.get('modify', '')}


def content_action(config):
    action=config.get('content_flag_action',os.environ.get('CONTENT_FLAG_ACTION','block'))
    if action not in ('block','blur'):
        raise ValueError('content_flag_action must be block or blur')
    return action


def recipe_sha(config):
    """Bind completed work to output-affecting choices, not worker counts/secrets."""
    # Runtime initialization loads .env; do that before snapshotting settings.
    from project_runtime import font_file
    keys=('language','model','fps','encoder','background','background_folder',
          'video_background','highlight_colour','countdown_style','countdown_colour',
          'output_naming')
    settings={k:config[k] for k in keys if k in config}
    settings['content_flag_action']=content_action(config)
    environment={k:os.environ.get(k,'') for k in (
        'KARAOKE_LOGO','KARAOKE_COUNTDOWN_STYLE','KARAOKE_COUNTDOWN_COLOUR',
        'CONTENT_CHECKER_CONFIG','CLOUD_ENCODER','KARAOKE_FONT')}
    environment['KARAOKE_LOGO']=environment['KARAOKE_LOGO'] or 'assets/logo.png'
    if not (ROOT/environment['KARAOKE_LOGO']).is_file() and not os.environ.get('KARAOKE_LOGO'):
        environment['KARAOKE_LOGO']='work/webmail/Logo-Karaoke-2025-WHITE.png'
    environment['CONTENT_CHECKER_CONFIG']=environment['CONTENT_CHECKER_CONFIG'] or 'config/content-checker.json'
    environment['KARAOKE_FONT']=str(font_file())
    assets={}
    for value in (environment['KARAOKE_LOGO'],environment['CONTENT_CHECKER_CONFIG'],environment['KARAOKE_FONT'],
                  config.get('background'),config.get('video_background')):
        if not value or value=='original':continue
        path=Path(value)
        if not path.is_absolute():path=ROOT/path
        if path.is_file():assets[str(value)]=file_sha(path)
    folder=config.get('background_folder')
    if folder:
        path=Path(folder)
        if not path.is_absolute():path=ROOT/path
        if path.is_dir():
            assets['background_folder']={p.name:file_sha(p) for p in sorted(path.iterdir())
                if p.is_file() and p.suffix.lower() in ('.jpg','.jpeg','.png')}
    payload={'schema':1,'settings':settings,'environment':environment,'assets':assets}
    return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def convert(source, config):
    from render_encoder import resolve_encoder
    from project_runtime import FFMPEG
    encoder=resolve_encoder(config.get('encoder',os.environ.get('CLOUD_ENCODER','libx264')),str(FFMPEG))
    output = source.parent / 'exports'
    artist, separator, title=source.stem.partition(' - ')
    if not separator:artist,title='Unknown Artist',source.stem
    background=select_background(config) if source.suffix.lower()=='.mp3' else config.get('video_background','original')
    if background!='original':
        image=Path(background)
        background=str((image if image.is_absolute() else ROOT/image).resolve())
        if not Path(background).is_file():raise FileNotFoundError('Background image not found: '+background)
    job={'source':str(source.resolve()),'title':title,'artist':artist,
         'language':config.get('language','da'),'mode':'music','background':background,'profile':'optimized',
         'separation':{'model':config.get('model','htdemucs'),'overlap':.25},
         'audio_quality':{'threads':int(config.get('threads',2)),'alternatives':[]},
         'render':{'canvas':'1920x1080','fps':config.get('fps',30),'intro_seconds':10,'intro_countdown':True,
                   'preset':'veryfast','encoder':encoder,
                   'highlight_colour':config.get('highlight_colour','#FFA500'),
                   'countdown_style':config.get('countdown_style',os.environ.get('KARAOKE_COUNTDOWN_STYLE','arc')),
                   'countdown_colour':config.get('countdown_colour',os.environ.get('KARAOKE_COUNTDOWN_COLOUR','#BB3794'))}}
    spec=source.parent/'job.json'
    # 50 concurrent jobs share source.parent when sources sit flat in one
    # folder: each write must be atomic or a reader sees torn JSON.
    spec_tmp=source.parent/('.job.json.%d.tmp'%os.getpid())
    spec_tmp.write_text(json.dumps(job),encoding='utf-8')
    os.replace(spec_tmp,spec)
    scratch=source.parent/'generated';scratch.mkdir(exist_ok=True)
    (scratch/'tmp').mkdir(exist_ok=True)
    env={**os.environ,'KARAOKE_OUTPUT_DIR':str(output),'KARAOKE_WORK_DIR':str(scratch/'jobs'),
         'KARAOKE_RENDER_WORK_DIR':str(scratch/'render'),'TMPDIR':str(scratch/'tmp'),
         'TMP':str(scratch/'tmp'),'TEMP':str(scratch/'tmp'),
         'KARAOKE_EXTRA_INPUT_DIRS':'[]','KARAOKE_CLEANUP_AFTER_SONG':'0',
         'KARAOKE_SERVER_CONCURRENT':'1','KARAOKE_STILL_FIT':'contain',
         'KARAOKE_CLOUD_GPU_SLOTS':str(config.get('gpu_slots',1)),
         'KARAOKE_FFMPEG_THREADS':str(config.get('render_threads',config.get('threads',2))),
         'KARAOKE_FFMPEG_FILTER_THREADS':str(config.get('filter_threads',2)),
         'KARAOKE_ALIGNMENT_THREADS':str(config.get('threads',2)),
         'CONTENT_FLAG_ACTION':content_action(config)}
    converter=Path(sys.executable)
    # The batch may be launched with a python lacking the conversion stack
    # (e.g. system conda without scipy). karaoke.py must run under the
    # .venv-zoom interpreter (built by setup.py) whenever it exists.
    venv_python=ROOT/'.venv-zoom/bin/python'
    if venv_python.is_file() and 'venv-zoom' not in str(converter):
        converter=venv_python
    command=[str(converter),'-u',str(ROOT/'karaoke.py'),'run','--job',str(spec),
             '--automatic-export','--keep-work','--parallel-stages']
    subprocess.run(command,cwd=ROOT,env=env,check=True)
    files = list(output.glob('*.mp4'))
    if not files:
        raise RuntimeError('No completed MP4 found in '+str(output))
    # 10 concurrent songs share source.parent/exports: another worker may have
    # just written its own MP4 there. Take this job's file by slug prefix.
    from local_karaoke import slugify
    mine=[f for f in files if f.name.startswith(slugify(title)[:60]) or slugify(title)[:60] in f.name]
    if not mine:
        # fallback: newest file (we just finished rendering)
        mine=[max(files,key=lambda p:p.stat().st_mtime)]
    result=mine[0]
    from server_batch import verify_existing
    verify_existing(result)
    return result


def discover_groups(remote,source,output,recursive,extensions,prefer_normalized=False):
    pending=[source]
    normalized={}
    while pending:
        folder=pending.pop(0);items=[];children=[]
        for name,facts in sorted(remote.list(folder)):
            if name in ('.','..') or '/' in name or '\\' in name or any(c in name for c in '\r\n'):continue
            path=folder.rstrip('/')+'/'+name
            if name.casefold() in ('karaoke','.karaoke-status') or path==output or path.startswith(output.rstrip('/')+'/'):continue
            if facts.get('type')=='dir' and recursive:children.append(path)
            elif facts.get('type')=='file' and PurePosixPath(name).suffix.lower() in extensions:
                items.append((path,{'size':int(facts['size']),'modify':facts.get('modify','')}))
        if prefer_normalized and recursive:
            # Only the corresponding normalization subtree qualifies. Similar
            # titles elsewhere are not proof of the same recording.
            for child in children:
                if PurePosixPath(child).name.casefold() not in ('normalization-mp4','normalization','normalized'):
                    continue
                for normalized_path,fingerprint in discover(remote,child,output,True,extensions):
                    if fingerprint['size']>0:
                        relative=PurePosixPath(normalized_path).relative_to(child)
                        normalized.setdefault(str(PurePosixPath(folder)/relative),normalized_path)
                        if relative.parts[0].casefold()=='mp4':
                            normalized.setdefault(str(PurePosixPath(folder).joinpath(*relative.parts[1:])),normalized_path)
            kept=[]
            for item in items:
                replacement=normalized.get(item[0])
                if replacement:print('[PREFER NORMALIZED]',item[0],'->',replacement,flush=True)
                else:kept.append(item)
            items=kept
        pending.extend(children)
        if items:yield folder,items


def _run_items(config, remote, items, converter=convert, claim=None):
    source_root = remote_path(config['input_folder'])
    beside=config.get('output_layout')=='beside-source'
    output_root = remote_path(config.get('output_folder',source_root.rstrip('/')+'/karaoke'))
    if source_root == output_root:
        raise ValueError('Use a separate output folder')
    # Resolve an existing directory, once at a time. On Windows simultaneous
    # resolution while another worker creates its parents can yield an
    # inconsistent path and falsely reject an otherwise safe spool.
    with _spool_guard:
        project_root=ROOT.resolve()
        spool = project_root / 'work/ftp-cloud'
        if spool.is_symlink() or not spool.resolve().is_relative_to(project_root):
            raise ValueError('Unsafe spool folder')
        spool.mkdir(parents=True,exist_ok=True)
        spool=spool.resolve()
        if not spool.is_relative_to(project_root):raise ValueError('Unsafe spool folder')
    failed = 0
    found=0
    extensions=config.get('extensions',['.mp4'])
    if not isinstance(extensions,list) or not extensions or set(extensions)-{'.mp3','.mp4'}:
        raise ValueError('extensions must contain .mp3 and/or .mp4')
    count=0
    recipe=recipe_sha(config)
    output_version=config.get('output_version','Blur v1' if content_action(config)=='blur' else '')
    if not isinstance(output_version,str) or any(c in output_version for c in '/\\\r\n'):
        raise ValueError('Invalid output version')
    output_naming=config.get('output_naming','versioned')
    if output_naming not in ('versioned','song','exact'):
        raise ValueError('output_naming must be versioned, song or exact')
    for source, fingerprint in items:
        song_started=time.monotonic()
        timings={}
        rendered_ready=False
        found+=1
        song_output=str(PurePosixPath(source).parent/'karaoke') if beside else output_root
        identity = hashlib.sha256(source.encode()).hexdigest()[:24]
        receipt_path = song_output + '/.karaoke-status/' + identity + '.json'
        # A changed render recipe must not collide with a retained failed export.
        # Identical retries retain their verified input and resumable downloads.
        job = spool / (identity+'-'+recipe[:16])
        try:
            if job.is_symlink():
                raise ValueError('Unsafe song folder')
            try:
                receipt = remote.json(receipt_path)
            except ftplib.error_perm as exc:
                if not str(exc).startswith('550'):
                    raise
                receipt = {}
            valid = False
            if (receipt.get('source') == source and receipt.get('fingerprint') == fingerprint
                    and isinstance(receipt.get('source_sha256'),str)
                    and len(receipt['source_sha256'])==64
                    and all(c in '0123456789abcdef' for c in receipt['source_sha256'])
                    and receipt.get('output_version','')==output_version
                    and receipt.get('recipe_sha256')==recipe
                    and receipt.get('output', '').startswith(song_output.rstrip('/') + '/')):
                try:
                    if config.get('transfer_verification','sha256') == 'size':
                        valid = int(remote.facts(remote_path(receipt['output']))['size']) == receipt.get('bytes')
                    else:
                        valid = remote.digest(remote_path(receipt['output'])) == receipt.get('sha256')
                    if valid and receipt.get('source_sha256') and config.get('transfer_verification','sha256') == 'sha256':
                        valid=remote.digest(source)==receipt['source_sha256']
                except ftplib.error_perm as exc:
                    if not str(exc).startswith('550'):
                        raise
            if valid:
                print('[SKIP UPLOADED]', source, flush=True)
                if job.exists():
                    shutil.rmtree(job)
                continue
            if config.get('limit',0) and count>=int(config['limit']):break
            if claim is not None and not claim():continue
            count+=1
            local = job / PurePosixPath(source).name
            print('[INPUT]', source, flush=True)
            phase_started=time.monotonic()
            source_sha=prepared_source(remote,source,local,fingerprint)
            timings['download']=round(time.monotonic()-phase_started,3)
            print('[CONVERT]', source, flush=True)
            phase_started=time.monotonic()
            saved_export=job/'rendered.json'
            result=None
            try:
                saved=json.loads(saved_export.read_text(encoding='utf8'))
                candidate=Path(saved['path'])
                if (saved.get('source_sha256')==source_sha and saved.get('recipe_sha256')==recipe
                        and not candidate.is_symlink() and candidate.resolve().is_relative_to(job.resolve())
                        and candidate.is_file() and file_sha(candidate)==saved.get('sha256')):
                    result=candidate
                    print('[RESUME EXPORT]', source, flush=True)
            except (OSError,ValueError,KeyError,TypeError):
                pass
            if result is None:
                result=Path(converter(local, config))
                if result.is_symlink() or not result.resolve().is_relative_to(job.resolve()):
                    raise ValueError('Rendered export must remain inside its song workspace')
                saved={'path':str(result.resolve()),'source_sha256':source_sha,
                       'recipe_sha256':recipe,'sha256':file_sha(result)}
                pending=job/'rendered.json.tmp'
                pending.write_text(json.dumps(saved),encoding='utf8')
                pending.replace(saved_export)
            rendered_ready=True
            timings['conversion']=round(time.monotonic()-phase_started,3)
            phase_started=time.monotonic()
            current = (remote.facts(source) if hasattr(remote,'facts') else
                       dict(remote.list(str(PurePosixPath(source).parent)))[PurePosixPath(source).name])
            if {'size': int(current['size']), 'modify': current.get('modify', '')} != fingerprint:
                (job/'source-download.json').write_text('{}',encoding='utf8')
                raise ValueError('FTP source changed during conversion')
            if config.get('transfer_verification','sha256') == 'sha256' and remote.digest(source)!=source_sha:
                (job/'source-download.json').write_text('{}',encoding='utf8')
                raise ValueError('FTP source content changed during conversion')
            timings['source_verification']=round(time.monotonic()-phase_started,3)
            relative = PurePosixPath(source).relative_to(PurePosixPath(source_root))
            if output_naming=='exact':
                filename=PurePosixPath(source).stem+'.mp4'
            elif output_naming=='song':
                filename=PurePosixPath(source).stem+' - Karaoke.mp4'
            else:
                filename=PurePosixPath(source).stem+' - Karaoke - '+source_sha[:8]+' - '+recipe[:8]+'.mp4'
                if output_version:filename=filename[:-4]+' - '+output_version+'.mp4'
            destination = str(PurePosixPath(song_output)/filename) if beside else str(PurePosixPath(output_root) / relative.parent / filename)
            print('[UPLOAD]', destination, flush=True)
            phase_started=time.monotonic()
            remote.upload(result, destination)
            timings['upload_and_readback']=round(time.monotonic()-phase_started,3)
            receipt = {'source': source, 'fingerprint': fingerprint, 'output': destination,
                       'source_sha256':source_sha,
                       'sha256': file_sha(result), 'bytes': result.stat().st_size,
                       'completed': time.time(), 'mode': 'automatic'}
            receipt['transfer_verification']=config.get('transfer_verification','sha256')
            receipt['output_version']=output_version
            receipt['recipe_sha256']=recipe
            receipt['timings_seconds']=timings
            receipt['elapsed_seconds']=round(time.monotonic()-song_started,3)
            checkpoint = job / 'uploaded.json'
            checkpoint.write_text(json.dumps(receipt), encoding='utf-8')
            remote.upload(checkpoint, receipt_path)
            completed_callback=config.get('completed_callback')
            if completed_callback:
                try:completed_callback(receipt)
                except Exception as callback_error:
                    # FTP video and receipt are already verified. Monitoring
                    # must not turn publication into a failed conversion.
                    print('[CALLBACK WARNING]',type(callback_error).__name__,str(callback_error),flush=True)
            shutil.rmtree(job)
            print('[COMPLETE + CLEANED]', destination, flush=True)
        except Exception as exc:
            failed += 1
            detail={'reason':str(exc) or repr(exc),'exception':type(exc).__name__}
            # Preserve the actionable child-stage reason before deleting bulky
            # failed-song scratch. The parent exit code alone loses this detail.
            for state_file in job.glob('generated/jobs/*/state.json'):
                try:
                    state=json.loads(state_file.read_text(encoding='utf8'))
                    if state.get('error'):detail.update(reason=state['error'],stage=state.get('stage'))
                except (OSError,ValueError):pass
            callback=config.get('failure_callback')
            if callback:
                try:callback(source,detail)
                except Exception as callback_error:
                    print('[CALLBACK WARNING]',type(callback_error).__name__,str(callback_error),flush=True)
            if not job.is_symlink() and job.resolve().is_relative_to(spool.resolve()):
                if config.get('cleanup_failed',False) and not rendered_ready:
                    if job.exists():shutil.rmtree(job)
                else:
                    job.mkdir(parents=True, exist_ok=True)
                    (job / 'error.txt').write_text(str(exc), encoding='utf-8')
            print('[FAILED]', source, detail['exception'] + ':', detail['reason'], flush=True)
    if not found:
        print('[NO SOURCES] No matching files in '+source_root,flush=True)
        return 2
    return 2 if failed else 0


def run(config,remote,converter=convert):
    workers=config.get('workers',1)
    if type(workers) is not int or not 1<=workers<=128:raise ValueError('workers must be 1 to 128')
    gpu_slots=config.get('gpu_slots',1)
    if type(gpu_slots) is not int or not 1<=gpu_slots<=min(workers,32):
        raise ValueError('gpu_slots must be 1 to min(workers, 32)')
    print(f'[CAPACITY] {workers} songs in flight; {gpu_slots} concurrent GPU model stages',flush=True)
    if config.get('transfer_verification','sha256') not in ('sha256','size'):
        raise ValueError('transfer_verification must be sha256 or size')
    limit=config.get('limit',0)
    if type(limit) is not int or limit<0:raise ValueError('limit must be a non-negative integer')
    source=remote_path(config['input_folder'])
    output=remote_path(config.get('output_folder',source.rstrip('/')+'/karaoke'))
    extensions=config.get('extensions',['.mp4'])
    if not isinstance(extensions,list) or not extensions or set(extensions)-{'.mp3','.mp4'}:
        raise ValueError('extensions must contain .mp3 and/or .mp4')
    folder_wise=config.get('folder_wise',False)
    if type(folder_wise) is not bool:raise ValueError('folder_wise must be boolean')
    prefer_normalized=config.get('prefer_normalized',False)
    if type(prefer_normalized) is not bool:raise ValueError('prefer_normalized must be boolean')
    if folder_wise or prefer_normalized:
        groups=discover_groups(remote,source,output,config.get('recursive',True),extensions,prefer_normalized)
    else:
        items=list(discover(remote,source,output,False,extensions))
        if workers==1 or not items:return _run_items(config,remote,items,converter)
        groups=[(source,items)]
    count=0;guard=threading.Lock()
    def claim():
        nonlocal count
        with guard:
            if limit and count>=limit:return False
            count+=1;return True
    def one(item):
        with guard:
            if limit and count>=limit:return 0
        return _run_items({**config,'limit':0},remote,[item],converter,claim)
    results=[]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for folder,batch_items in groups:
            print('[FOLDER START]',folder,'songs='+str(len(batch_items)),flush=True)
            results.extend(pool.map(one,batch_items))
            print('[FOLDER FINISHED]',folder,flush=True)
            if limit and count>=limit:break
    if not results:return _run_items(config,remote,[],converter)
    return 2 if any(results) else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--list-only',action='store_true',help='Read FTP sources without loading models or converting')
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8'))
    if args.list_only:
        source=remote_path(config['input_folder'])
        output=remote_path(config.get('output_folder',source.rstrip('/')+'/karaoke'))
        rows=list(discover(Remote(config),source,output,config.get('recursive',True),config.get('extensions',['.mp3'])))
        print(json.dumps({'input':source,'count':len(rows),'first_files':rows[:10]},ensure_ascii=False,indent=2))
        return 0 if rows else 2
    if config.get('require_gpu', True):
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError('No CUDA GPU available; select a GPU runtime before starting')
        print('[GPU]', torch.cuda.get_device_name(0), flush=True)
        os.environ['KARAOKE_DEVICE'] = 'cuda'
    return run(config, Remote(config))


if __name__ == '__main__':
    raise SystemExit(main())

