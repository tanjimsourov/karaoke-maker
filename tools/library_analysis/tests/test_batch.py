"""Pipeline fixture tests. Fake models test control flow, not ML accuracy."""
import contextlib
import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import wave

MODULE = Path(__file__).resolve().parents[1] / "batch.py"
spec = importlib.util.spec_from_file_location("batch_under_test", MODULE)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)


class FakeVisual:
    def __init__(self, failure=False):
        self.calls, self.failure = 0, failure

    def analyse(self, path, duration):
        self.calls += 1
        if self.failure:
            raise RuntimeError("fixture detector failed")
        return {"status":"complete", "findings":[], "fixture_only":True}


class FakeMusic:
    def __init__(self):
        self.calls = 0

    def preflight(self):
        return None

    def analyse(self, path, source_tags):
        self.calls += 1
        with wave.open(str(path)) as sound:
            assert sound.getnchannels() == 1
            assert sound.getframerate() == 48000
            assert sound.getnframes() > 48000
        return {"status":"complete", "fixture_only":True,
                "source_tags":source_tags, "suggestions":{},
                "measurements":{"estimated_bpm":120.0}}


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class BatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory()
        cls.fixture = Path(cls.shared.name) / "fixture.mp4"
        subprocess.run([
            "ffmpeg","-nostdin","-v","error","-y",
            "-f","lavfi","-i","color=c=blue:s=64x64:r=5:d=2",
            "-f","lavfi","-i","sine=frequency=440:sample_rate=48000:duration=2",
            "-shortest","-c:v","mpeg4","-c:a","aac","-metadata","title=Test fixture",
            str(cls.fixture)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.shared.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source, self.out, self.tmp = [self.root/p for p in ("media","reports","tmp")]
        for p in (self.source,self.out,self.tmp):
            p.mkdir()
        self.video = self.source / "fixture.mp4"
        shutil.copyfile(self.fixture,self.video)
        self.taxonomy = self.root / "taxonomy.json"
        self.taxonomy.write_text("{}")
        self.cfg = {
            "source_folder":str(self.source),"output_folder":str(self.out),
            "temp_folder":str(self.tmp),"taxonomy_file":str(self.taxonomy),
            "recursive":False,"extensions":[".mp4"],"batch_size":1000,
            "max_duration_seconds":3600,"max_attempts":3,"policy_version":"fixture-policy-1",
            "ffmpeg":"ffmpeg","ffprobe":"ffprobe","ffmpeg_threads":1,"ffmpeg_timeout_seconds":30,
            "visual":{"nudenet":{"enabled":False,"model_path":"unused.onnx"},
                      "violence":{"enabled":False,"model_dir":"unused-model"}},
            "music":{"clap_enabled":False,"clap_model_path":"unused-clap"}}
        self.sigs = {"probe":"probe-fixture","visual":"visual-fixture","music":"music-fixture"}
        self.db = batch.connect(self.out / "progress.sqlite3")
        batch.scan(self.db,self.cfg)
        self.visual,self.music = FakeVisual(),FakeMusic()

    def test_disabled_music_skips_audio_processing(self):
        self.cfg['music']['enabled'] = False
        batch.process_asset(self.db, self.row(), self.cfg, self.sigs, self.visual, None)
        result = batch.cached(self.db, self.row()['asset_id'], 'music', self.sigs['music'])
        self.assertEqual(result['status'], 'not_applicable')
        self.assertEqual(list(self.tmp.iterdir()), [])

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def row(self):
        return self.db.execute("SELECT * FROM assets WHERE active=1 ORDER BY ordinal").fetchone()

    def process(self, visual=None):
        batch.process_asset(self.db,self.row(),self.cfg,self.sigs,visual or self.visual,self.music)

    def review_file(self, decision="APPROVED", **overrides):
        record = {"asset_id":self.row()["asset_id"],"decision":decision,"reviewer":"Fixture reviewer",
                  "scope":"full_video_and_audio","reason":"Synthetic test decision",
                  "policy_version":self.cfg["policy_version"]}
        record.update(overrides)
        path = self.root / "reviews.csv"
        with path.open("w",newline="") as handle:
            writer=csv.DictWriter(handle,fieldnames=list(record)); writer.writeheader();writer.writerow(record)
        return path

    def test_real_probe_audio_extraction_resume_and_review_gate(self):
        self.process()
        self.assertEqual((self.visual.calls,self.music.calls),(1,1))
        self.process()
        self.assertEqual((self.visual.calls,self.music.calls),(1,1))
        record=batch.make_record(self.db,self.row(),self.cfg,self.sigs)
        self.assertFalse(record["playback_eligible"])
        self.assertEqual(record["status"],"UNVERIFIED_NO_FLAG")
        batch.import_reviews(self.db,self.review_file(),self.cfg["policy_version"])
        self.assertTrue(batch.make_record(self.db,self.row(),self.cfg,self.sigs)["playback_eligible"])
        batch.import_reviews(self.db,self.review_file("CONFIRMED_EXPLICIT"),self.cfg["policy_version"])
        record=batch.make_record(self.db,self.row(),self.cfg,self.sigs)
        self.assertEqual(record["status"],"RED_CONFIRMED")
        self.assertFalse(record["playback_eligible"])

    def test_visual_failure_does_not_block_music_or_allow_approval(self):
        self.process(FakeVisual(failure=True))
        self.assertEqual(self.music.calls,1)
        batch.import_reviews(self.db,self.review_file(),self.cfg["policy_version"])
        record=batch.make_record(self.db,self.row(),self.cfg,self.sigs)
        self.assertEqual(record["stages"]["visual"]["status"],"error")
        self.assertEqual(record["stages"]["music"]["status"],"complete")
        self.assertFalse(record["playback_eligible"])

    def test_initialization_failure_is_isolated(self):
        def bad_visual(config):
            raise FileNotFoundError("fixture missing model")
        modules={"visual":types.SimpleNamespace(VisualAnalyzer=bad_visual),
                 "music":types.SimpleNamespace(MusicAnalyzer=lambda *a:self.music)}
        with patch.dict(sys.modules,modules):
            visual,music,errors=batch.initialize_analyzers(self.cfg,{})
        self.assertEqual(len(errors),1)
        self.assertIs(music,self.music)
        self.process(visual)
        self.assertEqual(self.music.calls,1)

    def test_changed_source_cannot_reuse_review_even_on_export(self):
        self.process()
        batch.import_reviews(self.db,self.review_file(),self.cfg["policy_version"])
        old_id=self.row()["asset_id"]
        with self.video.open("ab") as handle:
            handle.write(b"changed bytes")
        record=batch.make_record(self.db,self.row(),self.cfg,self.sigs)
        self.assertFalse(record["playback_eligible"])
        self.assertFalse(record["review"]["applicable"])
        batch.scan(self.db,self.cfg)
        self.assertNotEqual(self.row()["asset_id"],old_id)
        self.assertEqual(batch.make_record(self.db,self.row(),self.cfg,self.sigs)["review"]["decision"],"PENDING")

    def test_review_csv_validates_entire_file_before_mutation(self):
        path=self.review_file()
        with path.open("a") as handle:
            handle.write(self.row()["asset_id"]+",INVALID,Reviewer,partial,Invalid,fixture-policy-1\n")
        with self.assertRaises(ValueError):
            batch.import_reviews(self.db,path,self.cfg["policy_version"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0],0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM review_audit").fetchone()[0],0)
        path.write_text("wrong,columns\n1,2\n")
        with self.assertRaises(ValueError):
            batch.import_reviews(self.db,path,self.cfg["policy_version"])

    def test_export_includes_failed_and_pending_rows(self):
        (self.source/"bad.mp4").write_bytes(b"not a video")
        batch.scan(self.db,self.cfg)
        rows=self.db.execute("SELECT * FROM assets WHERE active=1 ORDER BY ordinal").fetchall()
        bad=next(r for r in rows if r["path"].endswith("bad.mp4"))
        batch.process_asset(self.db,bad,self.cfg,self.sigs,self.visual,self.music)
        with contextlib.redirect_stdout(io.StringIO()):
            batch.export(self.db,self.cfg,self.sigs)
        records=[json.loads(line) for line in (self.out/"catalog.jsonl").read_text().splitlines()]
        self.assertEqual(len(records),2)
        self.assertFalse(any(r["playback_eligible"] for r in records))
        self.assertEqual({r["stages"]["probe"]["status"] for r in records},{"pending","error"})
        from openpyxl import load_workbook
        book=load_workbook(self.out/"unified_review.xlsx",read_only=True)
        self.assertEqual(len(list(book.active.rows)),3)
        book.close()

    def test_manifest_partitions_without_rehash_and_checks_assigned_stats(self):
        asset=dict(self.row())
        manifest=self.root/"inventory.jsonl"
        manifest.write_text(json.dumps({k:asset[k] for k in ("path","asset_id","size","mtime_ns","ordinal","batch")})+"\n")
        self.cfg.update(inventory_manifest=str(manifest),worker_count=2,worker_index=int(asset["asset_id"],16)%2)
        with patch.object(batch,"file_hash",side_effect=AssertionError("must not rehash")):
            self.assertEqual(batch.scan(self.db,self.cfg),1)
        self.cfg["worker_index"]=1-self.cfg["worker_index"]
        self.assertEqual(batch.scan(self.db,self.cfg),0)
        self.cfg["worker_index"]=1-self.cfg["worker_index"]
        with patch.object(batch,"file_hash",return_value="f"*64):
            with self.assertRaises(ValueError):
                batch.scan(self.db,self.cfg,verify=True)
        self.video.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            batch.scan(self.db,self.cfg)

    def test_full_hash_check_detects_same_size_same_mtime_change(self):
        before=self.video.stat(); old=self.row()["asset_id"]
        data=bytearray(self.video.read_bytes()); data[-1]^=1; self.video.write_bytes(data)
        os.utime(self.video,ns=(before.st_atime_ns,before.st_mtime_ns))
        batch.scan(self.db,self.cfg)
        self.assertEqual(self.row()["asset_id"],old)
        batch.scan(self.db,self.cfg,verify=True)
        self.assertNotEqual(self.row()["asset_id"],old)

    def test_worker_lock_excludes_another_worker(self):
        with batch.single_worker(self.out/"worker.lock"):
            with self.assertRaises(RuntimeError):
                with batch.single_worker(self.out/"worker.lock"):
                    pass


if __name__ == "__main__":
    unittest.main()
