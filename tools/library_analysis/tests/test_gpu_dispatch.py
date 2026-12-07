"""GPU orchestration fixtures; no GPU kernels, model loads or model downloads."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import gpu_dispatch as dispatch


def stage(db, asset_id, status="complete", attempts=1):
    with db:
        db.execute("INSERT OR REPLACE INTO stages VALUES(?,?,?,?,?,?,?,?,?)",
                   (asset_id,"music","fixture-sig",status,"{}",None,attempts,1.0,"2026-11-25T00:00:00+00:00"))


class FakeProcess:
    def __init__(self, running=False):
        self.returncode=None if running else 1
        self.terminated=False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated=True
        self.returncode=-15

    def kill(self):
        self.terminated=True
        self.returncode=-9

    def wait(self, timeout=None):
        return self.returncode


class DispatchTests(unittest.TestCase):
    def test_partition_all_2501_assets_and_deduplicate(self):
        hashes=[f"{i:064x}" for i in range(2501)]
        groups=dispatch.partition_assets(hashes+hashes[:50],2)
        self.assertEqual(len(groups[0])+len(groups[1]),2501)
        self.assertEqual(groups[0]|groups[1],set(hashes))
        self.assertFalse(groups[0]&groups[1])
        self.assertEqual([len(g) for g in groups],[1251,1250])

    def test_saved_second_gpu_work_survives_one_gpu_resume_and_review(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); worker1=root/"workers"/"worker_01"
            worker1.mkdir(parents=True)
            with contextlib.closing(dispatch.batch.connect(worker1/"progress.sqlite3")) as worker:
                stage(worker,"a"*64)
            with contextlib.closing(dispatch.batch.connect(root/"progress.sqlite3")) as master:
                master.execute("INSERT INTO reviews VALUES(?,?,?,?,?,?,?)",
                               ("a"*64,"policy","APPROVED","Reviewer","full_video_and_audio","Fixture","date"))
                master.commit()
                dispatch.merge_saved_workers(root,master)
                self.assertEqual(master.execute("SELECT COUNT(*) FROM stages").fetchone()[0],1)
                self.assertEqual(master.execute("SELECT decision FROM reviews").fetchone()[0],"APPROVED")
                with contextlib.closing(dispatch.batch.connect(root/"new-worker.sqlite3")) as new_worker:
                    dispatch.transfer_stages(master,new_worker,dispatch.partition_assets(["a"*64],1)[0])
                    self.assertEqual(new_worker.execute("SELECT status FROM stages").fetchone()[0],"complete")

    def test_same_second_retry_result_is_not_lost(self):
        with tempfile.TemporaryDirectory() as directory:
            with contextlib.closing(dispatch.batch.connect(Path(directory)/"from.sqlite3")) as source, \
                 contextlib.closing(dispatch.batch.connect(Path(directory)/"to.sqlite3")) as target:
                stage(source,"a"*64,"complete",2);stage(target,"a"*64,"error",1)
                dispatch.transfer_stages(source,target)
                row=target.execute("SELECT status,attempts FROM stages").fetchone()
                self.assertEqual(tuple(row),("complete",2))

    def config(self, root):
        source=root/"media"; source.mkdir(); (source/"fixture.mp4").write_bytes(b"fixture bytes")
        taxonomy=root/"taxonomy.json";taxonomy.write_text("{}")
        cfg={"source_folder":str(source),"output_folder":str(root/"reports"),
             "temp_folder":str(root/"tmp"),"taxonomy_file":str(taxonomy),
             "recursive":False,"extensions":[".mp4"],"batch_size":1000,
             "max_attempts":3,"policy_version":"fixture-policy",
             "visual":{"nudenet":{"model_path":"unused","device":"cuda:0"},
                       "violence":{"model_dir":"unused","device":"cuda:0"}},
             "music":{"clap_model_path":"unused","device":"cuda:0","torch_threads":2}}
        path=root/"config.json";path.write_text(json.dumps(cfg));return path

    def test_command_has_no_all_library_cap_and_early_failure_stays_ineligible(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);config=self.config(root)
            processes=[FakeProcess(),FakeProcess()]
            with patch.object(dispatch.subprocess,"Popen",side_effect=processes) as launch, \
                 patch.object(dispatch.batch,"signatures",return_value={"probe":"p","visual":"v","music":"m"}), \
                 contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                code=dispatch.main(["--config",str(config),"--gpus","0,1"])
            self.assertEqual(code,1)
            for index,call in enumerate(launch.call_args_list):
                self.assertNotIn("--limit",call.args[0])
                self.assertEqual(call.kwargs["env"]["CUDA_VISIBLE_DEVICES"],str(index))
                cfg_path=Path(call.args[0][-1]);cfg=json.loads(cfg_path.read_text())
                self.assertEqual(cfg["worker_count"],2)
                self.assertEqual(cfg["music"]["device"],"cuda:0")
            records=[json.loads(line) for line in (root/"reports"/"catalog.jsonl").read_text().splitlines()]
            self.assertEqual(len(records),1)
            self.assertFalse(records[0]["playback_eligible"])
            self.assertEqual(records[0]["status"],"INCOMPLETE")

    def test_interrupt_terminates_all_children(self):
        with tempfile.TemporaryDirectory() as directory:
            config=self.config(Path(directory));processes=[FakeProcess(True),FakeProcess(True)]
            with patch.object(dispatch.subprocess,"Popen",side_effect=processes), \
                 patch.object(dispatch.time,"sleep",side_effect=KeyboardInterrupt), \
                 contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(KeyboardInterrupt):
                    dispatch.main(["--config",str(config),"--gpus","0,1"])
            self.assertTrue(all(process.terminated for process in processes))


if __name__ == "__main__":
    unittest.main()
