import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("batch_client", Path(__file__).with_name("client.py"))
client = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(client)

class ClientTests(unittest.TestCase):
    def test_discovers_uppercase_extension_and_creates_karaoke_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folders = [root / "one", root / "two"]
            for folder in folders: folder.mkdir()
            source = folders[0] / "Song.MP4"
            source.write_bytes(b"video")
            (folders[0] / "nested").mkdir()
            (folders[0] / "nested" / "ignored.mp4").write_bytes(b"video")
            outputs = [folder / "karaoke" for folder in folders]
            with patch.object(client, "INPUT_FOLDERS", folders), patch.object(client, "OUTPUT_FOLDERS", outputs), patch.object(client, "API_TOKEN", "token"), patch.object(client, "run_file", return_value=True) as run:
                run.side_effect = lambda _session, _source, outdir: outdir.mkdir(parents=True, exist_ok=True) or True
                self.assertEqual(client.main(), 0)
                run.assert_called_once_with(unittest.mock.ANY, source, outputs[0])
            self.assertTrue(outputs[0].is_dir())

    def test_rejects_case_insensitive_stem_collision(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); folders = [root / "one", root / "two"]
            for folder in folders: folder.mkdir()
            sources = [folders[0] / "Song.mp4", folders[0] / "song.MP4"]
            with patch.object(client, "INPUT_FOLDERS", folders), patch.object(client, "OUTPUT_FOLDERS", [f / "karaoke" for f in folders]), patch.object(client, "API_TOKEN", "token"), patch.object(client.Path, "iterdir", side_effect=[iter(sources), iter(())]), patch.object(client.requests, "Session") as session:
                self.assertEqual(client.main(), 1)
                session.assert_not_called()

if __name__ == "__main__": unittest.main()
