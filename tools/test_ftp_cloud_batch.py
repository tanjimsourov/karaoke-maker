import ftplib
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ftp_cloud_batch as batch


class Remote:
    def __init__(self):
        self.files = {'/music/song.mp4': b'source'}
        self.fail_upload = False

    def list(self, folder):
        if folder == '/music':
            return [('song.mp4', {'type': 'file', 'size': '6', 'modify': '1'}),
                    ('karaoke', {'type': 'dir'})]
        raise AssertionError('Output folder must not be scanned')

    def json(self, path):
        if path not in self.files:
            raise ftplib.error_perm('550 Missing')
        return json.loads(self.files[path])

    def digest(self, path):
        if path not in self.files:
            raise ftplib.error_perm('550 Missing')
        return hashlib.sha256(self.files[path]).hexdigest()

    def download(self, remote, local, size):
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(self.files[remote])

    def upload(self, local, remote):
        if self.fail_upload:
            raise OSError('Transfer interrupted')
        self.files[remote] = local.read_bytes()


class BatchTests(unittest.TestCase):
    def test_song_output_naming_has_no_batch_or_version_suffix(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            remote=Remote()
            def converter(source,cfg):
                result=source.parent/'output.mp4';result.write_bytes(b'video');return result
            cfg={'input_folder':'/music','output_naming':'song','output_version':'Blur v1'}
            self.assertEqual(batch.run(cfg,remote,converter),0)
            self.assertIn('/music/karaoke/song - Karaoke.mp4',remote.files)
            self.assertEqual(batch.run(cfg,remote,converter),0)

    def test_locked_existing_output_is_not_treated_as_missing(self):
        remote=batch.Remote({})
        with patch.object(remote,'digest',side_effect=ftplib.error_perm('550 File is being used by another process.')),patch.object(remote,'retry') as retry:
            with self.assertRaises(ftplib.error_perm):remote.upload(Path('unused.mp4'),'/music/karaoke/existing.mp4')
            retry.assert_not_called()

    def test_iis_file_lock_retries_but_permission_denied_does_not(self):
        remote=batch.Remote({})
        with patch.object(remote,'connection') as connection,patch.object(batch.time,'sleep') as sleep:
            from unittest.mock import Mock
            operation=Mock(side_effect=[ftplib.error_perm('550 The process cannot access the file because it is being used by another process.'),'ok'])
            self.assertEqual(remote.retry(operation),'ok')
            self.assertEqual(operation.call_count,2)
            sleep.assert_called_once_with(5)
            operation=Mock(side_effect=ftplib.error_perm('550 Access denied'))
            with self.assertRaises(ftplib.error_perm):remote.retry(operation)
            self.assertEqual(operation.call_count,1)

    def test_upload_failure_resumes_render_even_with_failed_cleanup(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            remote=Remote();remote.fail_upload=True;calls=[]
            def converter(source,cfg):
                calls.append(source)
                result=source.parent/'output.mp4';result.write_bytes(b'video');return result
            cfg={'input_folder':'/music','cleanup_failed':True}
            self.assertEqual(batch.run(cfg,remote,converter),2)
            self.assertEqual(len(list(Path(temp).rglob('rendered.json'))),1)
            remote.fail_upload=False
            self.assertEqual(batch.run(cfg,remote,converter),0)
            self.assertEqual(len(calls),1)
            self.assertEqual(list((Path(temp)/'work/ftp-cloud').iterdir()),[])

    def test_changed_recipe_after_failed_upload_uses_separate_export_workspace(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            remote=Remote();remote.fail_upload=True
            def converter(source,cfg):
                result=source.parent/'output.mp4'
                if result.exists():raise RuntimeError('Different staged export already exists')
                result.write_bytes(cfg['countdown_colour'].encode());return result
            cfg={'input_folder':'/music','countdown_colour':'#FFFFFF'}
            self.assertEqual(batch.run(cfg,remote,converter),2)
            remote.fail_upload=False
            self.assertEqual(batch.run({**cfg,'countdown_colour':'#BB3794'},remote,converter),0)

    def test_changed_render_settings_preserve_old_output_and_reconvert(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            remote=Remote();calls=[]
            def converter(source,cfg):
                calls.append(cfg['countdown_colour'])
                result=source.parent/'output.mp4'
                result.write_bytes(cfg['countdown_colour'].encode());return result
            cfg={'input_folder':'/music','countdown_colour':'#FFFFFF'}
            self.assertEqual(batch.run(cfg,remote,converter),0)
            old={p:b for p,b in remote.files.items() if p.endswith('.mp4') and p!='/music/song.mp4'}
            self.assertEqual(batch.run(cfg,remote,converter),0)
            self.assertEqual(len(calls),1)
            self.assertEqual(batch.run({**cfg,'countdown_colour':'#BB3794'},remote,converter),0)
            self.assertEqual(len(calls),2)
            self.assertTrue(all(remote.files[p]==b for p,b in old.items()))
            self.assertEqual(len([p for p in remote.files if p.endswith('.mp4')]),3)

    def test_receipt_without_source_checksum_does_not_skip(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            remote=Remote()
            calls=[]
            def converter(source,cfg):
                calls.append(source)
                result=source.parent/'output.mp4';result.write_bytes(b'video');return result
            cfg={'input_folder':'/music'}
            self.assertEqual(batch.run(cfg,remote,converter),0)
            receipt_path=next(p for p in remote.files if p.endswith('.json'))
            receipt=json.loads(remote.files[receipt_path]);receipt.pop('source_sha256')
            remote.files[receipt_path]=json.dumps(receipt).encode()
            self.assertEqual(batch.run(cfg,remote,converter),0)
            self.assertEqual(len(calls),2)

    def test_folderwise_finishes_one_folder_before_next(self):
        import threading
        class Tree(Remote):
            def __init__(self):
                super().__init__();self.files={p:b'source' for p in ('/music/a/one.mp4','/music/a/two.mp4','/music/b/three.mp4')}
            def list(self,folder):
                if folder=='/music':return [('b',{'type':'dir'}),('a',{'type':'dir'})]
                if folder=='/music/b' and not {'one.mp4','two.mp4'}.issubset(completed):
                    raise AssertionError('Next folder was scanned before current folder finished')
                return [(Path(p).name,{'type':'file','size':'6','modify':'1'}) for p in self.files if str(Path(p).parent).replace('\\','/')==folder]
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            completed=[];barrier=threading.Barrier(2);guard=threading.Lock()
            def convert(source,cfg):
                if source.name in ('one.mp4','two.mp4'):barrier.wait(timeout=5)
                else:self.assertEqual(set(completed),{'one.mp4','two.mp4'})
                with guard:completed.append(source.name)
                result=source.parent/'output.mp4';result.write_bytes(b'video');return result
            self.assertEqual(batch.run({'input_folder':'/music','output_layout':'beside-source','folder_wise':True,'workers':2},Tree(),convert),0)

    def test_iis_encoding_fallback_preserves_danish_letters(self):
        from contextlib import nullcontext
        remote=batch.Remote({})
        def listing(ftp):return b'\xf8'.decode(remote._encoding)
        with patch.object(remote,'connection',side_effect=lambda:nullcontext(object())):
            self.assertEqual(remote.retry(listing),'ø')
        self.assertEqual(remote._encoding,'cp1252')

    def test_explicit_utf8_never_silently_changes_encoding(self):
        from contextlib import nullcontext
        remote=batch.Remote({'encoding':'utf-8'})
        with patch.object(remote,'connection',side_effect=lambda:nullcontext(object())):
            with self.assertRaises(UnicodeDecodeError):remote.retry(lambda ftp:b'\xf8'.decode(remote._encoding))

    def test_failure_reason_survives_song_cleanup(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            errors=[]
            def converter(source,cfg):
                folder=source.parent/'generated/jobs/song';folder.mkdir(parents=True)
                (folder/'state.json').write_text(json.dumps({'error':'No transcript detected'}))
                raise RuntimeError('child exited 1')
            cfg={'input_folder':'/music','cleanup_failed':True,
                 'failure_callback':lambda source,detail:errors.append(detail)}
            self.assertEqual(batch.run(cfg,Remote(),converter),2)
            self.assertEqual(errors[0]['reason'],'No transcript detected')
            self.assertFalse(list(Path(temp).rglob('state.json')))

    def test_random_background_excludes_wrong_aspect_and_small_images(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            Image.new('RGB',(1600,900)).save(root/'good.jpg')
            Image.new('RGB',(1600,1444)).save(root/'portrait.jpg')
            Image.new('RGB',(400,225)).save(root/'small.jpg')
            (root/'broken.jpg').write_bytes(b'broken')
            for _ in range(5):
                self.assertEqual(batch.select_background({'background_folder':str(root)}),str(root/'good.jpg'))

    def test_ten_song_queue_runs_jobs_together_and_cleans_each(self):
        import threading
        class Five(Remote):
            def __init__(self):
                super().__init__();self.files={'/music/song%d.mp4'%i:b'source' for i in range(10)}
            def list(self,folder):
                if folder=='/music':return [('song%d.mp4'%i,{'type':'file','size':'6','modify':'1'}) for i in range(10)]
                raise AssertionError(folder)
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            barrier=threading.Barrier(10);guard=threading.Lock();active=peak=0
            def converter(source,config):
                nonlocal active,peak
                with guard:active+=1;peak=max(peak,active)
                barrier.wait(timeout=10)
                result=source.parent/('done-'+source.stem+'.mp4');result.write_bytes(b'video')
                with guard:active-=1
                return result
            remote=Five()
            code=batch.run({'input_folder':'/music','output_folder':'/music/karaoke','workers':10,'gpu_slots':2},remote,converter)
            self.assertEqual(code,0);self.assertEqual(peak,10)
            self.assertEqual(len([n for n in remote.files if '/karaoke/' in n and n.endswith('.mp4')]),10)
            self.assertFalse(list((Path(temp)/'work/ftp-cloud').glob('*')))

    def test_iis_without_mlsd_lists_files_and_directories(self):
        class IIS:
            current='/'
            def mlsd(self,*args,**kwargs):raise ftplib.error_perm('500 MLSD unsupported')
            def pwd(self):return self.current
            def voidcmd(self,command):return '200 OK'
            def cwd(self,path):
                if path not in ('/','/music','/music/artist'):raise ftplib.error_perm('550 Not a directory')
                self.current=path
            def nlst(self):return ['song.mp3','artist']
            def size(self,path):
                if path=='/music/song.mp3':return 123
                raise ftplib.error_perm('550 Not a file')
            def sendcmd(self,command):return '213 20261112000000'
        remote=batch.Remote({})
        with patch.object(remote,'retry',side_effect=lambda operation:operation(IIS())):
            rows=dict(remote.list('/music'))
        self.assertEqual(rows['song.mp3'],{'type':'file','size':'123','modify':'20261112000000'})
        self.assertEqual(rows['artist']['type'],'dir')

    def test_same_size_source_change_is_not_skipped(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            remote=Remote();calls=[]
            def convert(source,config):
                calls.append(source.read_bytes());result=source.parent/'karaoke.mp4'
                result.write_bytes(b'video');return result
            cfg={'input_folder':'/music','output_folder':'/music/karaoke'}
            self.assertEqual(batch.run(cfg,remote,convert),0)
            remote.files['/music/song.mp4']=b'newone'
            self.assertEqual(batch.run(cfg,remote,convert),0)
            self.assertEqual(calls,[b'source',b'newone'])

    def test_cleanup_failed_setting_removes_spool_without_publishing_receipt(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            remote=Remote();remote.fail_upload=True
            cfg={'input_folder':'/music','output_folder':'/music/karaoke','cleanup_failed':True}
            def broken_converter(source,config):
                raise RuntimeError('Conversion failed before export')
            self.assertEqual(batch.run(cfg,remote,broken_converter),2)
            self.assertFalse(list(Path(temp).rglob('song.mp4')))
            self.assertFalse(list(Path(temp).rglob('error.txt')))
            self.assertFalse(any(name.endswith('.json') for name in remote.files))

    def test_mp3_discovery_excludes_every_nested_karaoke_folder(self):
        class Tree:
            def list(self, folder):
                return {'/music':[('artist',{'type':'dir'})],
                        '/music/artist':[('song.mp3',{'type':'file','size':'6','modify':'1'}),
                                         ('karaoke',{'type':'dir'})]}[folder]
        result=list(batch.discover(Tree(),'/music','/music/karaoke',True,extensions=['.mp3']))
        self.assertEqual(result,[('/music/artist/song.mp3',{'size':6,'modify':'1'})])

    def test_output_beside_nested_mp3_and_cleanup(self):
        class MP3Remote(Remote):
            def __init__(self):
                super().__init__();self.files={'/music/artist/song.mp3':b'source'}
            def list(self, folder):
                if folder=='/music':return [('artist',{'type':'dir'})]
                if folder=='/music/artist':return [('song.mp3',{'type':'file','size':'6','modify':'1'})]
                raise AssertionError(folder)
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            remote=MP3Remote()
            def converter(source, config):
                result=source.parent/'Song - Karaoke.mp4';result.write_bytes(b'video');return result
            config={'input_folder':'/music','output_layout':'beside-source','extensions':['.mp3']}
            self.assertEqual(batch.run(config,remote,converter),0)
            self.assertTrue(any(p.startswith('/music/artist/karaoke/song - Karaoke - ') and p.endswith('.mp4') for p in remote.files))
            self.assertFalse(list(Path(temp).rglob('song.mp3')))
            self.assertEqual(batch.run(config,remote,converter),0)

    def test_mp3_job_uses_configured_image_and_complete_automatic_pipeline(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            root=Path(temp);source=root/'Artist - Title.mp3';source.write_bytes(b'audio')
            image=root/'image.jpg';image.write_bytes(b'image')
            commands=[]
            def worker(command,**kwargs):
                commands.append(command)
                job=json.loads(Path(command[command.index('--job')+1]).read_text())
                self.assertEqual(job['background'],str(image))
                self.assertEqual(job['language'],'da')
                self.assertEqual(job['source'],str(source))
                self.assertEqual(job['render']['encoder'],'h264_nvenc')
                output=Path(kwargs['env']['KARAOKE_OUTPUT_DIR']);output.mkdir()
                (output/'result_Karaoke.mp4').write_bytes(b'video')
            with patch('ftp_cloud_batch.subprocess.run',side_effect=worker),patch('server_batch.verify_existing'):
                result=batch.convert(source,{'background':str(image),'language':'da','encoder':'h264_nvenc'})
            self.assertEqual(result.read_bytes(),b'video')
            self.assertIn('--automatic-export',commands[0])
            self.assertNotIn('--draft-export',commands[0])

    def test_upload_cleanup_resume_and_missing_output(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(batch, 'ROOT', Path(temp)):
            remote = Remote()
            calls = []
            def convert(source, config):
                calls.append(source)
                out = source.parent / 'karaoke.mp4'
                out.write_bytes(b'finished video')
                return out
            config = {'input_folder': '/music', 'output_folder': '/music/karaoke'}
            self.assertEqual(batch.run(config, remote, convert), 0)
            self.assertFalse(calls[0].parent.exists())
            self.assertEqual(batch.run(config, remote, convert), 0)
            self.assertEqual(len(calls), 1)
            destination=next(p for p in remote.files if p.startswith('/music/karaoke/') and p.endswith('.mp4'))
            del remote.files[destination]
            self.assertEqual(batch.run(config, remote, convert), 0)
            self.assertEqual(len(calls), 2)

    def test_monitor_callback_failure_does_not_block_published_cleanup(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(batch, 'ROOT', Path(temp)):
            remote=Remote();jobs=[]
            def convert(source,config):
                jobs.append(source.parent)
                result=source.parent/'finished.mp4';result.write_bytes(b'video');return result
            def callback(receipt):
                raise OSError('monitor unavailable')
            cfg={'input_folder':'/music','output_folder':'/music/karaoke',
                 'completed_callback':callback}
            self.assertEqual(batch.run(cfg,remote,convert),0)
            self.assertFalse(jobs[0].exists())
            self.assertTrue(any(p.endswith('.json') for p in remote.files))
            self.assertEqual(batch.run(cfg,remote,convert),0)
            self.assertEqual(len(jobs),1)

    def test_failure_monitor_error_does_not_prevent_cleanup(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(batch, 'ROOT', Path(temp)):
            remote=Remote();jobs=[]
            def convert(source,config):
                jobs.append(source.parent)
                raise ValueError('conversion failed')
            def callback(source,detail):
                raise OSError('monitor unavailable')
            cfg={'input_folder':'/music','output_folder':'/music/karaoke',
                 'failure_callback':callback,'cleanup_failed':True}
            self.assertEqual(batch.run(cfg,remote,convert),2)
            self.assertFalse(jobs[0].exists())
            self.assertFalse(any(p.endswith('.json') for p in remote.files))

    def test_new_output_version_preserves_previous_video(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(batch,'ROOT',Path(temp)):
            remote=Remote()
            def convert(source,config):
                result=source.parent/'finished.mp4';result.write_bytes(config.get('output_version','old').encode())
                return result
            cfg={'input_folder':'/music','output_layout':'beside-source'}
            self.assertEqual(batch.run(cfg,remote,convert),0)
            old={p:v for p,v in remote.files.items() if '/karaoke/' in p and p.endswith('.mp4')}
            self.assertEqual(batch.run({**cfg,'output_version':'Blur v1'},remote,convert),0)
            for p,v in old.items():self.assertEqual(remote.files[p],v)
            self.assertTrue(any(p.endswith(' - Blur v1.mp4') for p in remote.files))

    def test_failed_upload_keeps_local_data_and_does_not_mark_complete(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(batch, 'ROOT', Path(temp)):
            remote = Remote()
            remote.fail_upload = True
            self.assertEqual(batch.run({'input_folder': '/music', 'output_folder': '/music/karaoke'},
                                       remote, lambda source, config: source), 2)
            self.assertTrue(list(Path(temp).rglob('song.mp4')))
            self.assertTrue(list(Path(temp).rglob('error.txt')))
            self.assertFalse(any(p.endswith('.json') for p in remote.files))

    def test_reject_unsafe_remote_paths(self):
        for path in ('relative', '/music/../other', '/music\nDELE x', '/music\\other'):
            with self.assertRaises(ValueError):
                batch.remote_path(path)


if __name__ == '__main__':
    unittest.main()
