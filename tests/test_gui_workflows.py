"""Workflow tests of the Qt window: what the buttons really start, not just that they exist."""
import _sandbox  # noqa: F401  (keeps tests out of the real home folder)
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

app = QApplication.instance() or QApplication([])

import scenepack_generator_gui_qt as gui


class FakeScanWorker:
    """Records what a scan was started with."""
    started = []

    def __init__(self, generator_cls, video_path, image_path, pad_before, *args, **kwargs):
        self.video_path, self.pad_before, self.generator_instance, self.cancelled = video_path, pad_before, None, False

    def start(self):
        FakeScanWorker.started.append(self)

    def isRunning(self):
        return not self.cancelled

    def cancel(self):
        self.cancelled = True

    def wait(self, *_):
        return True


class TestQtWorkflows(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.videos = [self.dir / f"Show - {n:02d}.mp4" for n in (1, 2)]
        for path in (*self.videos, self.dir / "face.png"):
            path.write_bytes(b"x")
        FakeScanWorker.started = []
        for target, name in ((gui, "ScanWorker"),):
            patcher = patch.object(target, name, FakeScanWorker)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = gui.FocusApp()
        self.addCleanup(self.window.close)
        self.window.set_selected_video_files([str(v) for v in self.videos])
        self.window.set_reference_images([str(self.dir / "face.png")], show_toast=False)

    def test_separate_episodes_are_processed_one_by_one_into_different_files(self):
        self.window.radio_batch_separate.setChecked(True)
        self.window.btn_generate.click()
        self.assertEqual(FakeScanWorker.started[0].video_path, str(self.videos[0]))
        first_output = self.window.output_path_str
        self.window._on_render_complete(first_output)
        self.window._process_next_batch_item()
        self.assertEqual(FakeScanWorker.started[1].video_path, str(self.videos[1]))
        self.assertNotEqual(self.window.output_path_str, first_output)
        with patch.object(QMessageBox, "information") as summary:
            self.window._on_error_msg("no face")
            self.window._process_next_batch_item()
        self.assertIn("1 of 2", summary.call_args[0][2])
        self.assertEqual(len(self.window.get_input_video_paths()), 2)

    def test_one_scenepack_from_all_episodes(self):
        self.window.btn_generate.click()
        self.assertEqual(FakeScanWorker.started[0].video_path.split(";"), [str(v) for v in self.videos])

    def test_cancel_button_stops_the_scan_and_unlocks_the_window(self):
        self.window.btn_generate.click()
        self.assertFalse(self.window.btn_generate.isEnabled())
        self.assertFalse(self.window.btn_cancel.isHidden())
        self.window.btn_cancel.click()
        self.assertTrue(FakeScanWorker.started[0].cancelled)
        self.window._on_cancelled()
        self.assertTrue(self.window.btn_generate.isEnabled())
        self.assertTrue(self.window.btn_cancel.isHidden())

    def test_decimal_comma_is_accepted(self):
        self.window.input_pad_before.setText("2,5")
        self.window.btn_generate.click()
        self.assertEqual(FakeScanWorker.started[0].pad_before, 2.5)
        self.window.save_current_settings()
        self.assertEqual(self.window.settings["pad_before"], 2.5)

    def test_picking_a_video_keeps_values_the_user_typed(self):
        self.window.input_pad_before.setText("3.3")
        self.window.input_pad_before.textEdited.emit("3.3")
        self.window.set_selected_video_files([str(self.videos[0])])
        self.assertEqual(self.window.input_pad_before.text(), "3.3")

    def test_next_video_does_not_inherit_a_finished_output_file(self):
        with patch.object(QMessageBox, "information"):
            self.window._on_render_complete(str(self.dir / "finished.mp4"))
        self.window.set_selected_video_files([str(self.videos[1])])
        self.assertEqual(self.window.output_path_str, "")

    def test_vertical_preset_switches_the_aspect_ratio_in_every_language(self):
        for language in ("English", "Polski", "Deutsch"):
            self.window._apply_language(language)
            self.window.combo_aspect.setCurrentIndex(0)
            self.window.btn_preset_tiktok.click()
            self.assertEqual(self.window.combo_aspect.currentIndex(), 1, language)

    def test_presets_of_the_native_app_restore_the_aspect_ratio(self):
        names = {"16:9 Original": 0, "9:16 Vertical (Auto-Track)": 1, "9:16 Blurred Background": 2,
                 "9:16 Pionowy (Śledzenie Postaci)": 1, "9:16 Pionowy (Rozmyte Tło)": 2, "16:9 Oryginalny (Panorama)": 0}
        for name, index in names.items():
            self.assertEqual(gui.FocusApp._aspect_index(name), index, name)

    def test_log_filter_filters(self):
        self.window._on_log_msg("first message")
        self.window._on_log_msg("second message")
        self.window.input_log_filter.setText("second")
        self.assertNotIn("first message", self.window.txt_log.toPlainText())
        self.window.input_log_filter.clear()
        self.assertIn("first message", self.window.txt_log.toPlainText())

    def test_loaded_scan_gets_thumbnails(self):
        from PIL import Image
        scan = self.dir / "scan.json"
        scan.write_text(json.dumps({"intervals": [{"source": str(self.videos[0]), "start": 1, "end": 2}]}))
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(scan), "")), \
             patch.object(gui.ScenePackGenerator, "extract_thumbnails", autospec=True,
                          side_effect=lambda _self, clips, on_thumbnail: on_thumbnail(0, Image.new("RGB", (16, 9)))):
            self.window.load_scan_from_file()
            self.window.thumbnail_worker.wait(5000)
        app.processEvents()
        self.assertFalse(self.window.table_review.cellWidget(0, 1).pixmap().isNull())

    def test_picking_videos_in_quick_succession_does_not_crash(self):
        code = ("import sys; sys.path[:0] = [%r, %r]; import _sandbox; from PySide6.QtWidgets import QApplication; app = QApplication([]);"
                "import scenepack_generator_gui_qt as g; w = g.FocusApp();"
                "[w.set_selected_video_files([%r]) for _ in range(5)]; w.close(); print('alive')"
                % (str(Path(gui.__file__).parent), str(Path(__file__).parent), str(self.videos[0])))
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "alive"), result.stderr[-400:])


if __name__ == "__main__":
    unittest.main()
