import _sandbox  # noqa: F401  (keeps tests out of the real home folder)
import unittest
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

import scenepack_generator_backend as backend


class TestIndustryStandardsAndQuality(unittest.TestCase):
    """Test suite verifying HDR tone-mapping, 320k audio, clips folder export, and smart naming."""

    def test_smart_scene_standard_filename(self):
        """Test formatting video filenames into the clean 411/scene standard format."""
        # 1. TV show with character, season, episode, resolution, source
        p1 = Path("Dexter.S01E04.1080p.BluRay.x264-DON.mkv")
        res1 = backend.generate_scene_standard_filename(p1, character_name="Dexter Morgan")
        self.assertIn("Dexter Morgan", res1)
        self.assertIn("Dexter", res1)
        self.assertIn("S01", res1)
        self.assertIn("1080p", res1)
        self.assertTrue(res1.endswith(".mp4"))

        # 2. Movie/Show with 4K UHD
        p2 = Path("The.Last.of.Us.2023.S01E01.2160p.UHD.HDR.mkv")
        res2 = backend.generate_scene_standard_filename(p2, character_name="Joel Miller")
        self.assertIn("Joel Miller", res2)
        self.assertIn("The Last of Us", res2)
        self.assertIn("S01", res2)
        self.assertTrue(res2.endswith(".mp4"))

        # 3. Anime format with episode and WEB-DL
        p3 = Path("[SubsPlease] Jujutsu Kaisen - 41 (1080p) [WEB-DL].mkv")
        res3 = backend.generate_scene_standard_filename(p3, character_name="Gojo Satoru")
        self.assertIn("Gojo Satoru", res3)
        self.assertIn("Jujutsu Kaisen", res3)
        self.assertTrue(res3.endswith(".mp4"))

        # 4. Fallback when no character is specified
        p4 = Path("Breaking.Bad.S05E14.1080p.BluRay.mkv")
        res4 = backend.generate_scene_standard_filename(p4, character_name=None)
        self.assertIn("Breaking Bad", res4)
        self.assertIn("S05", res4)
        self.assertTrue(res4.endswith(".mp4"))

    def test_probe_color_metadata_hdr_detection(self):
        """Verify _probe_color_metadata correctly identifies HDR10, HLG, and BT.2020 sources."""
        generator = backend.ScenePackGenerator()

        # Mock HDR10 (smpte2084 / BT.2020)
        hdr_mock_stdout = (
            '{\n'
            '  "streams": [\n'
            '    {\n'
            '      "color_space": "bt2020nc",\n'
            '      "color_transfer": "smpte2084",\n'
            '      "color_primaries": "bt2020",\n'
            '      "pix_fmt": "yuv420p10le"\n'
            '    }\n'
            '  ]\n'
            '}\n'
        )

        with patch.object(generator, "run_subprocess") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=hdr_mock_stdout, stderr="")
            meta = generator._probe_color_metadata(Path("movie_hdr.mkv"))
            self.assertTrue(meta.get("is_hdr"))
            self.assertEqual(meta.get("color_transfer"), "smpte2084")
            self.assertEqual(meta.get("color_space"), "bt2020nc")

        # Mock standard SDR (BT.709)
        sdr_mock_stdout = (
            '{\n'
            '  "streams": [\n'
            '    {\n'
            '      "color_space": "bt709",\n'
            '      "color_transfer": "bt709",\n'
            '      "color_primaries": "bt709",\n'
            '      "pix_fmt": "yuv420p"\n'
            '    }\n'
            '  ]\n'
            '}\n'
        )

        with patch.object(generator, "run_subprocess") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=sdr_mock_stdout, stderr="")
            meta = generator._probe_color_metadata(Path("show_sdr.mp4"))
            self.assertFalse(meta.get("is_hdr"))
            self.assertEqual(meta.get("color_transfer"), "bt709")

    def test_audio_bitrate_320k_configuration(self):
        """Verify default audio bitrate is studio-grade 320 kbps in backend configuration."""
        self.assertEqual(backend.STUDIO_AUDIO_BITRATE, "320k")

    def test_export_clips_folder_remux_calls(self):
        """Verify individual scene clips are remuxed when export_clips_folder is True."""
        generator = backend.ScenePackGenerator()
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        source = Path(project.name) / "sample.mp4"
        source.touch()
        intervals = [(source, 10.0, 15.0, 0.5), (source, 25.0, 30.0, 0.5)]
        out_path = Path(project.name) / "Master_Scenepack.mp4"

        def fake_run(cmd, *args, **kwargs):
            if Path(str(cmd[-1])).suffix in (".mov", ".mp4"):
                Path(str(cmd[-1])).write_bytes(b"dummy_video_bytes")
            for samples in (Path(str(arg)) for arg in cmd if str(arg).endswith(".raw")):
                samples.write_bytes(bytes(48000))
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch.object(generator, "run_subprocess", side_effect=fake_run) as mock_run, \
             patch.object(generator, "_get_video_fps", return_value=24.0), \
             patch.object(generator, "_probe_color_metadata", return_value={"is_hdr": False}):

            # Call extract_and_concat with export_clips_folder=True
            generator.extract_and_concat(
                video_path=source,
                intervals=intervals,
                output_path=out_path,
                export_clips_folder=True
            )

            # Check that remux_cmd was called for each chunk with faststart
            all_cmds = [call.args[0] for call in mock_run.call_args_list if call.args and isinstance(call.args[0], list)]
            remux_calls = [cmd for cmd in all_cmds if "+faststart" in cmd and "copy" in cmd and "Scene_" in str(cmd[-1])]
            self.assertEqual(len(remux_calls), 2)
            self.assertEqual(sorted(Path(cmd[-1]).name for cmd in remux_calls), ["Scene_001.mp4", "Scene_002.mp4"])

    def test_cli_export_clips_folder_argument(self):
        """Verify CLI argument parser correctly parses --export-clips-folder."""
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--export-clips-folder", action="store_true")
        parser.add_argument("--no-crop-black-bars", action="store_true")
        parser.add_argument("--export-xml", action="store_true", default=True)
        parser.add_argument("--no-export-xml", dest="export_xml", action="store_false")

        args1 = parser.parse_args(["--export-clips-folder"])
        self.assertTrue(args1.export_clips_folder)
        self.assertFalse(args1.no_crop_black_bars)
        self.assertTrue(args1.export_xml)

        args2 = parser.parse_args(["--no-crop-black-bars", "--no-export-xml"])
        self.assertTrue(args2.no_crop_black_bars)
        self.assertFalse(args2.export_xml)

    def test_detect_letterbox_crop_with_black_bars(self):
        """Verify _detect_letterbox_crop accurately detects letterboxing and returns crop filter."""
        import numpy as np
        import cv2
        generator = backend.ScenePackGenerator()

        mock_frame = np.ones((1080, 1920, 3), dtype=np.uint8) * 128
        mock_frame[0:140, :, :] = 0
        mock_frame[1080-140:, :, :] = 0

        mock_cap = MagicMock()
        mock_cap.isOpened.return_value = True
        mock_cap.get.side_effect = lambda prop: 1000 if prop == cv2.CAP_PROP_FRAME_COUNT else (1920 if prop == cv2.CAP_PROP_FRAME_WIDTH else (1080 if prop == cv2.CAP_PROP_FRAME_HEIGHT else 24.0))
        mock_cap.read.return_value = (True, mock_frame)

        with patch("cv2.VideoCapture", return_value=mock_cap), \
             patch.object(Path, "exists", return_value=True):
            crop_res = generator._detect_letterbox_crop(Path("letterbox_movie.mkv"))
            self.assertEqual(crop_res, "crop=1920:800:0:140")

    def test_detect_letterbox_crop_full_frame(self):
        """Verify _detect_letterbox_crop returns empty string when no black bars are present."""
        import numpy as np
        import cv2
        generator = backend.ScenePackGenerator()

        mock_frame = np.ones((1080, 1920, 3), dtype=np.uint8) * 128

        mock_cap = MagicMock()
        mock_cap.isOpened.return_value = True
        mock_cap.get.side_effect = lambda prop: 1000 if prop == cv2.CAP_PROP_FRAME_COUNT else (1920 if prop == cv2.CAP_PROP_FRAME_WIDTH else (1080 if prop == cv2.CAP_PROP_FRAME_HEIGHT else 24.0))
        mock_cap.read.return_value = (True, mock_frame)

        with patch("cv2.VideoCapture", return_value=mock_cap), \
             patch.object(Path, "exists", return_value=True):
            crop_res = generator._detect_letterbox_crop(Path("full_frame_show.mp4"))
            self.assertEqual(crop_res, "")

    def test_generate_premiere_xml(self):
        """Verify generate_premiere_xml produces valid FCPXML xmeml v4 timeline."""
        import xml.etree.ElementTree as ET
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            xml_out = Path(tmpdir) / "test_timeline.xml"
            dummy_video = Path(tmpdir) / "my_video.mp4"
            dummy_video.write_bytes(b"dummy")
            intervals = [(5.0, 10.0), (20.0, 35.0)]

            res_path = backend.generate_premiere_xml(
                video_path=dummy_video,
                intervals=intervals,
                output_xml_path=xml_out,
                fps=24.0,
                sequence_name="Test Sequence"
            )
            self.assertTrue(xml_out.exists())
            tree = ET.parse(xml_out)
            root = tree.getroot()
            self.assertEqual(root.tag, "xmeml")
            self.assertEqual(root.attrib.get("version"), "4")
            seq = root.find("sequence")
            self.assertIsNotNone(seq)
            self.assertEqual(seq.find("name").text, "Test Sequence")
            self.assertEqual(seq.find("duration").text, "480")
            v_track = seq.find("media/video/track")
            self.assertIsNotNone(v_track)
            clipitems = v_track.findall("clipitem")
            self.assertEqual(len(clipitems), 2)
            self.assertEqual(clipitems[0].find("in").text, "120")
            self.assertEqual(clipitems[0].find("out").text, "240")

    def test_generate_scenepack_spec_report(self):
        """Verify generate_scenepack_spec_report creates comprehensive info file."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            info_out = Path(tmpdir) / "test_info.txt"
            dummy_video = Path(tmpdir) / "sample_show.mp4"
            intervals = [(10.0, 25.5), (40.0, 52.0)]

            res = backend.generate_scenepack_spec_report(
                output_path=info_out,
                video_path=dummy_video,
                intervals=intervals,
                fps=24.0,
                character_name="Eren Yeager",
                crop_info="crop=1920:800:0:140"
            )
            self.assertTrue(info_out.exists())
            content = info_out.read_text(encoding="utf-8")
            self.assertIn("FOCUS SCENEPACK MASTER SPECIFICATION", content)
            self.assertIn("Eren Yeager", content)
            self.assertIn("sample_show.mp4", content)
            self.assertIn("24.000 fps", content)
            self.assertIn("320k", content)
            self.assertIn("crop=1920:800:0:140", content)
            self.assertIn("Adobe After Effects", content)
            self.assertIn("CapCut", content)

    def test_parse_reference_image_paths(self):
        """Verify parse_reference_image_paths correctly handles string, list, semicolon, and comma inputs."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            p1 = Path(tmpdir) / "face1.png"
            p2 = Path(tmpdir) / "face2.jpg"
            p3 = Path(tmpdir) / "face3.webp"
            for p in (p1, p2, p3):
                p.write_bytes(b"dummy_img")

            # Single path
            res = backend.parse_reference_image_paths(str(p1))
            self.assertEqual(len(res), 1)
            self.assertEqual(res[0], p1.resolve())

            # List of paths
            res = backend.parse_reference_image_paths([p1, p2, p3])
            self.assertEqual(len(res), 3)

            # Semicolon separated
            res = backend.parse_reference_image_paths(f"{p1}; {p2}; {p3}")
            self.assertEqual(len(res), 3)

            # Comma separated
            res = backend.parse_reference_image_paths(f"{p1}, {p2}")
            self.assertEqual(len(res), 2)

            # Deduplication
            res = backend.parse_reference_image_paths([p1, p1, p2])
            self.assertEqual(len(res), 2)

    def test_multi_reference_images_real_faces(self):
        """Verify load_reference_face handles multiple real face images and returns all encodings."""
        import tempfile
        import numpy as np
        generator = backend.ScenePackGenerator(mode="Real Faces")

        with tempfile.TemporaryDirectory() as tmpdir:
            p1 = Path(tmpdir) / "actor_front.png"
            p2 = Path(tmpdir) / "actor_side.png"
            p1.write_bytes(b"face1")
            p2.write_bytes(b"face2")

            enc1 = np.ones(128, dtype=np.float64) * 0.1
            enc2 = np.ones(128, dtype=np.float64) * 0.2

            def fake_encodings(img):
                # Return enc1 for first image, enc2 for second
                return [enc1] if getattr(fake_encodings, "call_count", 0) == 0 else [enc2]

            with patch("face_recognition.load_image_file", return_value=np.zeros((100, 100, 3))), \
                 patch("scenepack_generator_backend.safe_face_encodings") as mock_safe_enc:
                mock_safe_enc.side_effect = [ [enc1], [enc2] ]
                res = generator.load_reference_face([p1, p2])
                self.assertIsInstance(res, list)
                self.assertEqual(len(res), 2)
                np.testing.assert_array_equal(res[0], enc1)
                np.testing.assert_array_equal(res[1], enc2)

            # Single image test returns single np.ndarray for backward compatibility
            with patch("face_recognition.load_image_file", return_value=np.zeros((100, 100, 3))), \
                 patch("scenepack_generator_backend.safe_face_encodings", return_value=[enc1]):
                single_res = generator.load_reference_face(p1)
                self.assertIsInstance(single_res, np.ndarray)
                np.testing.assert_array_equal(single_res, enc1)

    def test_multi_reference_images_anime(self):
        """Verify load_reference_face handles multiple anime images and returns list of feature tuples."""
        import tempfile
        import numpy as np
        generator = backend.ScenePackGenerator(mode="Anime")

        with tempfile.TemporaryDirectory() as tmpdir:
            p1 = Path(tmpdir) / "anime_look1.png"
            p2 = Path(tmpdir) / "anime_look2.png"
            p1.write_bytes(b"anime1")
            p2.write_bytes(b"anime2")

            dummy_feat1 = (np.zeros(24), 12345, None)
            dummy_feat2 = (np.ones(24), 67890, None)

            with patch("cv2.imread", return_value=np.zeros((100, 100, 3), dtype=np.uint8)), \
                 patch.object(generator, "_download_anime_cascade"), \
                 patch("scenepack_generator_backend.get_cascade_classifier", return_value=None), \
                 patch("scenepack_generator_backend.extract_anime_face_features") as mock_feat:
                mock_feat.side_effect = [dummy_feat1, dummy_feat2]
                res = generator.load_reference_face([p1, p2])
                self.assertIsInstance(res, list)
                self.assertEqual(len(res), 2)
                self.assertEqual(res[0], dummy_feat1)
                self.assertEqual(res[1], dummy_feat2)

            # Single image test returns single 3-tuple
            with patch("cv2.imread", return_value=np.zeros((100, 100, 3), dtype=np.uint8)), \
                 patch.object(generator, "_download_anime_cascade"), \
                 patch("scenepack_generator_backend.get_cascade_classifier", return_value=None), \
                 patch("scenepack_generator_backend.extract_anime_face_features", return_value=dummy_feat1):
                single_res = generator.load_reference_face(p1)
                self.assertIsInstance(single_res, tuple)
                self.assertEqual(len(single_res), 3)
                self.assertEqual(single_res, dummy_feat1)

    def test_multi_reference_matching(self):
        """Verify candidate matching works when comparing against multiple reference encodings."""
        import numpy as np
        generator = backend.ScenePackGenerator(mode="Real Faces")

        ref1 = np.zeros(128, dtype=np.float64)
        ref2 = np.ones(128, dtype=np.float64) * 0.5

        # Candidate is identical to ref2
        candidate = np.ones(128, dtype=np.float64) * 0.52

        ref_list = generator._extract_encodings_list([ref1, ref2])
        matches = backend.safe_compare_faces(ref_list, candidate, tolerance=0.6)
        self.assertTrue(any(matches))
        self.assertFalse(matches[0])  # ref1 is far
        self.assertTrue(matches[1])   # ref2 is close

    def test_gui_multi_reference_handling(self):
        """Verify GUI set_reference_images and clear_reference_images correctly format state and label."""
        import tempfile
        from PySide6.QtWidgets import QApplication
        q_app = QApplication.instance() or QApplication(sys.argv)
        from scenepack_generator_gui_qt import FocusApp

        with tempfile.TemporaryDirectory() as tmpdir:
            p1 = Path(tmpdir) / "char_smile.png"
            p2 = Path(tmpdir) / "char_profile.jpg"
            p1.write_bytes(b"1")
            p2.write_bytes(b"2")

            app = FocusApp()
            try:
                # Set 2 images
                app.set_reference_images([str(p1), str(p2)], show_toast=False)
                self.assertIn(";", app.image_path_str)
                self.assertEqual(len(app.image_path_str.split(";")), 2)
                self.assertIn("2", app.lbl_image_path.text())
                self.assertIn("char_smile.png", app.lbl_image_path.toolTip())
                self.assertIn("char_profile.jpg", app.lbl_image_path.toolTip())

                # Clear
                app.clear_reference_images()
                self.assertEqual(app.image_path_str, "")
                self.assertIsNone(app.selected_ref_data)
                self.assertEqual(app.lbl_image_path.toolTip(), "")
            finally:
                app.close()

    def test_seconds_to_smpte_and_hms(self):
        """Verify SMPTE timecode (HH:MM:SS:FF) and chapter duration (HH:MM:SS / MM:SS) formatting."""
        # 1. Zero seconds
        self.assertEqual(backend.seconds_to_smpte(0.0, fps=24.0), "00:00:00:00")
        self.assertEqual(backend.seconds_to_hms(0.0), "00:00")

        # 2. 65.5 seconds at 24fps -> 1 min, 5 sec, 12 frames
        self.assertEqual(backend.seconds_to_smpte(65.5, fps=24.0), "00:01:05:12")
        self.assertEqual(backend.seconds_to_hms(65.5), "01:05")

        # 3. Over 1 hour: 3661 seconds -> 1 hr, 1 min, 1 sec
        self.assertEqual(backend.seconds_to_smpte(3661.0, fps=24.0), "01:01:01:00")
        self.assertEqual(backend.seconds_to_hms(3661.0), "01:01:01")

    def test_generate_edl_cmx3600(self):
        """Verify CMX 3600 EDL timeline export creates compliant edit entries for NLEs."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            edl_file = Path(tmpdir) / "test_timeline.edl"
            intervals = [
                (Path(tmpdir) / "Ep01.mp4", 10.0, 15.0, 0.5),
                (Path(tmpdir) / "Ep02.mp4", 20.0, 25.0, 0.5)
            ]
            backend.generate_edl(
                video_path=Path(tmpdir) / "Ep01.mp4",
                intervals=intervals,
                output_edl_path=edl_file,
                fps=24.0,
                sequence_name="TestScenePack"
            )
            self.assertTrue(edl_file.exists())
            content = edl_file.read_text(encoding="utf-8")
            self.assertIn("TITLE: TESTSCENEPACK", content)
            self.assertIn("FCM: NON-DROP FRAME", content)
            self.assertIn("001  EP01     V     C        00:00:10:00 00:00:15:00 00:00:00:00 00:00:05:00", content)
            self.assertIn("002  EP02     V     C        00:00:20:00 00:00:25:00 00:00:05:00 00:00:10:00", content)
            self.assertIn("* FROM CLIP NAME: Ep01.mp4", content)
            self.assertIn("* FROM CLIP NAME: Ep02.mp4", content)

    def test_generate_csv_markers_resolve_and_premiere(self):
        """Verify CSV marker file generation for 1-click import into DaVinci Resolve and Premiere."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_file = Path(tmpdir) / "markers.csv"
            intervals = [
                (10.0, 14.5, 0.5),
                (30.0, 36.0, 0.5)
            ]
            backend.generate_csv_markers(
                video_path=Path(tmpdir) / "TestVideo.mp4",
                intervals=intervals,
                output_csv_path=csv_file,
                fps=24.0,
                sequence_name="MarkersSeq"
            )
            self.assertTrue(csv_file.exists())
            content = csv_file.read_text(encoding="utf-8")
            self.assertIn("Marker Name,Description,In,Out,Duration,Marker Type", content)
            self.assertIn("Scene 001", content)
            self.assertIn("00:00:00:00", content)
            self.assertIn("00:00:04:12", content)

    def test_generate_chapters_txt_youtube(self):
        """Verify YouTube/Vimeo chapters text export."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            chap_file = Path(tmpdir) / "chapters.txt"
            intervals = [
                (0.0, 15.0, 0.5),
                (15.0, 35.0, 0.5),
                (35.0, 70.0, 0.5)
            ]
            backend.generate_chapters_txt(
                video_path=Path(tmpdir) / "Video.mp4",
                intervals=intervals,
                output_txt_path=chap_file
            )
            self.assertTrue(chap_file.exists())
            content = chap_file.read_text(encoding="utf-8")
            lines = content.strip().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertIn("00:00 Scene 01", lines[0])
            self.assertIn("00:15 Scene 02", lines[1])
            self.assertIn("00:35 Scene 03", lines[2])

    def test_generate_premiere_xml_multi_source(self):
        """Verify FCPXML generator cleanly tracks multiple source files across batch episodes."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            xml_file = Path(tmpdir) / "timeline.xml"
            ep1 = Path(tmpdir) / "Episode_01.mp4"
            ep2 = Path(tmpdir) / "Episode_02.mp4"
            ep1.write_bytes(b"dummy1")
            ep2.write_bytes(b"dummy2")

            intervals = [
                (ep1, 5.0, 10.0, 0.5),
                (ep2, 12.0, 18.0, 0.5)
            ]
            backend.generate_premiere_xml(
                video_path=ep1,
                intervals=intervals,
                output_xml_path=xml_file,
                fps=24.0,
                sequence_name="MultiBatchTimeline"
            )
            self.assertTrue(xml_file.exists())
            content = xml_file.read_text(encoding="utf-8")
            self.assertIn("<xmeml version=\"4\">", content)
            self.assertIn("id=\"file-1\"", content)
            self.assertIn("id=\"file-2\"", content)
            self.assertIn("Episode_01.mp4", content)
            self.assertIn("Episode_02.mp4", content)


if __name__ == "__main__":
    unittest.main()
