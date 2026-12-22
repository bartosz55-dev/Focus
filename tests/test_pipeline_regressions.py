"""
End-to-end regression tests. They run the real FFmpeg on small generated videos, because the bugs
covered here were invisible to tests that only looked at command lines.
"""
import _sandbox  # noqa: F401  (keeps tests out of the real home folder)
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np

import scenepack_generator_backend as backend
from scenepack_generator_backend import OperationCancelled, ScenePackGenerator

CLI = Path(backend.__file__).with_name("scenepack_generator.py")
# FFmpeg 6, which earlier versions of Focus shipped and downloaded; many computers still have it
OLD_FFMPEG = CLI.parent / ".bin_cache" / "ffmpeg_static"
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True, stdin=subprocess.DEVNULL)


def probe(path, *args):
    out = subprocess.run(["ffprobe", "-v", "error", "-of", "json", *args, str(path)], capture_output=True, text=True).stdout
    return json.loads(out)


def streams(path, kind):
    return [s for s in probe(path, "-show_streams")["streams"] if s["codec_type"] == kind]


def frame_times(path):
    packets = probe(path, "-select_streams", "v:0", "-show_entries", "packet=pts_time")["packets"]
    return [float(p["pts_time"]) for p in packets]


class RecordingQueue(list):
    def put(self, item):
        self.append(item)


@unittest.skipUnless(HAS_FFMPEG, "needs FFmpeg")
class TestRealRendering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.folder.name)
        tone = "sine=frequency={}:duration=12:sample_rate=48000"
        # Alternating dark and bright "shots" of 3 seconds, a Japanese and an English track
        ffmpeg("-f", "lavfi", "-i", "color=c=0x202020:s=320x180:r=24000/1001:d=12", "-f", "lavfi", "-i", tone.format(440),
               "-f", "lavfi", "-i", tone.format(880), "-vf", "geq=lum='if(mod(floor(T/3),2),200,50)':cb=128:cr=128",
               "-map", "0:v", "-map", "1:a", "-map", "2:a", "-metadata:s:a:0", "language=jpn", "-metadata:s:a:1", "language=eng",
               "-c:v", "libx264", "-preset", "ultrafast", "-g", "48", "-c:a", "aac", cls.dir / "episode1.mkv")
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=6", "-f", "lavfi", "-i", tone.format(660), "-t", "6",
               "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", cls.dir / "episode2.mp4")
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=24000/1001:d=6", "-c:v", "libx264", "-preset", "ultrafast", cls.dir / "silent.mp4")
        cls.ep1, cls.ep2, cls.silent = cls.dir / "episode1.mkv", cls.dir / "episode2.mp4", cls.dir / "silent.mp4"

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def setUp(self):
        self.queue = RecordingQueue()
        self.generator = ScenePackGenerator(log_queue=self.queue)

    def render(self, name, intervals, source=None, **options):
        options.setdefault("export_timeline_xml", False)
        return self.generator.extract_and_concat(source or self.ep1, intervals, self.dir / name, **options)

    def test_joined_clips_have_no_gaps_and_equally_long_sound(self):
        intervals = [(0.31 + i * 0.7, 0.31 + i * 0.7 + 0.5, 0.5) for i in range(12)]
        installed = self.generator.ffmpeg_path
        binaries = [installed] + ([OLD_FFMPEG] if OLD_FFMPEG.exists() else [])
        for binary, name in [(binary, name) for binary in binaries for name in ("cadence.mp4", "cadence.mkv")]:
            with self.subTest(name, ffmpeg=str(binary)):
                self.generator.ffmpeg_path = binary
                out = self.render(name, intervals)
                times = frame_times(out)
                steps = np.diff(times)
                self.assertEqual(len(times), 12 * 12)
                self.assertLess(np.abs(steps - 1001 / 24000).max(), 0.0011)
                samples = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-map", "0:a:0", "-ac", "1", "-f", "s16le", "-"],
                                         capture_output=True).stdout
                # FFmpeg 6 also plays the encoder's padding at the very end, less than two AAC frames
                self.assertAlmostEqual(len(samples) / 2 / 48000, 144 * 1001 / 24000, delta=0.03 if binary == installed else 0.043)

    def test_broken_sound_encoder_is_reported_and_leaves_nothing_behind(self):
        start_encoder = backend.SoundtrackEncoder.__init__

        def start_and_kill(encoder, *args):
            start_encoder(encoder, *args)
            encoder.process.kill()

        intervals = [(1.0, 2.0, 0.5), (3.0, 4.0, 0.5)]
        with patch.object(backend.SoundtrackEncoder, "__init__", start_and_kill):
            with self.assertRaisesRegex(RuntimeError, "Encoding the sound failed"):
                self.render("no_sound.mp4", intervals)
        self.assertFalse((self.dir / "no_sound.mp4").exists())
        self.assertIsNotNone(self.render("no_sound.mp4", intervals))
        self.assertEqual(list(self.dir.glob("scenepack_tmp_*")), [])

    def rendered_clips(self):
        """Counts the clips FFmpeg really encodes from now on."""
        encoded, run = [], self.generator.run_subprocess

        def record(cmd, **kwargs):
            if "-video_track_timescale" in cmd:
                encoded.append(cmd)
            return run(cmd, **kwargs)
        patcher = patch.object(self.generator, "run_subprocess", record)
        patcher.start()
        self.addCleanup(patcher.stop)
        return encoded

    def test_interrupted_render_continues_with_the_finished_clips(self):
        intervals = [(float(i), i + 0.8, 0.5) for i in range(10)]
        reference = self.render("whole.mp4", intervals)
        encoded = self.rendered_clips()
        with patch.object(backend, "write_concat_list", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                self.render("resumed.mp4", intervals)
        job = backend.find_unfinished_render(self.generator.app_dir)
        self.assertEqual((job["done"], job["total"], job["output"]), (10, 10, str(self.dir / "resumed.mp4")))
        # One clip was only half written when the power went
        victim = next(Path(cmd[-1]) for cmd in encoded if 3 < float(cmd[cmd.index("-ss") + 1]) < 5)
        victim.write_bytes(victim.read_bytes()[:500])

        encoded.clear()
        changed = intervals[:-1] + [(9.0, 9.5, 0.5)]
        out = self.render("resumed.mp4", changed)
        self.assertEqual(len(encoded), 2)  # the damaged and the changed one
        self.assertAlmostEqual(float(probe(out, "-show_format")["format"]["duration"]),
                               float(probe(reference, "-show_format")["format"]["duration"]) - 0.3, delta=0.06)
        self.assertEqual(list(self.dir.glob("scenepack_tmp_*")), [])
        self.assertIsNone(backend.find_unfinished_render(self.generator.app_dir))

    def test_other_settings_never_reuse_old_clips(self):
        intervals = [(1.0, 2.0, 0.5), (4.0, 5.0, 0.5)]
        with patch.object(backend, "write_concat_list", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                self.render("setting.mp4", intervals)
        encoded = self.rendered_clips()
        self.render("setting.mp4", intervals, aspect_ratio="9:16 Vertical (Auto-Track)")
        self.assertEqual(len(encoded), 2)

    def test_cancel_removes_clips_but_closing_the_app_keeps_them(self):
        for keep in (False, True):
            generator = ScenePackGenerator(log_queue=RecordingQueue())
            original = generator.run_subprocess

            def cancel_when_joining(cmd, **kwargs):
                if "concat" in cmd:
                    generator.cancel(keep_finished=keep)
                return original(cmd, **kwargs)
            with patch.object(generator, "run_subprocess", cancel_when_joining), self.assertRaises(OperationCancelled):
                generator.extract_and_concat(self.ep1, [(1.0, 2.0, 0.5), (3.0, 4.0, 0.5)], self.dir / "stop.mp4", video_codec="h264")
            self.assertEqual(backend.find_unfinished_render(generator.app_dir) is not None, keep)
        # The second attempt found clips of an interrupted one; cancelling it must not destroy them
        generator = ScenePackGenerator(log_queue=RecordingQueue())
        with patch.object(backend, "write_concat_list", side_effect=lambda *_: generator.cancel()), self.assertRaises(OperationCancelled):
            generator.extract_and_concat(self.ep1, [(1.0, 2.0, 0.5), (3.0, 4.0, 0.5)], self.dir / "stop.mp4", video_codec="h264")
        self.assertEqual(backend.find_unfinished_render(generator.app_dir)["done"], 2)
        backend.discard_unfinished_render(generator.app_dir)
        self.assertEqual(list(self.dir.glob("scenepack_tmp_*")), [])

    def test_full_disk_is_reported_before_and_during_the_render(self):
        usage = shutil.disk_usage(self.dir)
        with patch.object(backend.shutil, "disk_usage", return_value=usage._replace(free=1000)):
            with self.assertRaisesRegex(backend.DiskFullError, "Not enough disk space"):
                self.render("full.mp4", [(1.0, 5.0, 0.5)])
        run = self.generator.run_subprocess

        def out_of_space(cmd, **kwargs):
            if "-video_track_timescale" in cmd and "-ss" in cmd and float(cmd[cmd.index("-ss") + 1]) > 5:
                return subprocess.CompletedProcess(cmd, 1, "", "av_interleaved_write_frame(): No space left on device")
            return run(cmd, **kwargs)
        with patch.object(self.generator, "run_subprocess", out_of_space):
            with self.assertRaisesRegex(backend.DiskFullError, "finished clips are kept"):
                self.render("full.mp4", [(float(i), i + 0.5, 0.5) for i in range(10)])
        self.assertGreater(backend.find_unfinished_render(self.generator.app_dir)["done"], 0)
        self.render("full.mp4", [(float(i), i + 0.5, 0.5) for i in range(10)])

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0, "folder permissions")
    def test_unwritable_folder_is_reported_before_the_work(self):
        folder = self.dir / "readonly"
        folder.mkdir()
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        encoded = self.rendered_clips()
        with self.assertRaisesRegex(RuntimeError, "Cannot write to"):
            self.render("readonly/x.mp4", [(1.0, 2.0, 0.5)])
        self.assertEqual(encoded, [])

    @unittest.skipIf(os.name == "nt", "Windows does not let go of a file in use")
    def test_unplugged_disks_are_named_and_nothing_is_lost(self):
        source, away = self.dir / "usb.mkv", self.dir / "away.mkv"
        shutil.copy2(self.ep1, source)
        intervals = [(float(i), i + 0.8, 0.5) for i in range(10)]
        run = self.generator.run_subprocess

        def unplug(cmd, **kwargs):
            if "-video_track_timescale" in cmd and float(cmd[cmd.index("-ss") + 1]) > 6:
                with contextlib.suppress(FileNotFoundError):  # several clips render at once
                    source.rename(away)
            return run(cmd, **kwargs)
        with patch.object(self.generator, "run_subprocess", unplug), self.assertRaisesRegex(RuntimeError, "usb.mkv.*no longer available"):
            self.render("unplugged.mp4", intervals, source=source)
        self.assertFalse((self.dir / "unplugged.mp4").exists())
        away.rename(source)
        encoded = self.rendered_clips()
        self.render("unplugged.mp4", intervals, source=source)
        self.assertLess(len(encoded), 10)

    def test_size_limit_lowers_the_bitrate_and_then_splits(self):
        source = self.dir / "noise.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=20,noise=alls=12:allf=t", "-f", "lavfi", "-i", "sine=frequency=440:duration=20",
               "-f", "lavfi", "-i", "sine=frequency=880:duration=20", "-map", "0", "-map", "1", "-map", "2",
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-c:a", "aac", source)
        intervals = [(float(i * 2), i * 2 + 1.5, 0.5) for i in range(10)]
        limit = 0.0025
        out = self.render("phone.mp4", intervals, source=source, max_size_gb=limit, audio_track_index=-1)
        self.assertEqual(self.generator.last_outputs, [out])
        self.assertLess(out.stat().st_size, limit * 1e9)
        self.assertEqual(len(streams(out, "audio")), 1)

        self.render("small.mp4", intervals, source=source, max_size_gb=0.0006, export_timeline_xml=True)
        parts = self.generator.last_outputs
        self.assertEqual([p.name for p in parts], [f"small_part{n}.mp4" for n in range(1, len(parts) + 1)])
        self.assertGreater(len(parts), 1)
        self.assertEqual(sum(len(frame_times(p)) for p in parts), 10 * 36)
        for part in parts:
            sound = float(streams(part, "audio")[0]["duration"])
            self.assertAlmostEqual(sound, float(streams(part, "video")[0]["duration"]), delta=0.03)
            self.assertLess(part.stat().st_size, 0.0006e9 * 1.05)
            self.assertTrue(part.with_suffix(".edl").exists())

    def test_size_limit_holds_for_encoders_that_miss_the_bitrate(self):
        source = self.dir / "noisy.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=12,noise=alls=12:allf=t", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", source)
        intervals = [(float(i * 2), i * 2 + 1.5, 0.5) for i in range(6)]
        encoded = self.rendered_clips()
        out = self.render("av1.mp4", intervals, source=source, max_size_gb=0.0015, video_codec="av1")
        bitrates = [cmd[cmd.index("-b:v") + 1] for cmd in encoded]
        self.assertEqual(len(self.generator.last_outputs), 1, ([p.stat().st_size for p in self.generator.last_outputs], bitrates))
        self.assertLess(out.stat().st_size, 1.5e6)
        for file in (out, self.render("av1_quality.mkv", intervals[:2], source=source, video_codec="av1")):
            self.assertEqual([s["codec_name"] for s in streams(file, "video")], ["av1"])
        self.assertEqual(len(frame_times(out)), 6 * 36)

    def test_black_bars_missing_from_one_sample_are_not_cropped(self):
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x240:r=24:d=10", "-vf",
               "drawbox=y=0:h=40:c=black:t=fill:enable='lt(t,8)',drawbox=y=200:h=40:c=black:t=fill:enable='lt(t,8)'",
               "-c:v", "libx264", "-preset", "ultrafast", self.dir / "bars_until_8s.mp4")
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x240:r=24:d=10", "-vf", "drawbox=y=0:h=40:c=black:t=fill,drawbox=y=200:h=40:c=black:t=fill",
               "-c:v", "libx264", "-preset", "ultrafast", self.dir / "bars.mp4")
        self.assertEqual(self.generator._detect_letterbox_crop(self.dir / "bars_until_8s.mp4"), "")
        self.assertIn(":160:", self.generator._detect_letterbox_crop(self.dir / "bars.mp4"))

    def test_blurred_background_contains_only_the_vertical_picture(self):
        out = self.render("blur.mp4", [(1.0, 2.0, 0.5)], aspect_ratio="9:16 Blurred Background")
        self.assertEqual([(s["width"], s["height"]) for s in streams(out, "video")], [(102, 180)])

    def test_episodes_with_different_size_and_rate_share_one_picture_format(self):
        out = self.render("mixed.mp4", [(str(self.ep2), 1.0, 4.0, 0.5), (str(self.ep1), 1.0, 2.0, 0.5)], source=self.ep2)
        log = subprocess.run(["ffmpeg", "-i", str(out), "-map", "0:v", "-vf", "showinfo", "-f", "null", "-"], capture_output=True, text=True).stderr
        self.assertEqual(set(re.findall(r" s:(\d+x\d+) ", log)), {"640x360"})
        self.assertEqual(len(frame_times(out)), 100)

    def test_episode_without_sound_becomes_silent_instead_of_muting_the_file(self):
        out = self.render("silent_first.mp4", [(str(self.silent), 0.0, 1.0, 0.5), (str(self.ep1), 0.0, 1.0, 0.5)], source=self.silent)
        self.assertEqual(len(streams(out, "audio")), 1)

    def test_audio_track_choice_survives_a_failed_hardware_decode(self):
        real = self.generator.run_subprocess

        def no_hardware(cmd, **kwargs):
            if "-hwaccel" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "no hardware")
            return real(cmd, **kwargs)

        with patch.object(self.generator, "_get_hwaccel_args", return_value=["-hwaccel", "auto"]), \
             patch.object(self.generator, "run_subprocess", side_effect=no_hardware):
            out = self.render("track.mkv", [(1.0, 2.0, 0.5)], audio_track_index=1)
        self.assertEqual([s["tags"]["language"] for s in streams(out, "audio")], ["eng"])

    def test_clips_do_not_inherit_the_chapters_of_the_episode(self):
        (self.dir / "chapters.txt").write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1\nSTART=0\nEND=12\ntitle=Part A\n")
        ffmpeg("-i", self.ep1, "-i", self.dir / "chapters.txt", "-map", "0", "-map_metadata", "1", "-c", "copy", self.dir / "chaptered.mkv")
        self.render("chaptered_out.mp4", [(2.0, 3.0, 0.5)], source=self.dir / "chaptered.mkv", export_clips_folder=True)
        clip = probe(self.dir / "chaptered_out_clips" / "Scene_001.mp4", "-show_streams", "-show_chapters")
        self.assertEqual([s["codec_type"] for s in clip["streams"]], ["video", "audio"])
        self.assertEqual(clip["chapters"], [])

    def test_all_audio_tracks_keep_their_language(self):
        out = self.render("multi.mkv", [(1.0, 2.0, 0.5)], audio_track_index=-1)
        self.assertEqual([s["tags"]["language"] for s in streams(out, "audio")], ["jpn", "eng"])

    def test_missing_audio_track_falls_back_to_the_first(self):
        out = self.render("missing.mkv", [(1.0, 2.0, 0.5)], audio_track_index=7)
        self.assertEqual([s["tags"]["language"] for s in streams(out, "audio")], ["jpn"])

    def test_reports_the_file_that_was_really_written(self):
        out = self.render("master.mp4", [(1.0, 1.5, 0.5)], video_codec="prores")
        self.assertEqual(out.name, "master.mov")
        self.assertTrue(out.exists())

    def test_refuses_to_overwrite_a_source_video(self):
        source = self.dir / "precious.mp4"
        shutil.copy(self.ep2, source)
        before = source.read_bytes()
        with self.assertRaisesRegex(ValueError, "source video"):
            self.generator.extract_and_concat(source, [(1.0, 2.0, 0.5)], source)
        self.assertEqual(source.read_bytes(), before)

    def test_unreadable_clips_are_reported_and_left_out_of_the_timeline(self):
        out = self.render("partial.mp4", [(1.0, 2.0, 0.5), (500.0, 501.0, 0.5), (3.0, 4.0, 0.5)], export_timeline_xml=True)
        self.assertTrue(any("left out" in str(item) for item in self.queue))
        self.assertEqual(len((self.dir / "partial_chapters.txt").read_text().splitlines()), 2)
        self.assertEqual(len(frame_times(out)), 48)
        with self.assertRaisesRegex(RuntimeError, "None of the 1 clip"):
            self.render("nothing.mp4", [(500.0, 501.0, 0.5)])
        with self.assertRaisesRegex(FileNotFoundError, "Is the drive connected"):
            self.render("nothing.mp4", [(1.0, 2.0, 0.5)], source=self.dir / "unplugged.mkv")
        self.assertEqual(list(self.dir.glob("scenepack_tmp_*")), [])

    def test_cancel_stops_at_once_and_leaves_nothing_behind(self):
        started = []
        real = self.generator.run_subprocess

        def counting(cmd, **kwargs):
            started.append(cmd)
            return real(cmd, **kwargs)

        with patch.object(self.generator, "run_subprocess", side_effect=counting):
            result = {}

            def work():
                try:
                    self.render("cancelled.mp4", [(i % 4, i % 4 + 2.0, 0.5) for i in range(60)], source=self.ep2)
                except Exception as e:
                    result["error"] = e

            thread = threading.Thread(target=work)
            thread.start()
            deadline = time.time() + 20
            while sum("-ss" in c for c in started) < 3 and time.time() < deadline:
                time.sleep(0.02)
            self.generator.cancel()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(result["error"], OperationCancelled)
        self.assertLess(sum("-ss" in c for c in started), 60)
        self.assertFalse((self.dir / "cancelled.mp4").exists())
        self.assertEqual(list(self.dir.glob("scenepack_tmp_*")), [])

    def test_finds_camera_cuts(self):
        cuts = self.generator._detect_scene_cuts(self.ep1)
        self.assertEqual([round(c, 1) for c in cuts], [3.0, 6.0, 9.0])

    def test_scan_uses_real_time_with_variable_frame_rate(self):
        ffmpeg("-f", "lavfi", "-i", "color=c=black:s=320x180:r=5:d=6", "-c:v", "libx264", "-video_track_timescale", "60000", self.dir / "slow.mp4")
        ffmpeg("-f", "lavfi", "-i", "color=c=white:s=320x180:r=60:d=6", "-c:v", "libx264", "-video_track_timescale", "60000", self.dir / "fast.mp4")
        (self.dir / "vfr.txt").write_text("file 'slow.mp4'\nfile 'fast.mp4'\n")
        ffmpeg("-f", "concat", "-i", self.dir / "vfr.txt", "-c", "copy", self.dir / "vfr.mp4")

        def bright_is_a_face(image, **_):
            return [(10, 60, 60, 10)] if image.mean() > 128 else []

        self.generator.frame_skip = 6
        with patch.object(backend, "safe_face_locations", side_effect=bright_is_a_face), \
             patch.object(backend, "safe_face_encodings", return_value=[np.zeros(128)]), \
             patch.object(self.generator, "_locate_real_faces", side_effect=lambda small, rgb, tls: bright_is_a_face(rgb)):
            scenes = self.generator.find_scenes(self.dir / "vfr.mp4", None, 0.0, 0.0)
        self.assertEqual(len(scenes), 1)
        self.assertAlmostEqual(scenes[0][0], 6.0, delta=0.3)
        self.assertGreater(scenes[0][1], 11.5)


@unittest.skipUnless(HAS_FFMPEG, "needs FFmpeg")
class TestCommandLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.folder.name)
        cls.video = cls.dir / "clip.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=25:d=8", "-c:v", "libx264", "-preset", "ultrafast", cls.video)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def run_cli(self, *args):
        result = subprocess.run([sys.executable, str(CLI), *map(str, args), "--json-stream"], capture_output=True, text=True, timeout=90)
        return result, [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]

    def intervals_file(self, clips):
        path = self.dir / "clips.json"
        path.write_text(json.dumps(clips))
        return path

    def test_gallery_scan_exists_for_the_native_app(self):
        result, events = self.run_cli("-v", self.video, "--mode", "Anime", "--gallery-scan")
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        self.assertEqual([e["type"] for e in events if e["type"] == "gallery_results"], ["gallery_results"])

    def test_empty_clip_list_is_an_error(self):
        result, events = self.run_cli("-v", self.video, "-o", self.dir / "x.mp4", "--intervals-json-file", self.intervals_file([]))
        self.assertEqual(result.returncode, 1)
        self.assertEqual([e["type"] for e in events if e["type"] in ("error", "render_complete")], ["error"])

    @unittest.skipUnless(os.name == "posix", "POSIX signals")
    def test_termination_cleans_up(self):
        clips = [{"source": str(self.video), "start": i % 4, "end": i % 4 + 4, "avg_x": 0.5} for i in range(80)]
        process = subprocess.Popen(
            [sys.executable, str(CLI), "-v", str(self.video), "-o", str(self.dir / "t.mp4"), "--json-stream",
             "--intervals-json-file", str(self.intervals_file(clips))], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 40
        while not list(self.dir.glob("scenepack_tmp_*/clip_*")) and time.time() < deadline:
            time.sleep(0.05)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(15), -signal.SIGTERM)
        self.assertEqual(list(self.dir.glob("scenepack_tmp_*")), [])

    @unittest.skipUnless(os.name == "posix", "POSIX signals")
    def test_render_can_be_resumed_after_the_app_went_away(self):
        clips = [{"source": str(self.video), "start": i % 4 + i / 100, "end": i % 4 + 2, "avg_x": 0.5} for i in range(16)]
        process = subprocess.Popen(
            [sys.executable, str(CLI), "-v", str(self.video), "-o", str(self.dir / "r.mp4"), "--json-stream",
             "--intervals-json-file", str(self.intervals_file(clips))], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 40
        while len(list(self.dir.glob("scenepack_tmp_*/clip_*.json"))) < 3 and time.time() < deadline:
            time.sleep(0.02)
        process.send_signal(signal.SIGHUP)
        self.assertEqual(process.wait(15), -signal.SIGHUP)
        job = self.run_cli("--unfinished")[1][0]["job"]
        self.assertGreaterEqual(job["done"], 3)
        self.assertEqual(job["total"], 16)
        away = self.video.with_name("away.mp4")
        self.video.rename(away)
        result, events = self.run_cli("--resume")
        self.assertIn("not found", [e for e in events if e["type"] == "error"][0]["message"])
        away.rename(self.video)
        result, events = self.run_cli("--resume")
        done = [e for e in events if e["type"] == "render_complete"]
        self.assertEqual([e["parts"] for e in done], [[str(self.dir.resolve() / "r.mp4")]], result.stderr[-500:])
        self.assertTrue(any("from the previous attempt" in e.get("message", "") and e["message"].startswith("Took") for e in events))
        self.assertIsNone(self.run_cli("--unfinished")[1][0]["job"])


class TestTimelineFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def test_edl_events_have_equal_source_and_record_length(self):
        intervals = [(i * 7.313, i * 7.313 + 1.0 + (i % 9) * 0.377, 0.5) for i in range(200)]
        path = backend.generate_edl("Show.mkv", intervals, self.dir / "a.edl", fps=24000 / 1001)

        def frames(timecode):
            h, m, s, f = map(int, timecode.split(":"))
            return ((h * 60 + m) * 60 + s) * 24 + f

        events = re.findall(r"^\d+  \S+ +V +C +(\S+) (\S+) (\S+) (\S+)$", Path(path).read_text(), re.M)
        self.assertEqual(len(events), 200)
        for event in events:
            a, b, c, d = map(frames, event)
            self.assertEqual(b - a, d - c)

    def test_edl_gives_every_episode_its_own_reel(self):
        intervals = [(f"/v/Death Note - {n:02d}.mkv", 1.0, 2.0, 0.5) for n in range(1, 13)]
        lines = Path(backend.generate_edl("x", intervals, self.dir / "b.edl")).read_text().splitlines()
        reels = [line.split()[1] for line in lines if " V " in line]
        self.assertEqual(len(set(reels)), 12)
        self.assertTrue(all(re.fullmatch(r"[A-Z0-9]{1,8}", reel) for reel in reels))

    def test_xml_describes_the_sound_and_defines_each_file_once(self):
        import xml.etree.ElementTree as ET
        path = backend.generate_premiere_xml(self.dir / "a.mkv", [(1.0, 2.0), (3.0, 5.0)], self.dir / "t.xml", fps=24000 / 1001)
        root = ET.parse(path).getroot()
        self.assertEqual(root.find("sequence/rate/ntsc").text, "TRUE")
        self.assertEqual(len([f for f in root.iter("file") if len(f)]), 1)
        self.assertEqual(root.find(".//file/media/audio/channelcount").text, "2")
        self.assertEqual([t.text for t in root.findall(".//sourcetrack/trackindex")], ["1", "1", "2", "2"])


class TestSceneBoundaries(unittest.TestCase):
    def setUp(self):
        self.generator = ScenePackGenerator()

    def test_snaps_to_the_nearest_cut(self):
        snapped = ScenePackGenerator._snap_intervals_to_cuts([(10.0, 20.0, 0.5)], [9.3, 10.1, 19.4, 20.2])
        self.assertEqual(snapped, [(10.1, 20.2, 0.5)])

    def test_snapping_gives_up_padding_but_never_the_detection(self):
        snapped = ScenePackGenerator._snap_intervals_to_cuts([(10.0, 12.0, 0.5)], [10.5, 11.5], padding_before=0.4, padding_after=0.4)
        self.assertEqual(snapped, [(10.0, 12.0, 0.5)])

    def test_a_short_clip_is_kept_when_both_edges_reach_the_same_cut(self):
        snapped = ScenePackGenerator._snap_intervals_to_cuts([(10.0, 11.0, 0.5)], [10.5])
        self.assertEqual(snapped, [(10.0, 11.0, 0.5)])

    def test_snapping_does_not_cut_off_speech(self):
        cuts, talking = [19.5], [(0.0, 15.0), (20.0, 25.0)]
        self.assertEqual(ScenePackGenerator._snap_intervals_to_cuts([(10.0, 20.0, 0.5)], cuts, silences=talking), [(10.0, 20.0, 0.5)])
        self.assertEqual(ScenePackGenerator._snap_intervals_to_cuts([(10.0, 20.0, 0.5)], cuts, silences=[(19.0, 25.0)]), [(10.0, 19.5, 0.5)])

    def test_first_silence_below_zero_does_not_shift_the_others(self):
        log = "silence_start: -0.000136\nsilence_end: 1.0 | silence_duration: 1.0\nsilence_start: 3.0\nsilence_end: 5.0\nsilence_start: 7.5\n"
        with patch.object(self.generator, "run_subprocess", return_value=subprocess.CompletedProcess([], 0, "", log)):
            self.assertEqual(self.generator._detect_silences(Path("x.mkv")), [(0.0, 1.0), (3.0, 5.0), (7.5, float("inf"))])

    def ranges(self, chapters, duration, **options):
        with patch.object(self.generator, "get_video_chapters", return_value=chapters), \
             patch.object(self.generator, "_get_video_duration", return_value=duration):
            return [(s, e) for s, e, _ in self.generator.detect_intro_outro_ranges("x.mkv", True, True, **options)]

    def test_ordinary_chapter_titles_are_not_openings(self):
        titles = ["Cold Open", "The Operation", "People of Rome", "Wedding Night", "Edward", "Red Planet"]
        chapters = [{"title": t, "start": i * 200.0, "end": (i + 1) * 200.0} for i, t in enumerate(titles)]
        self.assertEqual(self.ranges(chapters, 1200.0), [(0.0, 90.0), (1110.0, 1200.0)])

    def test_common_opening_titles_are_recognised(self):
        for title in ("OP", "op1", "NCOP", "Opening 2", "Part A / OP", "Intro", "Title Song"):
            chapters = [{"title": title, "start": 100.0, "end": 190.0}]
            self.assertIn((100.0, 190.0), self.ranges(chapters, 1400.0), title)

    def test_numbered_chapters_are_recognised_by_their_length(self):
        times = [0, 95, 185, 760, 1325, 1415, 1421]
        chapters = [{"title": f"Chapter {i + 1:02d}", "start": a, "end": b} for i, (a, b) in enumerate(zip(times, times[1:]))]
        self.assertEqual(self.ranges(chapters, 1421.0), [(95, 185), (1325, 1415)])

    def test_short_clips_have_no_opening_to_skip(self):
        self.assertEqual(self.ranges([], 60.0), [])
        self.assertEqual(self.ranges([], 60.0, intro_mode="Custom Duration", intro_duration=10.0), [(0.0, 10.0)])


class TestGalleryReferences(unittest.TestCase):
    def test_portrait_brings_its_stored_features(self):
        with tempfile.TemporaryDirectory() as folder:
            portrait = Path(folder) / "character_1.png"
            portrait.write_bytes(b"too small to detect a face in")
            np.savez_compressed(portrait.with_suffix(".npz"), encodings=np.arange(256.0).reshape(2, 128))
            loaded = ScenePackGenerator(mode="Real Faces").load_reference_face(portrait)
        self.assertEqual([len(e) for e in loaded], [128, 128])

    def test_photo_rotation_tag_is_respected(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            photo = Path(folder) / "phone.jpg"
            tags = Image.Exif()
            tags[274] = 6  # turn 90 degrees clockwise to display
            Image.new("RGB", (40, 20)).save(photo, exif=tags)
            self.assertEqual(ScenePackGenerator._load_upright_rgb(photo).shape, (40, 20, 3))


class TestSmallHelpers(unittest.TestCase):
    def test_ffmpeg_download_is_verified_and_the_same_as_in_the_package(self):
        script = (CLI.parent / "FocusMac" / "build_standalone_dmg.sh").read_text(encoding="utf-8")
        self.assertIn(backend.FFMPEG_MACOS_ARM64_URL, script)
        for checksum in backend.FFMPEG_MACOS_ARM64_SHA256.values():
            self.assertIn(checksum, script)
        with tempfile.TemporaryDirectory() as tmp:
            source, generator = Path(tmp) / "download", ScenePackGenerator()
            source.mkdir()
            sums = {}
            for name in ("ffmpeg", "ffprobe"):
                with zipfile.ZipFile(source / f"{name}.zip", "w") as archive:
                    archive.writestr(name, f"fake {name}")
                sums[name] = hashlib.sha256((source / f"{name}.zip").read_bytes()).hexdigest()
            generator.bin_dir = Path(tmp) / "bin"
            generator.ffmpeg_path, generator.ffprobe_path = generator.bin_dir / "ffmpeg", generator.bin_dir / "ffprobe"
            with patch.object(backend.shutil, "which", return_value=None), patch.object(backend.platform, "machine", return_value="arm64"), \
                 patch.object(backend.PlatformManager, "is_macos", return_value=True), patch.object(backend.PlatformManager, "is_windows", return_value=False), \
                 patch.object(backend.subprocess, "run"), patch.object(backend, "FFMPEG_MACOS_ARM64_URL", source.as_uri()):
                with self.assertRaisesRegex(RuntimeError, "not the expected one"):
                    generator._check_and_download_ffmpeg()
                self.assertFalse(generator.ffmpeg_path.exists())
                with patch.object(backend, "FFMPEG_MACOS_ARM64_SHA256", sums):
                    generator._check_and_download_ffmpeg()
            self.assertEqual(generator.ffprobe_path.read_text(), "fake ffprobe")

    @unittest.skipUnless(os.name == "nt", "only Windows package managers put a launcher in front of FFmpeg")
    def test_timeout_also_stops_the_program_behind_a_launcher(self):
        launcher = "import subprocess, sys; subprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])"
        started = time.time()
        with self.assertRaises(subprocess.TimeoutExpired):
            ScenePackGenerator().run_subprocess([sys.executable, "-c", launcher], capture_output=True, timeout=3)
        self.assertLess(time.time() - started, 30)

    def test_character_names_never_break_the_file_name(self):
        name = backend.generate_scene_standard_filename
        for character in ("AC/DC", "../../etc", "L: <Kira>?", "a" * 300, "夜" * 200, "con."):
            result = name("Show - 01", character_name=character)
            self.assertNotRegex(result, r'[<>:"/\\\\|?*]')
            self.assertLessEqual(len(result.encode("utf-8")), 210)
            self.assertTrue(result.endswith(".mp4"))
        self.assertTrue(name("Show - 01", character_name="夜神月").startswith("夜神月 - "))

    def test_frame_rates_are_exact(self):
        for fps, expected in ((23.976, "24000/1001"), (23.976023976, "24000/1001"), (29.97, "30000/1001"), (59.94, "60000/1001"), (24.0, "24"), (12.5, "25/2")):
            self.assertEqual(str(backend.fps_to_fraction(fps)), expected)

    def test_container_extension_keeps_dots_in_the_name(self):
        self.assertEqual(backend.apply_container_extension("/a/Show.S01E02", "mp4").name, "Show.S01E02.mp4")
        self.assertEqual(backend.apply_container_extension("/a/Show.S01.mp4", "mkv").name, "Show.S01.mkv")

    def test_unreadable_presets_are_backed_up(self):
        with tempfile.TemporaryDirectory() as folder:
            presets = Path(folder) / "presets.json"
            presets.write_text('{"mine": {"pad_before": 1}')
            with patch.object(backend.PresetManager, "PRESETS_FILE", presets):
                self.assertTrue(backend.PresetManager.save_preset("new", {}))
            self.assertIn("mine", presets.with_suffix(".json.bak").read_text())

    def test_missing_drive_is_named_as_the_problem(self):
        with self.assertRaisesRegex(FileNotFoundError, "episode.mkv"):
            ScenePackGenerator().scan_and_prepare("/Volumes/unplugged/episode.mkv", "/tmp/face.png")


if __name__ == "__main__":
    unittest.main()
