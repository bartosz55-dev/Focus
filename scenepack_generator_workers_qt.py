import gc
import logging
import traceback
from pathlib import Path
from typing import List, Tuple, Any, Optional

from scenepack_generator_backend import OperationCancelled, parse_video_paths

from PySide6.QtCore import QThread, Signal, QObject


class QtLogHandler(logging.Handler):
    """Custom logging handler that emits log messages via a Qt Signal."""
    def __init__(self, log_signal: Signal):
        super().__init__()
        self.log_signal = log_signal

    def emit(self, record):
        try:
            msg = self.format(record)
            self.log_signal.emit(msg)
        except Exception:
            self.handleError(record)

class QtQueueProxy(QObject):
    """
    Proxy object that mimics a standard Queue for backend workers.
    When .put(item) is called from any background thread, it safely emits
    Qt Signals to the GUI thread via queued connections.
    """
    log_signal = Signal(str)
    progress_signal = Signal(float, str)
    gallery_progress_signal = Signal(float, str)
    gallery_status_signal = Signal(str)
    gallery_error_signal = Signal(str)
    gallery_results_signal = Signal(list)
    gallery_cancelled_signal = Signal(list)
    show_review_signal = Signal(list, list, list)  # intervals, thumbnails (PIL images), ratings
    render_complete_signal = Signal(str, int)  # file, number of parts
    error_signal = Signal(str)
    audio_tracks_signal = Signal(list)
    cancelled_signal = Signal()
    episode_progress_signal = Signal(int, int, str, float, float)

    def put(self, item: Tuple[Any, ...]):
        if not isinstance(item, tuple) or len(item) == 0:
            return
        tag = item[0]
        try:
            if tag == "log" and len(item) >= 2:
                self.log_signal.emit(str(item[1]))
            elif tag == "progress" and len(item) >= 3:
                self.progress_signal.emit(float(item[1]), str(item[2]))
            elif tag == "episode_progress" and len(item) >= 2:
                cur_ep, tot_eps, ep_name, ep_prog, tot_prog = item[1][:5]
                self.episode_progress_signal.emit(cur_ep, tot_eps, str(ep_name), float(ep_prog), float(tot_prog))
            elif tag == "gallery_progress" and len(item) >= 3:
                self.gallery_progress_signal.emit(float(item[1]), str(item[2]))
            elif tag == "gallery_status" and len(item) >= 2:
                self.gallery_status_signal.emit(str(item[1]))
            elif tag == "gallery_error" and len(item) >= 2:
                self.gallery_error_signal.emit(str(item[1]))
            elif tag == "gallery_results" and len(item) >= 2:
                self.gallery_results_signal.emit(item[1])
            elif tag == "gallery_cancelled" and len(item) >= 2:
                self.gallery_cancelled_signal.emit(item[1])
            elif tag == "show_review_checklist" and len(item) >= 2:
                intervals, thumbs = item[1]
                self.show_review_signal.emit(intervals, thumbs, item[2] if len(item) > 2 else [])
            elif tag == "render_complete" and len(item) >= 2:
                self.render_complete_signal.emit(str(item[1]), len(item[2]) if len(item) > 2 else 1)
            elif tag == "error" and len(item) >= 2:
                self.error_signal.emit(str(item[1]))
            elif tag == "audio_tracks" and len(item) >= 2:
                self.audio_tracks_signal.emit(item[1])
            elif tag == "cancelled":
                self.cancelled_signal.emit()
        except Exception as e:
            logging.error(f"Error in QtQueueProxy: {e}")

class ScanWorker(QThread):
    """Background worker for scanning and analyzing input video for target face clips."""
    def __init__(self, generator_cls, video_path: str, image_path: Any,
                 pad_before: float, pad_after: float, max_gap: float, min_scene: float,
                 skip: int, vad_enabled: bool, vad_buffer: int,
                 vad_speaker_enabled: bool, vad_speaker_threshold: float,
                 mode: str, queue_proxy: QtQueueProxy,
                 skip_intro: bool = False, skip_outro: bool = False,
                 intro_mode: str = "Auto Chapters", intro_duration: float = 90.0,
                 snap_to_shots: bool = True, tolerance: float = 0.6, audio_track_index: int = 0,
                 selection: Optional[dict] = None, companion_image: Any = None):
        super().__init__()
        self.video_path = video_path
        self.queue_proxy = queue_proxy
        self.selection = selection  # rules for the rated clips, None leaves them unrated
        self.companion_image = companion_image
        self.scan_options = dict(
            ref_image_path=image_path, padding_before=pad_before, padding_after=pad_after,
            max_gap_tolerance=max_gap, min_scene_duration=min_scene,
            vad_enabled=vad_enabled, vad_buffer=vad_buffer,
            vad_speaker_enabled=vad_speaker_enabled, vad_speaker_threshold=vad_speaker_threshold,
            skip_intro=skip_intro, skip_outro=skip_outro, intro_mode=intro_mode, intro_duration=intro_duration,
            snap_to_shots=snap_to_shots, tolerance=tolerance, audio_track_index=audio_track_index
        )
        # Created here, not in run(), so cancel() works from the very first moment
        self.generator_instance = generator_cls(log_queue=queue_proxy, frame_skip=skip, mode=mode, tolerance=tolerance)

    def cancel(self):
        self.generator_instance.cancel()

    def run(self):
        try:
            intervals = self.generator_instance.scan_and_prepare(video_path=self.video_path, **self.scan_options)
            logging.info(f"Finished Scanning! Found {len(intervals)} clips. Generating thumbnails...")
            source = parse_video_paths(self.video_path)[0]
            clips = [it if len(it) >= 4 else (str(source), *it) for it in intervals]
            thumbnails = self.generator_instance.extract_thumbnails(clips)
            ratings = []
            if self.selection is not None:
                reports, keep = self.generator_instance.rate_and_select(
                    self.video_path, clips, self.scan_options["ref_image_path"], self.companion_image, **self.selection)
                ratings = [dict(report, selected=kept) for report, kept in zip(reports, keep)]
            self.queue_proxy.put(("progress", 1.0, "Scan Complete"))
            self.queue_proxy.put(("show_review_checklist", (clips, thumbnails), ratings))
        except OperationCancelled:
            self.queue_proxy.put(("cancelled", None))
        except Exception as e:
            logging.error(f"Error occurred during scan: {str(e)}\n{traceback.format_exc()}")
            self.queue_proxy.put(("progress", 0.0, "Scan Error Occurred"))
            self.queue_proxy.put(("error", str(e)))
        finally:
            gc.collect()


class ThumbnailWorker(QThread):
    """Fills in the review thumbnails of a loaded scan without freezing the window."""
    thumbnail_ready = Signal(int, object)  # clip index, PIL image

    def __init__(self, generator_cls, clips: List[Any]):
        super().__init__()
        self.clips = clips
        self.generator_instance = generator_cls()

    def cancel(self):
        self.generator_instance.cancel()

    def run(self):
        try:
            self.generator_instance.extract_thumbnails(
                self.clips, on_thumbnail=lambda index, image: image is not None and self.thumbnail_ready.emit(index, image))
        except OperationCancelled:
            pass

class AudioTrackWorker(QThread):
    """Background worker for initializing FFmpeg and probing audio tracks."""
    def __init__(self, generator_cls, video_path: str, mode: str, queue_proxy: QtQueueProxy):
        super().__init__()
        self.generator_cls = generator_cls
        self.video_path = video_path
        self.mode = mode
        self.queue_proxy = queue_proxy
        self.outdated = False  # set when another video was picked in the meantime

    def cancel(self):
        self.outdated = True

    def run(self):
        try:
            parsed = parse_video_paths(self.video_path)
            target = parsed[0] if parsed else Path(self.video_path)
            tracks = self.generator_cls(mode=self.mode).get_audio_tracks(target)
        except Exception as e:
            logging.error(f"Could not probe audio tracks in background: {e}")
            tracks = [(0, "Default Audio Stream (Track 1)")]
        if not self.outdated:
            self.queue_proxy.put(("audio_tracks", tracks))


class RenderWorker(QThread):
    """Background worker for extracting and concatenating selected video clips."""
    def __init__(self, generator_instance, video_path: str, intervals: List[Any],
                 output_path: str, aspect_ratio: str, queue_proxy: QtQueueProxy, audio_track_index: int = 0, export_quality: str = "Medium",
                 video_codec: str = "auto", container_format: str = "auto",
                 export_clips_folder: bool = False, auto_crop_black_bars: bool = True, export_timeline_xml: bool = True,
                 audio_normalize: bool = False, deinterlace: bool = False, export_fps: Optional[float] = None,
                 max_size_gb: Optional[float] = None):
        super().__init__()
        self.generator_instance = generator_instance
        self.video_path = video_path
        self.intervals = intervals
        self.output_path = output_path
        self.aspect_ratio = aspect_ratio
        self.queue_proxy = queue_proxy
        self.audio_track_index = audio_track_index
        self.export_quality = export_quality
        self.video_codec = video_codec
        self.container_format = container_format
        self.export_clips_folder = export_clips_folder
        self.auto_crop_black_bars = auto_crop_black_bars
        self.export_timeline_xml = export_timeline_xml
        self.audio_normalize = audio_normalize
        self.deinterlace = deinterlace
        self.export_fps = export_fps
        self.max_size_gb = max_size_gb

    def cancel(self, keep_finished: bool = False):
        self.generator_instance.cancel(keep_finished=keep_finished)

    def run(self):
        try:
            result = self.generator_instance.extract_and_concat(
                parse_video_paths(self.video_path)[0], self.intervals, Path(self.output_path),
                aspect_ratio=self.aspect_ratio, audio_track_index=self.audio_track_index,
                export_quality=self.export_quality,
                video_codec=self.video_codec,
                container_format=self.container_format,
                export_clips_folder=self.export_clips_folder,
                auto_crop_black_bars=self.auto_crop_black_bars,
                export_timeline_xml=self.export_timeline_xml,
                audio_normalize=self.audio_normalize,
                deinterlace=self.deinterlace,
                export_fps=self.export_fps,
                max_size_gb=self.max_size_gb
            )
            self.queue_proxy.put(("progress", 1.0, "Render Complete!"))
            self.queue_proxy.put(("render_complete", str(result), self.generator_instance.last_outputs))
        except OperationCancelled:
            self.queue_proxy.put(("cancelled", None))
        except Exception as e:
            logging.error(f"Error occurred during clip rendering: {str(e)}")
            self.queue_proxy.put(("progress", 0.0, "Render Error Occurred"))
            self.queue_proxy.put(("error", str(e)))
        finally:
            gc.collect()

class GalleryScanWorker(QThread):
    """Background worker for scanning video to discover all unique characters (Beta / Character Gallery)."""
    def __init__(self, engine_module, video_path_str: str, mode_raw: str, queue_proxy: QtQueueProxy):
        super().__init__()
        self.video_path_str = video_path_str
        self.queue_proxy = queue_proxy
        self.generator_instance = engine_module.ScenePackGenerator(
            log_queue=queue_proxy, mode=engine_module.canonicalize_mode(mode_raw))

    def cancel(self):
        self.generator_instance.cancel()

    def run(self):
        try:
            clusters = self.generator_instance.discover_characters(
                self.video_path_str, on_progress=lambda value, status: self.queue_proxy.put(("gallery_progress", value, status)))
            tag = "gallery_cancelled" if self.generator_instance.is_cancelled else "gallery_results"
            self.queue_proxy.put((tag, clusters))
        except OperationCancelled:
            self.queue_proxy.put(("gallery_cancelled", []))
        except Exception as e:
            logging.error(f"Gallery scan failed: {e}\n{traceback.format_exc()}")
            self.queue_proxy.put(("gallery_error", str(e)))
        finally:
            gc.collect()
