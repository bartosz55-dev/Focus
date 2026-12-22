import _sandbox  # noqa: F401  (keeps tests out of the real home folder)
import unittest
import sys
from pathlib import Path

# Add project root to sys.path
project_root = Path(__file__).parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from scenepack_generator import ScenePackGenerator


class TestCLIScenePackGeneratorLogic(unittest.TestCase):

    def setUp(self):
        self.generator = ScenePackGenerator(frame_skip=15)

    def test_cli_merge_intervals_empty(self):
        result = self.generator.merge_intervals([], padding_before=2.0, padding_after=2.0, duration=100.0)
        self.assertEqual(result, [])

    def test_cli_merge_intervals_single(self):
        result = self.generator.merge_intervals([10.0], padding_before=2.0, padding_after=2.0, duration=100.0)
        self.assertEqual(result, [(8.0, 12.0)])

    def test_cli_merge_intervals_gap_bridging(self):
        result = self.generator.merge_intervals([10.0, 11.0, 12.0], padding_before=2.0, padding_after=2.0, duration=100.0, max_gap_tolerance=1.5)
        self.assertEqual(result, [(8.0, 14.0)])

    def test_cli_merge_intervals_boundary_clamping(self):
        result1 = self.generator.merge_intervals([1.0], padding_before=3.0, padding_after=1.0, duration=100.0)
        self.assertEqual(result1, [(0.0, 2.0)])

    def test_thumbnail_folder_is_made_on_demand_and_old_ones_go(self):
        """Every command used to leave a folder behind, and nothing ever removed them."""
        import io
        import json
        import os
        import tempfile
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from PIL import Image
        from scenepack_generator import JsonStreamQueueProxy

        with tempfile.TemporaryDirectory() as tmp, patch.object(tempfile, "tempdir", tmp), redirect_stdout(io.StringIO()) as out:
            for name, age_days in (("focus_thumbs_old", 3), ("focus_thumbs_today", 0), ("somebody_elses", 30)):
                folder = Path(tmp) / name
                folder.mkdir()
                (folder / "clip.jpg").write_bytes(b"x")
                stamp = folder.stat().st_mtime - age_days * 86400
                os.utime(folder, (stamp, stamp))
            proxy = JsonStreamQueueProxy()
            proxy.put(("progress", 0.5, "working"))
            self.assertEqual(len(os.listdir(tmp)), 3)
            proxy.put(("show_review_checklist", ([(1.0, 2.0, 0.5)], [Image.new("RGB", (16, 9))])))
            clip = json.loads(out.getvalue().splitlines()[-1])["clips"][0]
            self.assertTrue(Path(clip["thumb_path"]).is_file())
            self.assertEqual(sorted(os.listdir(tmp)), sorted(["focus_thumbs_today", "somebody_elses", Path(clip["thumb_path"]).parent.name]))

    def test_json_stream_queue_proxy(self):
        """Verify JsonStreamQueueProxy emits valid JSON lines to stdout."""
        from scenepack_generator import JsonStreamQueueProxy
        import io
        from contextlib import redirect_stdout

        proxy = JsonStreamQueueProxy()
        buf = io.StringIO()
        with redirect_stdout(buf):
            proxy.put(("progress", 0.5, "Testing progress..."))
            proxy.put(("log", "Sample log message"))
            proxy.put(("episode_progress", (1, 10, "Episode 1.mp4", 0.75, 0.075)))
            proxy.put(("error", "Fatal error occurred"))

        output = buf.getvalue().strip().split("\n")
        self.assertEqual(len(output), 4)

        import json
        ev1 = json.loads(output[0])
        self.assertEqual(ev1["type"], "progress")
        self.assertEqual(ev1["val"], 0.5)

        ev2 = json.loads(output[1])
        self.assertEqual(ev2["type"], "log")
        self.assertEqual(ev2["message"], "Sample log message")

        ev3 = json.loads(output[2])
        self.assertEqual(ev3["type"], "episode_progress")
        self.assertEqual(ev3["cur"], 1)
        self.assertEqual(ev3["tot"], 10)

        # Test dual ETA forwarding
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            proxy.put(("episode_progress", (2, 10, "Episode 2.mp4", 0.5, 0.15, "1m 30s", "12m 00s")))
        ev_dual = json.loads(buf2.getvalue().strip())
        self.assertEqual(ev_dual["ep_eta"], "1m 30s")
        self.assertEqual(ev_dual["batch_eta"], "12m 00s")

        ev4 = json.loads(output[3])
        self.assertEqual(ev4["type"], "error")
        self.assertEqual(ev4["message"], "Fatal error occurred")

    def test_cli_parser_new_flags(self):
        """Verify new flags: --snap-cuts, --no-snap-cuts, --export-xml, --no-export-xml, --prevent-sleep."""
        import subprocess

        cmd = [
            sys.executable,
            str(project_root / "scenepack_generator.py"),
            "--help"
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        self.assertIn("--snap-cuts", res.stdout)
        self.assertIn("--no-snap-cuts", res.stdout)
        self.assertIn("--export-xml", res.stdout)
        self.assertIn("--no-export-xml", res.stdout)
        self.assertIn("--prevent-sleep", res.stdout)


if __name__ == "__main__":
    unittest.main()
