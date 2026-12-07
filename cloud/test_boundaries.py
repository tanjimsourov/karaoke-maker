import hashlib
import io
import json
from pathlib import Path
import tempfile
import tarfile
import unittest
from cloud.storage import Storage
from cloud.engine import restore, checkpoint, cleanup
from cloud.lyrics import syllables


class S3Memory:
    def __init__(self, corrupt=False):self.data={};self.corrupt=corrupt
    def upload_file(self,path,bucket,name,ExtraArgs):
        self.data[name]=Path(path).read_bytes()
    def get_object(self,Bucket,Key):
        return {'Body':io.BytesIO(self.data[Key]+(b'corruption' if self.corrupt else b''))}
    def download_file(self,bucket,name,path):Path(path).write_bytes(self.data[name])


class BoundaryTests(unittest.TestCase):
    def test_late_worker_upload_cannot_overwrite_retry_assets(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d)/'media'
            transport = S3Memory()
            old = Storage.__new__(Storage)
            new = Storage.__new__(Storage)
            for store, token in ((old, 'a'*32), (new, 'b'*32)):
                store.bucket = 'bucket'
                store.client = transport
                store.attempt = token
            source.write_bytes(b'winning output')
            winner = new.upload(source, 'published/tenant/song/karaoke.mp4')
            source.write_bytes(b'expired worker output')
            stale = old.upload(source, 'published/tenant/song/karaoke.mp4')
            self.assertNotEqual(winner['key'], stale['key'])
            restored = Path(d)/'restored'
            new.download(winner['key'], restored, winner['sha256'])
            self.assertEqual(restored.read_bytes(), b'winning output')

    def test_checkpoint_retry_isolated_and_reuses_media(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            old = base/'attemptone'
            new = base/'attempttwo'
            work = old/'work'/'song'
            work.mkdir(parents=True)
            (work/'instrumental.wav').write_bytes(b'completed separation')
            (work/'aligned.json').write_text(json.dumps([{'text':'Danish lyrics', 'start':1, 'end':2}]))
            (old/'context.json').write_text(json.dumps({'audio':str(work/'instrumental.wav')}))
            (old/'work-path.txt').write_text(str(work))
            store = Storage.__new__(Storage)
            store.bucket = 'bucket'; store.client = S3Memory()
            asset = checkpoint(old, store, 'checkpoints/test')
            restore(new, store, asset)
            cleanup(old, base)
            restored_work = Path((new/'work-path.txt').read_text())
            self.assertEqual(restored_work, new/'work'/'song')
            self.assertEqual((restored_work/'instrumental.wav').read_bytes(), b'completed separation')
            self.assertEqual(json.loads((new/'context.json').read_text())['audio'], str(restored_work/'instrumental.wav'))
            self.assertEqual(json.loads((restored_work/'aligned.json').read_text())[0]['text'], 'Danish lyrics')

    def test_s3_upload_reads_back_actual_bytes_and_rejects_corruption(self):
        with tempfile.TemporaryDirectory() as d:
            source=Path(d)/'source';source.write_bytes(b'actual-media-content')
            store=Storage.__new__(Storage);store.bucket='bucket';store.client=S3Memory()
            asset=store.upload(source,'published/test/output')
            self.assertEqual(asset['sha256'],hashlib.sha256(source.read_bytes()).hexdigest())
            target=Path(d)/'target';store.download(asset['key'],target,asset['sha256'])
            self.assertEqual(target.read_bytes(),source.read_bytes())
            store.client.corrupt=True
            with self.assertRaises(ValueError):store.upload(source,'published/test/bad')
            with self.assertRaises(ValueError):store.download(asset['key'],Path(d)/'bad-target','0'*64)
            self.assertFalse((Path(d)/'bad-target.part').exists())

    def test_checkpoint_restore_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);archive=base/'bad.tar'
            with tarfile.open(archive,'w') as tar:
                member=tarfile.TarInfo('../escape');member.size=1;tar.addfile(member,io.BytesIO(b'x'))
            store=Storage.__new__(Storage);store.bucket='bucket';store.client=S3Memory()
            asset=store.upload(archive,'checkpoints/bad')
            with self.assertRaises(ValueError):restore(base/'abc123',store,asset)
            self.assertFalse((base.parent/'escape').exists())

    def test_character_timed_syllables_do_not_use_equal_word_intervals(self):
        word={'word':'walking','start':1,'end':3}
        chars=[{'char':c,'start':a,'end':b} for c,a,b in
               [('w',1,1.1),('a',1.1,1.2),('l',1.2,1.3),('k',1.3,1.4),('i',2.6,2.7),('n',2.7,2.8),('g',2.8,3)]]
        result=syllables({'chars':chars},word,'en',10)
        self.assertGreater(len(result),1)
        self.assertEqual(''.join(r['text'] for r in result),'walking')
        self.assertTrue(all(r['timing_basis'].startswith('character-') for r in result))
        self.assertNotEqual(result[0]['end_ms'],12000)
        fallback=syllables({},word,'en',10)
        self.assertEqual(fallback[0]['timing_basis'],'word-fallback')


if __name__=='__main__':unittest.main()
