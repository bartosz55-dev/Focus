"""Rating, filtering and choosing clips, and the character library."""
import _sandbox  # noqa: F401  (keeps tests out of the real home folder)
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import scenepack_analysis as analysis
import scenepack_generator_backend as backend
from scenepack_analysis import ClipReport, select_clips
from scenepack_generator_backend import CharacterLibrary, ScenePackGenerator

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
CLI = Path(backend.__file__).with_name("scenepack_generator.py")


class RecordingQueue(list):
    def put(self, item):
        self.append(item)


def report(score, **values):
    return {**ClipReport(score=score, company="solo").as_dict(), **values}


class TestSelectionRules(unittest.TestCase):
    lengths = [60.0, 60.0, 60.0, 60.0]

    def test_best_clips_keep_the_order_of_the_video(self):
        reports = [report(10), report(90), report(50), report(70)]
        self.assertEqual(select_clips(reports, self.lengths, best_clips=2), [False, True, False, True])
        self.assertEqual(select_clips(reports, self.lengths), [True] * 4)

    def test_best_minutes_fill_the_wanted_length(self):
        reports = [report(90), report(80), report(70), report(60)]
        self.assertEqual(select_clips(reports, [100.0, 50.0, 20.0, 10.0], best_minutes=2.0), [True, False, True, False])
        # One clip longer than the whole limit is better than an empty scenepack
        self.assertEqual(select_clips(reports[:1], [500.0], best_minutes=1.0), [True])

    def test_filters_go_before_the_ranking(self):
        reports = [report(90, company="group"), report(80, text=True), report(70, repeat_of=0), report(60)]
        self.assertEqual(select_clips(reports, self.lengths, best_clips=1, company="solo", skip_text=True, skip_repeats=True), [False, False, False, True])
        reports[2]["together"] = True
        self.assertEqual(select_clips(reports, self.lengths, company="together"), [False, False, True, False])


class TestPictureChecks(unittest.TestCase):
    def picture(self, text="", fill=(255, 255, 255), outline=(0, 0, 0), y=305):
        base = np.random.default_rng(3).integers(40, 200, (12, 20, 3), dtype=np.uint8)
        image = Image.fromarray(cv2.resize(base, (640, 360), interpolation=cv2.INTER_CUBIC))
        if text:
            ImageDraw.Draw(image).text((320, y), text, font=ImageFont.load_default(24), fill=fill, anchor="mm", stroke_width=2, stroke_fill=outline)
        return np.array(image)[:, :, ::-1].copy()

    def test_burned_in_subtitles_are_found(self):
        self.assertTrue(analysis.has_burned_in_text(self.picture("I never said that to you.")))
        self.assertTrue(analysis.has_burned_in_text(self.picture("Where are you going now?", fill=(255, 230, 40))))
        self.assertTrue(analysis.has_burned_in_text(self.picture("Three years earlier, Tokyo", y=30)))

    def test_ordinary_pictures_have_no_text(self):
        self.assertFalse(analysis.has_burned_in_text(self.picture()))
        # A sign in the middle of the scene belongs to the picture
        self.assertFalse(analysis.has_burned_in_text(self.picture("RESTAURANT OPEN TODAY", y=180)))

    def test_fingerprint_survives_scaling_but_not_another_picture(self):
        a = cv2.cvtColor(self.picture(), cv2.COLOR_BGR2GRAY)
        smaller = cv2.resize(a, (320, 180))
        distance = bin(analysis.picture_hash(a) ^ analysis.picture_hash(smaller)).count("1")
        self.assertLessEqual(distance, 2)
        self.assertGreater(bin(analysis.picture_hash(a) ^ analysis.picture_hash(a[:, ::-1])).count("1"), analysis.REPEAT_DISTANCE)
        self.assertIsNone(analysis.picture_hash(np.zeros((360, 640), np.uint8)))


@unittest.skipUnless(HAS_FFMPEG, "needs FFmpeg")
class TestRealClips(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.folder.name)

        def shots(name, seeds, *extra):
            """A video of 3-second shots, every seed gives a different picture."""
            inputs = []
            for seed in seeds:
                blocks = np.random.default_rng(seed).integers(20, 235, (9, 16, 3), dtype=np.uint8)
                picture = cls.dir / f"shot{seed}.png"
                cv2.imwrite(str(picture), cv2.resize(blocks, (640, 360), interpolation=cv2.INTER_CUBIC))
                inputs += ["-loop", "1", "-r", "24", "-t", "3", "-i", str(picture)]
            chain = "".join(f"[{i}:v]" for i in range(len(seeds))) + f"concat=n={len(seeds)}:v=1[v]"
            subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", chain, "-map", "[v]", "-c:v", "libx264",
                            "-preset", "ultrafast", "-pix_fmt", "yuv420p", *extra, str(cls.dir / name)], check=True, stdin=subprocess.DEVNULL)
        shots("ep1.mp4", [1, 2, 3, 4])
        shots("ep2.mp4", [5, 2, 6, 7], "-crf", "34", "-s", "426x240")

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def analyze(self, clips, faces):
        generator = ScenePackGenerator(log_queue=RecordingQueue())
        generator.tolerance = 0.6
        with patch.object(analysis.ClipAnalyzer, "_faces", lambda self, frame: faces(frame)):
            return analysis.analyze_clips(generator, clips, self.dir / "ep1.mp4", np.zeros(128), np.ones(128))

    def test_shots_repeated_in_another_episode_are_marked_once(self):
        one, two = str(self.dir / "ep1.mp4"), str(self.dir / "ep2.mp4")
        clips = [(one, 0.2, 2.8, 0.5), (one, 3.1, 5.9, 0.5), (one, 6.2, 8.8, 0.5), (two, 0.2, 2.8, 0.5), (two, 3.4, 5.8, 0.5), (two, 6.2, 8.8, 0.5)]
        reports = self.analyze(clips, lambda frame: [])
        self.assertEqual([r.repeat_of for r in reports], [None, None, None, None, 1, None])

    def test_company_and_score_follow_the_faces(self):
        me, partner, stranger = np.zeros(128), np.ones(128), np.full(128, -1.0)
        cast = {
            "close": [((60, 460, 260, 260), me)],
            "far": [((60, 300, 100, 260), me)],
            "pair": [((60, 260, 200, 120), me), ((60, 500, 200, 360), partner)],
            "crowd": [((60, 260, 200, 120), me), ((60, 500, 200, 360), stranger)],
            "other": [((60, 460, 260, 260), stranger)],
            "nobody": [],
        }
        result = {}
        for name, faces in cast.items():
            result[name] = self.analyze([(0.5, 2.5, 0.5)], lambda frame, faces=faces: faces)[0]
        self.assertEqual({n: (r.company, r.together) for n, r in result.items()},
                         {"close": ("solo", False), "far": ("solo", False), "pair": ("group", True), "crowd": ("group", False),
                          "other": ("group", False), "nobody": ("unknown", False)})
        self.assertGreater(result["close"].score, result["far"].score)
        self.assertGreater(result["far"].score, result["other"].score)
        self.assertGreater(result["nobody"].score, result["other"].score)

    def test_channel_logo_is_noticed(self):
        rng = np.random.default_rng(1)
        clips = [(self.dir / "tv.mp4", i * 30.0, i * 30.0 + 3) for i in range(10)]
        for logo in (True, False):
            reports = []
            for _ in clips:
                picture = cv2.resize(rng.integers(0, 255, (9, 16), dtype=np.uint8), (640, 360), interpolation=cv2.INTER_CUBIC)
                if logo:
                    cv2.putText(picture, "TV7", (565, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 255, 3)
                reports.append(ClipReport(corners=analysis.corner_edges(picture)))
            analysis._mark_logos(reports, clips)
            self.assertEqual({r.logo for r in reports}, {logo})

    def test_selection_reaches_the_render_and_the_saved_scan(self):
        generator = ScenePackGenerator(log_queue=RecordingQueue())
        intervals = [(0.2, 2.8, 0.5), (3.2, 5.8, 0.5), (6.2, 8.8, 0.5)]
        generator._save_scan_checkpoint(1, 1, "ep1.mp4", intervals, self.dir / "ep1.mp4")
        reports = [ClipReport(score=s, company="solo") for s in (20, 80, 50)]
        with patch.object(generator, "scan_and_prepare", return_value=intervals), \
             patch.object(analysis, "analyze_clips", return_value=reports), \
             patch.object(generator, "extract_and_concat", return_value=Path("x.mp4")) as render:
            generator.generate(self.dir / "ep1.mp4", "face.png", self.dir / "x.mp4", selection={"best_clips": 1})
        self.assertEqual(render.call_args.kwargs["intervals"], [intervals[1]])
        saved = json.loads((generator.app_dir / backend.SCAN_CHECKPOINT_NAME).read_text())["intervals"]
        self.assertEqual([(c["score"], c["selected"]) for c in saved], [(20, False), (80, True), (50, False)])


class TestCharacterLibrary(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        patcher = patch.object(backend, "get_app_support_dir", return_value=self.dir / "app")
        patcher.start()
        self.addCleanup(patcher.stop)
        Image.new("RGB", (64, 64), "red").save(self.dir / "face.png")

    def test_gallery_character_keeps_its_features(self):
        np.savez_compressed(self.dir / "face.npz", encodings=np.zeros((3, 128)))
        image = CharacterLibrary.save("  Łucja Żak ", self.dir / "face.png", "Real Faces")
        self.assertEqual(CharacterLibrary.load(), [{"name": "Łucja Żak", "mode": "Real Faces", "image": str(image)}])
        self.assertEqual(len(ScenePackGenerator(log_queue=RecordingQueue()).load_reference_face(image)), 3)

    def test_saving_again_replaces_and_deleting_removes(self):
        np.savez_compressed(self.dir / "face.npz", encodings=np.zeros((3, 128)))
        CharacterLibrary.save("Marin", self.dir / "face.png", "Anime")
        Image.new("RGB", (32, 32), "blue").save(self.dir / "other.png")
        image = CharacterLibrary.save("marin", self.dir / "other.png", "Anime")
        self.assertEqual([c["name"] for c in CharacterLibrary.load()], ["marin"])
        self.assertFalse(image.with_suffix(".npz").exists())
        self.assertTrue(CharacterLibrary.delete("MARIN"))
        self.assertFalse(CharacterLibrary.delete("MARIN"))
        self.assertEqual(CharacterLibrary.load(), [])

    def test_names_that_look_alike_as_folders_stay_apart(self):
        for name in ("L", "l!", "夜神月", "../../etc"):
            CharacterLibrary.save(name, self.dir / "face.png", "Anime")
        self.assertEqual(len(CharacterLibrary.load()), 4)
        self.assertEqual({p.parent for p in (self.dir / "app" / "characters").glob("*/character.json")},
                         {p for p in (self.dir / "app" / "characters").iterdir()})


class TestCommandLineOptions(unittest.TestCase):
    def test_saved_character_can_be_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            face = Path(tmp) / "f.png"
            Image.new("RGB", (64, 64), "red").save(face)
            run = lambda *a: subprocess.run([sys.executable, str(CLI), *map(str, a)], capture_output=True, text=True, timeout=60)  # noqa: E731
            self.assertEqual(run("--save-character", "Test Person", "-i", face, "--mode", "Anime").returncode, 0)
            self.addCleanup(CharacterLibrary.delete, "Test Person")
            listed = json.loads(run("--list-characters").stdout.splitlines()[-1])["characters"]
            self.assertIn("Test Person", [c["name"] for c in listed])
            self.assertEqual(run("--company", "together", "-v", "x.mp4", "-i", face).returncode, 2)


if __name__ == "__main__":
    unittest.main()
