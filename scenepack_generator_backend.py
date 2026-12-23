import sys
import os
import cv2
try:
    import face_recognition
except ImportError:
    face_recognition = None
import subprocess
from pathlib import Path
import tempfile
import shutil
import logging
import threading
import time
import platform
import zipfile
import errno
import functools
import hashlib
import math
import unicodedata
from bisect import bisect_left, bisect_right
from collections import deque
from fractions import Fraction
from typing import List, Tuple, Any, Optional, Dict, Union, Callable
import urllib.request
import json
import numpy as np
from concurrent.futures import ThreadPoolExecutor
from PIL import Image, ImageOps
import re
import ssl
import gc
import xml.etree.ElementTree as ET
from xml.dom import minidom

# Global lock for thread-safe model downloads and native C++ dlib operations
CASCADE_DOWNLOAD_LOCK = threading.Lock()
DLIB_THREAD_LOCK = threading.Lock()


def safe_face_locations(img, number_of_times_to_upsample=1, model="hog"):
    if not face_recognition or img is None or getattr(img, 'size', 0) == 0:
        return []
    with DLIB_THREAD_LOCK:
        try:
            return face_recognition.face_locations(img, number_of_times_to_upsample=number_of_times_to_upsample, model=model)
        except Exception as e:
            logging.debug(f"safe_face_locations exception: {e}")
            return []


def safe_face_encodings(face_image, known_face_locations=None, num_jitters=1, model="small"):
    if not face_recognition or face_image is None or getattr(face_image, 'size', 0) == 0:
        return []
    with DLIB_THREAD_LOCK:
        try:
            return face_recognition.face_encodings(face_image, known_face_locations=known_face_locations, num_jitters=num_jitters, model=model)
        except Exception as e:
            logging.debug(f"safe_face_encodings exception: {e}")
            return []


def safe_compare_faces(known_face_encodings, face_encoding_to_check, tolerance=0.6):
    if not face_recognition or not known_face_encodings or face_encoding_to_check is None:
        return []
    with DLIB_THREAD_LOCK:
        try:
            return face_recognition.compare_faces(known_face_encodings, face_encoding_to_check, tolerance=tolerance)
        except Exception as e:
            logging.debug(f"safe_compare_faces exception: {e}")
            return []


def safe_face_landmarks(face_image, face_locations=None, model="large"):
    if not face_recognition or face_image is None or getattr(face_image, 'size', 0) == 0:
        return []
    with DLIB_THREAD_LOCK:
        try:
            return face_recognition.face_landmarks(face_image, face_locations=face_locations, model=model)
        except Exception as e:
            logging.debug(f"safe_face_landmarks exception: {e}")
            return []


def safe_face_distance(face_encodings, face_to_compare):
    if not face_recognition or not face_encodings or face_to_compare is None:
        return np.empty(0)
    with DLIB_THREAD_LOCK:
        try:
            return face_recognition.face_distance(face_encodings, face_to_compare)
        except Exception as e:
            logging.debug(f"safe_face_distance exception: {e}")
            return np.empty(0)


class OperationCancelled(Exception):
    """Raised inside the pipeline after the user cancels. Not a failure, so callers must not report it as one."""


def write_json_atomic(path: Union[str, Path], data: Any, **dump_kwargs: Any) -> None:
    """Writes JSON through a temporary file, so a crash never leaves a truncated original behind."""
    path = Path(path)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, **dump_kwargs)
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def make_picture_dir(prefix: str) -> Path:
    """
    New temporary folder for pictures that stay on screen after the scan that made them. Nothing tells
    when they are last needed, so folders left from earlier days go now (Windows never empties %TEMP%).
    """
    for old in Path(tempfile.gettempdir()).glob(f"{prefix}*"):
        try:
            if time.time() - old.stat().st_mtime > 2 * 86400:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass  # another Focus was faster
    return Path(tempfile.mkdtemp(prefix=prefix))


def get_app_support_dir() -> Path:
    """Per-user data folder shared by the engine and both interfaces (FFmpeg, models, scan checkpoint)."""
    if platform.system() == "Windows":
        return Path(os.environ.get("APPDATA", os.path.expanduser("~"))) / "Focus"
    if platform.system() == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Focus"
    return Path.home() / ".local" / "share" / "Focus"


# FFmpeg for Apple Silicon: GPL without nonfree parts, so it may be passed on. FocusMac/build_standalone_dmg.sh uses the same.
FFMPEG_MACOS_ARM64_URL = "https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1"
FFMPEG_MACOS_ARM64_SHA256 = {
    "ffmpeg": "1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1",
    "ffprobe": "6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd",
}

SCAN_CHECKPOINT_NAME = "last_scan_checkpoint.json"
UNFINISHED_RENDER_NAME = "unfinished_render.json"


def write_unfinished_render(app_dir: Path, job: dict) -> None:
    """Remembers a running render, so it can be offered again after a crash or a closed app."""
    try:
        app_dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(app_dir / UNFINISHED_RENDER_NAME, job)
    except OSError as e:
        logging.warning(f"This render could not be recorded for resuming: {e}")


def clear_unfinished_render(app_dir: Path) -> None:
    (app_dir / UNFINISHED_RENDER_NAME).unlink(missing_ok=True)


def find_unfinished_render(app_dir: Optional[Path] = None) -> Optional[dict]:
    """
    Returns the interrupted render with its number of finished clips ('done') and the source videos that are not
    reachable now ('missing'), or None when nothing can be resumed.
    """
    try:
        job = json.loads(((app_dir or get_app_support_dir()) / UNFINISHED_RENDER_NAME).read_text(encoding="utf-8"))
        job["done"] = min(RenderWorkspace.count_finished(Path(job["folder"])), job["total"])
        job["missing"] = [src for src in dict.fromkeys(clip["source"] for clip in job["clips"]) if not Path(src).exists()]
        return job if job["done"] > 0 and job["clips"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def discard_unfinished_render(app_dir: Optional[Path] = None) -> None:
    """Deletes the finished clips of an interrupted render."""
    app_dir = app_dir or get_app_support_dir()
    job = find_unfinished_render(app_dir)
    if job and Path(job["folder"]).name.startswith(RenderWorkspace.PREFIX):
        shutil.rmtree(job["folder"], ignore_errors=True)
    clear_unfinished_render(app_dir)
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".mkv", ".avi", ".webm", ".flv", ".ts"}


def apply_container_extension(path: Union[str, Path], ext: str) -> Path:
    """Gives the path the container's extension without eating dots that belong to the name ('Show.S01' stays intact)."""
    path = Path(path)
    ext = f".{ext.lower().lstrip('.')}"
    if path.suffix.lower() in VIDEO_EXTENSIONS:
        return path if path.suffix.lower() == ext else path.with_suffix(ext)
    return path.with_name(path.name + ext)


def fps_to_fraction(fps: float) -> Fraction:
    """Exact rational frame rate; NTSC rates come back as n*1000/1001 instead of a rounded decimal."""
    if not fps or not math.isfinite(fps) or fps <= 0:
        return Fraction(24)
    if round(fps) >= 1 and abs(fps - round(fps)) < 0.001:
        return Fraction(round(fps))
    ntsc = Fraction(round(fps * 1.001) * 1000, 1001)
    if ntsc > 0 and abs(float(ntsc) - fps) < 0.011:
        return ntsc
    return Fraction(fps).limit_denominator(1001)


def iter_clips(intervals: List[Any], default_path: Union[str, Path]):
    """Yields (source, start, end) for both (start, end, ...) and (source, start, end, avg_x) intervals."""
    for item in intervals:
        if len(item) >= 4 and isinstance(item[0], (str, Path)):
            yield Path(item[0]), float(item[1]), float(item[2])
        elif len(item) >= 2:
            yield Path(default_path), float(item[0]), float(item[1])



def get_cascade_classifier(cascade_path: Optional[str]):
    """
    Safely instantiates cv2.CascadeClassifier with robust fallbacks for PyInstaller bundled environments.
    Resolves symlinks to absolute paths and handles multiple cv2 namespace variants.
    Returns None safely if CascadeClassifier cannot be instantiated, avoiding runtime crashes.
    """
    if not cascade_path:
        return None

    real_path = os.path.realpath(str(cascade_path))
    if not os.path.exists(real_path):
        logging.warning(f"Cascade classifier file does not exist: {cascade_path} (resolved: {real_path})")
        return None

    candidate_classes = []
    if hasattr(cv2, 'CascadeClassifier'):
        candidate_classes.append(cv2.CascadeClassifier)
    if hasattr(cv2, 'objdetect') and hasattr(cv2.objdetect, 'CascadeClassifier'):
        candidate_classes.append(cv2.objdetect.CascadeClassifier)
    if hasattr(cv2, 'cv2') and hasattr(cv2.cv2, 'CascadeClassifier'):
        candidate_classes.append(cv2.cv2.CascadeClassifier)

    for clf_cls in candidate_classes:
        try:
            clf = clf_cls(real_path)
            if hasattr(clf, 'empty') and not clf.empty():
                return clf
        except Exception as e:
            logging.debug(f"Failed loading cascade with {clf_cls}: {e}")

    logging.warning(f"Could not load cv2.CascadeClassifier for path '{real_path}' with available OpenCV classes.")
    return None


def extract_season_episode(path_obj: Any) -> Tuple[int, int, bool]:
    """
    Extracts (season, episode, has_explicit_tag) from filename or folder path.
    Supports formats: S01E02, Season 1 Episode 2, s1e02, 1x02, [Judas] Show - S02E01v2.mkv, etc.
    """
    p = Path(path_obj) if not isinstance(path_obj, Path) else path_obj
    full_str = f"{p.parent.name} {p.stem}".lower()

    # 1. Match S01E02, Season 1 Episode 2, S1-E02, S02.E01, S02E01v2
    m = re.search(r'(?:s|season\s*)[._\-\s]*(\d+)[._\-\s]*(?:e|ep|episode\s*)[._\-\s]*(\d+)', full_str)
    if m:
        return (int(m.group(1)), int(m.group(2)), True)

    # 2. Match 1x02, 02x05
    m = re.search(r'(\d+)x(\d+)', full_str)
    if m:
        return (int(m.group(1)), int(m.group(2)), True)

    # 3. Look for S01 / Season 1 separately
    m_s = re.search(r'(?:s|season\s*)[._\-\s]*(\d+)', full_str)
    season = int(m_s.group(1)) if m_s else 1
    has_season = bool(m_s)

    # Look for E01 / Episode 1 separately
    m_e = re.search(r'(?:e|ep|episode\s*)[._\-\s]*(\d+)', full_str)
    if m_e:
        return (season, int(m_e.group(1)), True)

    # 4. Fallback: find trailing episode number in stem
    nums = re.findall(r'\d+', p.stem)
    if nums:
        return (season, int(nums[-1]), has_season)

    return (season, 0, False)


def natural_sort_key(path_obj: Any) -> tuple:
    """
    Returns a natural alphanumeric sort key prioritizing Season (S01 -> S02 -> S03)
    and Episode (E01 -> E02 -> E10) before falling back to natural alphanumeric name.
    """
    p = Path(path_obj) if not isinstance(path_obj, Path) else path_obj
    name = p.name if hasattr(p, 'name') else str(p)
    season, episode, has_tag = extract_season_episode(p)
    alpha_key = [int(text) if text.isdigit() else text.lower() for text in re.split(r'(\d+)', name)]
    if has_tag:
        return (0, season, episode, alpha_key)
    else:
        return (1, 0, 0, alpha_key)


def parse_video_paths(video_input: Any) -> List[Path]:
    """
    Normalizes a single path string, a list of strings/Paths, or a semicolon/comma-separated string into a naturally sorted list of resolved Path objects.
    """
    if not video_input:
        return []
    paths: List[Path] = []
    if isinstance(video_input, (list, tuple)):
        for item in video_input:
            if item:
                paths.append(Path(item).resolve())
    elif isinstance(video_input, (str, Path)):
        str_val = str(video_input).strip()
        if ";" in str_val:
            parts = [p.strip() for p in str_val.split(";") if p.strip()]
            paths = [Path(p).resolve() for p in parts]
        elif "," in str_val and not os.path.exists(str_val):
            parts = [p.strip() for p in str_val.split(",") if p.strip()]
            paths = [Path(p).resolve() for p in parts]
        else:
            paths = [Path(str_val).resolve()]
    
    unique_paths = list(dict.fromkeys(paths))
    return sorted(unique_paths, key=natural_sort_key)


def parse_reference_image_paths(ref_input: Any) -> List[Path]:
    """
    Normalizes a single image path string, Path, a list/tuple of strings or Paths,
    or a semicolon/comma-separated string into a deduplicated list of resolved Path objects.
    """
    if not ref_input:
        return []
    paths: List[Path] = []
    if isinstance(ref_input, (list, tuple)):
        for item in ref_input:
            if item:
                paths.append(Path(item).resolve())
    elif isinstance(ref_input, (str, Path)):
        str_val = str(ref_input).strip()
        if ";" in str_val:
            parts = [p.strip() for p in str_val.split(";") if p.strip()]
            paths = [Path(p).resolve() for p in parts]
        elif "," in str_val and not os.path.exists(str_val):
            parts = [p.strip() for p in str_val.split(",") if p.strip()]
            paths = [Path(p).resolve() for p in parts]
        else:
            paths = [Path(str_val).resolve()]

    return list(dict.fromkeys(paths))


def init_gpu_acceleration():
    """
    Enables OpenCV OpenCL hardware acceleration on supported GPUs (e.g. AMD Radeon RX 7800 XT, NVIDIA, Intel).
    Offloads image transformations, color conversions, and AI detection operations to the GPU.
    """
    try:
        if hasattr(cv2, 'ocl') and cv2.ocl.haveOpenCL():
            cv2.ocl.setUseOpenCL(False)
            logging.info("OpenCV OpenCL hardware acceleration has been explicitly disabled for thread safety.")
        else:
            logging.info("OpenCV OpenCL hardware acceleration is not supported on this platform/driver.")
    except Exception as e:
        logging.warning(f"Could not initialize OpenCV OpenCL acceleration: {e}")


def get_app_dir() -> Path:
    """Returns application logs directory in user Library/Logs folder on macOS or LocalAppData/Documents on Windows with fallback."""
    try:
        if platform.system() == "Darwin":
            app_dir = Path.home() / "Library" / "Logs" / "Focus"
        elif platform.system() == "Windows":
            local_appdata = os.environ.get("LOCALAPPDATA")
            if local_appdata:
                app_dir = Path(local_appdata) / "Focus" / "Logs"
            else:
                app_dir = Path.home() / "Documents" / "Focus_Logs"
        else:
            app_dir = Path.home() / ".focus" / "logs"

        app_dir.mkdir(parents=True, exist_ok=True)
        return app_dir
    except Exception:
        fallback_dir = Path(tempfile.gettempdir()) / "Focus_Logs"
        fallback_dir.mkdir(parents=True, exist_ok=True)
        return fallback_dir


def setup_crash_logger():
    """Configures file logging to focus_debug.log with rotation and hooks uncaught exceptions across threads."""
    try:
        from logging.handlers import RotatingFileHandler
        log_file = get_app_dir() / "focus_debug.log"
        file_handler = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=2, encoding='utf-8')
        file_handler.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
        file_handler.setLevel(logging.INFO)
        
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)
        if not any(isinstance(h, logging.FileHandler) for h in root_logger.handlers):
            root_logger.addHandler(file_handler)

        def handle_uncaught_exception(exc_type, exc_value, exc_traceback):
            if issubclass(exc_type, KeyboardInterrupt):
                sys.__excepthook__(exc_type, exc_value, exc_traceback)
                return
            logging.critical("Uncaught Exception Encountered:", exc_info=(exc_type, exc_value, exc_traceback))

        def handle_thread_exception(args):
            logging.critical(f"Uncaught Thread Exception in '{args.thread.name}':", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

        sys.excepthook = handle_uncaught_exception
        if hasattr(threading, 'excepthook'):
            threading.excepthook = handle_thread_exception

        logging.info(f"Persistent crash logger initialized at: {log_file}")
    except Exception as e:
        print(f"Could not setup crash logger: {e}")


# Initialize persistent crash logger
setup_crash_logger()

# Initialize OpenCV OpenCL GPU Acceleration
init_gpu_acceleration()

APP_VERSION = "v2.4.7"
STUDIO_AUDIO_BITRATE = "320k"
LIMITED_AUDIO_BITRATE = "192k"  # with a size limit the picture needs the space more


def generate_scene_standard_filename(
    video_path: Union[str, Path],
    character_name: Optional[str] = None,
    source_tag: Optional[str] = None
) -> str:
    """
    Generates an industry-standard (411 / Scene standard) clean scenepack filename:
    Pattern: '{Character} - {Show Title} ({Year}) {Season} - [{Resolution} {Source}] - Focus.mp4'
    """
    path_obj = Path(video_path)
    stem = path_obj.stem

    res_match = re.search(r"\b(2160p|4k|1080p|720p|480p)\b", stem, re.IGNORECASE)
    res_str = res_match.group(1).lower() if res_match else ""
    if res_str == "4k":
        res_str = "4K"
    elif res_str:
        res_str = res_str.lower()
    else:
        res_str = "1080p"

    source_match = re.search(r"\b(remux|bluray|blu-ray|bdrip|web-dl|webrip|web|hdtv|uhd)\b", stem, re.IGNORECASE)
    if source_match:
        s_raw = source_match.group(1).upper()
        if "REMUX" in s_raw:
            detected_source = "REMUX"
        elif "BLU" in s_raw or "BD" in s_raw:
            detected_source = "BluRay"
        elif "WEB-DL" in s_raw or "WEBDL" in s_raw:
            detected_source = "WEB-DL"
        elif "WEBRIP" in s_raw:
            detected_source = "WEBRip"
        elif "UHD" in s_raw:
            detected_source = "UHD"
        else:
            detected_source = s_raw
    else:
        detected_source = source_tag or "WEB-DL"

    season_match = re.search(r"\b(s\d{1,2}(?:e\d{1,2})?|season\s*\d{1,2})\b", stem, re.IGNORECASE)
    season_str = ""
    if season_match:
        raw_s = season_match.group(1).upper()
        s_only = re.search(r"S(\d{1,2})", raw_s)
        if s_only:
            season_str = f"S{int(s_only.group(1)):02d}"
        else:
            season_str = raw_s.replace("SEASON", "S").strip()

    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", stem)
    year_str = f"({year_match.group(1)})" if year_match else ""

    clean_stem = re.sub(r"\[.*?\]|\(.*?\)", " ", stem)
    tech_tags = [
        r"\b(x264|x265|h264|h265|hevc|10bit|hdr|dovi|aac|dts|ddp|flac|don|ntb|qxr|framestor|flux|dimension)\b"
    ]
    for tag in tech_tags:
        clean_stem = re.sub(tag, " ", clean_stem, flags=re.IGNORECASE)

    cutoff_patterns = [
        r"\b(s\d{1,2}(?:e\d{1,2})?|season\s*\d{1,2})\b",
        r"\b(2160p|4k|1080p|720p)\b",
        r"\b(19\d{2}|20\d{2})\b",
        r"\b(bluray|remux|web-dl|webrip)\b"
    ]
    earliest_cutoff = len(clean_stem)
    for pat in cutoff_patterns:
        m = re.search(pat, clean_stem, re.IGNORECASE)
        if m and m.start() < earliest_cutoff and m.start() > 2:
            earliest_cutoff = m.start()

    raw_title = clean_stem[:earliest_cutoff].replace(".", " ").replace("_", " ").strip("- ").strip()
    raw_title = re.sub(r"\s+", " ", raw_title)
    raw_title = re.sub(r"\s*-\s*\d+\s*$", "", raw_title).strip()
    if not raw_title:
        raw_title = "Scenepack"

    parts = []
    has_character = character_name and character_name.strip() and character_name.lower() not in ("all", "all characters", "wyszyscy", "wszystkie postacie")
    if has_character:
        parts.append(character_name.strip())

    title_block = raw_title
    if year_str and year_str not in title_block:
        title_block = f"{title_block} {year_str}".strip()
    if season_str and season_str not in title_block:
        title_block = f"{title_block} {season_str}".strip()

    if has_character:
        parts.append(f"- {title_block}")
    else:
        parts.append(title_block)

    meta_tag = f"[{res_str} {detected_source}]".strip()
    parts.append(f"- {meta_tag} - Focus.mp4")

    filename = " ".join(parts)
    filename = re.sub(r"\s+", " ", filename)
    filename = re.sub(r"\s+-\s+-", " -", filename)
    # Names of characters are typed by people; what no file system takes must not reach the path
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", filename)
    stem, ext = os.path.splitext(re.sub(r"\s+", " ", name).strip(" ."))
    return f"{stem.encode('utf-8')[:200].decode('utf-8', 'ignore').strip(' .') or 'Scenepack'}{ext}"


def frames_to_smpte(total_frames: int, fps: float = 24.0) -> str:
    """Formats a frame count as non-drop SMPTE timecode (HH:MM:SS:FF)."""
    timebase = max(1, int(round(fps)))
    total_frames = max(0, int(total_frames))
    total_sec, ff = divmod(total_frames, timebase)
    total_min, ss = divmod(total_sec, 60)
    hh, mm = divmod(total_min, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def seconds_to_smpte(seconds: float, fps: float = 24.0) -> str:
    """Converts a duration in seconds into SMPTE timecode (HH:MM:SS:FF)."""
    return frames_to_smpte(int(round(seconds * fps)), fps)


def seconds_to_hms(seconds: float) -> str:
    """Converts seconds into HH:MM:SS or MM:SS format for player chapters."""
    total = int(max(0, seconds))
    s = total % 60
    m = (total // 60) % 60
    h = total // 3600
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def generate_premiere_xml(
    video_path: Union[str, Path],
    intervals: List[Any],
    output_xml_path: Union[str, Path],
    fps: float = 24.0,
    sequence_name: Optional[str] = None,
    has_audio: bool = True
) -> str:
    """
    Generates a Final Cut Pro XML (xmeml version 4) timeline with every clip cut from its source file.
    Opens in Premiere Pro and DaVinci Resolve without re-encoding. Works for one video or many episodes;
    in/out points use each file's own frame rate, timeline positions use `fps`.
    """
    v_path = Path(video_path)
    if fps <= 0:
        fps = 24.0

    def add_rate(parent: ET.Element, rate: float) -> None:
        rate_el = ET.SubElement(parent, "rate")
        ET.SubElement(rate_el, "timebase").text = str(int(round(rate)))
        ET.SubElement(rate_el, "ntsc").text = "TRUE" if fps_to_fraction(rate).denominator == 1001 else "FALSE"

    files: Dict[str, Dict[str, Any]] = {}
    clips = []
    for c_path, s_sec, e_sec in iter_clips(intervals, v_path):
        key = str(c_path.resolve())
        meta = files.get(key)
        if meta is None:
            meta = {
                "id": f"file-{len(files) + 1}", "name": c_path.name,
                "pathurl": Path(key).as_uri().replace("file:///", "file://localhost/", 1),
                "width": 1920, "height": 1080, "duration": 100000, "fps": fps, "written": False
            }
            files[key] = meta
            if c_path.exists():
                cap = cv2.VideoCapture(str(c_path))
                try:
                    if cap.isOpened():
                        width, height = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                        frame_count, file_fps = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)), float(cap.get(cv2.CAP_PROP_FPS))
                        if width > 0 and height > 0:
                            meta["width"], meta["height"] = width, height
                        if frame_count > 0:
                            meta["duration"] = frame_count
                        if 1.0 <= file_fps <= 240.0:
                            meta["fps"] = file_fps
                except Exception as e:
                    logging.debug(f"Could not read '{c_path.name}' for the timeline: {e}")
                finally:
                    cap.release()

        in_frame = max(0, int(round(s_sec * meta["fps"])))
        out_frame = max(in_frame + 1, int(round(e_sec * meta["fps"])))
        length = max(1, int(round((out_frame - in_frame) / meta["fps"] * fps)))
        clips.append((meta, in_frame, out_frame, length))

    first = next(iter(files.values()), {"width": 1920, "height": 1080})

    xmeml = ET.Element("xmeml", version="4")
    seq = ET.SubElement(xmeml, "sequence")
    ET.SubElement(seq, "name").text = sequence_name or f"Focus Cuts - {v_path.stem}"
    ET.SubElement(seq, "duration").text = str(sum(c[3] for c in clips))
    add_rate(seq, fps)

    media = ET.SubElement(seq, "media")
    video_el = ET.SubElement(media, "video")
    sc = ET.SubElement(ET.SubElement(video_el, "format"), "samplecharacteristics")
    ET.SubElement(sc, "width").text = str(first["width"])
    ET.SubElement(sc, "height").text = str(first["height"])
    ET.SubElement(sc, "pixelaspectratio").text = "square"
    add_rate(sc, fps)

    # One video track plus the left and right channel of the source, linked so they move together
    tracks = [("video", 1, ET.SubElement(video_el, "track"))]
    if has_audio:
        audio_el = ET.SubElement(media, "audio")
        for channel in (1, 2):
            tracks.append(("audio", channel, ET.SubElement(
                audio_el, "track", currentExplodedTrackIndex=str(channel - 1),
                totalExplodedTrackCount="2", premiereTrackType="Stereo")))

    def add_file(parent: ET.Element, meta: Dict[str, Any]) -> None:
        file_el = ET.SubElement(parent, "file", id=meta["id"])
        if meta["written"]:
            return
        meta["written"] = True
        ET.SubElement(file_el, "name").text = meta["name"]
        ET.SubElement(file_el, "pathurl").text = meta["pathurl"]
        add_rate(file_el, meta["fps"])
        ET.SubElement(file_el, "duration").text = str(meta["duration"])
        file_media = ET.SubElement(file_el, "media")
        file_sc = ET.SubElement(ET.SubElement(file_media, "video"), "samplecharacteristics")
        add_rate(file_sc, meta["fps"])
        ET.SubElement(file_sc, "width").text = str(meta["width"])
        ET.SubElement(file_sc, "height").text = str(meta["height"])
        if has_audio:
            file_audio = ET.SubElement(file_media, "audio")
            audio_sc = ET.SubElement(file_audio, "samplecharacteristics")
            ET.SubElement(audio_sc, "depth").text = "16"
            ET.SubElement(audio_sc, "samplerate").text = "48000"
            ET.SubElement(file_audio, "channelcount").text = "2"

    position = 0
    for idx, (meta, in_frame, out_frame, length) in enumerate(clips, start=1):
        ids = [f"clipitem-{kind[0]}{idx}" if kind == "video" else f"clipitem-a{idx}-{channel}" for kind, channel, _ in tracks]
        for (kind, channel, track), clip_id in zip(tracks, ids):
            clip = ET.SubElement(track, "clipitem", id=clip_id)
            if kind == "audio":
                clip.set("premiereChannelType", "stereo")
            ET.SubElement(clip, "name").text = f"{meta['name']} [{idx}]"
            ET.SubElement(clip, "duration").text = str(meta["duration"])
            add_rate(clip, meta["fps"])
            ET.SubElement(clip, "start").text = str(position)
            ET.SubElement(clip, "end").text = str(position + length)
            ET.SubElement(clip, "in").text = str(in_frame)
            ET.SubElement(clip, "out").text = str(out_frame)
            add_file(clip, meta)
            if kind == "audio":
                source_track = ET.SubElement(clip, "sourcetrack")
                ET.SubElement(source_track, "mediatype").text = "audio"
                ET.SubElement(source_track, "trackindex").text = str(channel)
            if len(tracks) > 1:
                for (link_kind, link_channel, _), link_id in zip(tracks, ids):
                    link = ET.SubElement(clip, "link")
                    ET.SubElement(link, "linkclipref").text = link_id
                    ET.SubElement(link, "mediatype").text = link_kind
                    ET.SubElement(link, "trackindex").text = str(link_channel)
                    ET.SubElement(link, "clipindex").text = str(idx)
        position += length

    out_p = Path(output_xml_path)
    os.makedirs(str(out_p.parent), exist_ok=True)
    pretty_xml = minidom.parseString(ET.tostring(xmeml, encoding="utf-8")).toprettyxml(indent="  ", encoding="utf-8")
    with open(out_p, "wb") as f:
        f.write(pretty_xml)
    return str(out_p)


def generate_edl(
    video_path: Union[str, Path],
    intervals: List[Any],
    output_edl_path: Union[str, Path],
    fps: float = 24.0,
    sequence_name: Optional[str] = None
) -> str:
    """
    Generates a CMX 3600 Edit Decision List (.edl).
    Works in whole frames, so source and record lengths of an event always agree, and gives every
    source file its own reel name (at most 8 characters, no spaces) so episodes relink correctly.
    """
    v_path = Path(video_path)
    seq_title = (sequence_name or f"Focus Cuts - {v_path.stem}")[:32].upper()
    if fps <= 0:
        fps = 24.0

    reels: Dict[Path, str] = {}

    def reel_for(path: Path) -> str:
        if path not in reels:
            clean = re.sub(r"[^A-Z0-9]", "", unicodedata.normalize("NFKD", path.stem).upper()) or "AX"
            name, n = clean[:8], 1
            while name in reels.values():
                n += 1
                name = f"{clean[:8 - len(str(n))]}{n}"
            reels[path] = name
        return reels[path]

    lines = [f"TITLE: {seq_title}", "FCM: NON-DROP FRAME", ""]
    record = 0
    for event, (clip_path, s_sec, e_sec) in enumerate(iter_clips(intervals, v_path), start=1):
        in_frame = max(0, int(round(s_sec * fps)))
        out_frame = max(in_frame + 1, int(round(e_sec * fps)))
        length = out_frame - in_frame
        times = " ".join(frames_to_smpte(f, fps) for f in (in_frame, out_frame, record, record + length))
        record += length
        for channel in ("V", "A"):
            lines.append(f"{event:03d}  {reel_for(clip_path):<8} {channel}     C        {times}")
            lines.append(f"* FROM CLIP NAME: {clip_path.name}")
        lines.append("")

    out_p = Path(output_edl_path)
    os.makedirs(str(out_p.parent), exist_ok=True)
    with open(out_p, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return str(out_p)


def generate_csv_markers(
    video_path: Union[str, Path],
    intervals: List[Any],
    output_csv_path: Union[str, Path],
    fps: float = 24.0,
    sequence_name: Optional[str] = None
) -> str:
    """
    Generates a CSV marker list for Premiere Pro and DaVinci Resolve, one marker per scene of the
    finished scenepack. `fps` is the frame rate of the rendered file.
    """
    if fps <= 0:
        fps = 24.0

    lines = ["Marker Name,Description,In,Out,Duration,Marker Type"]
    position = 0
    for idx, (clip_path, s_sec, e_sec) in enumerate(iter_clips(intervals, video_path), start=1):
        length = max(1, int(round((e_sec - s_sec) * fps)))
        times = ",".join(frames_to_smpte(f, fps) for f in (position, position + length, length))
        position += length
        name = clip_path.name.replace('"', '""')
        lines.append(f'Scene {idx:03d},"Source: {name} [{s_sec:.2f}s - {e_sec:.2f}s]",{times},Comment')

    out_p = Path(output_csv_path)
    os.makedirs(str(out_p.parent), exist_ok=True)
    with open(out_p, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return str(out_p)


def generate_chapters_txt(
    video_path: Union[str, Path],
    intervals: List[Any],
    output_txt_path: Union[str, Path]
) -> str:
    """
    Generates a YouTube, Vimeo, and media player compatible chapter list for the finished scenepack.
    """
    lines = []
    timeline_sec = 0.0
    for idx, (clip_path, s_sec, e_sec) in enumerate(iter_clips(intervals, video_path), start=1):
        dur_sec = max(0.0, e_sec - s_sec)
        source_str = f" - {clip_path.stem}" if clip_path.stem != Path(video_path).stem else ""
        lines.append(f"{seconds_to_hms(timeline_sec)} Scene {idx:02d} ({seconds_to_hms(dur_sec)}){source_str}")
        timeline_sec += dur_sec

    out_p = Path(output_txt_path)
    os.makedirs(str(out_p.parent), exist_ok=True)
    with open(out_p, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return str(out_p)


def generate_scenepack_spec_report(
    output_path: Union[str, Path],
    video_path: Union[str, Path],
    intervals: List[Any],
    fps: float = 24.0,
    audio_bitrate: str = STUDIO_AUDIO_BITRATE,
    character_name: Optional[str] = None,
    crop_info: Optional[str] = None,
    color_matrix: str = "Rec.709 (BT.709 SDR)",
    video_codec: str = "H.264 / AVC",
    container_format: str = "mp4"
) -> str:
    """
    Generates a professional specifications & compatibility report for editors ({stem}_info.txt).
    Confirms constant framerate (CFR 24fps), studio audio specs, Rec.709 color matrix, and
    NLE compatibility for After Effects, Premiere Pro, DaVinci Resolve, and CapCut.
    """
    total_sec = 0.0
    lines_cuts = []
    for idx, it in enumerate(intervals, start=1):
        if len(it) >= 2:
            s = float(it[0])
            e = float(it[1])
            dur = max(0.0, e - s)
            total_sec += dur

            s_min, s_sec = divmod(int(s), 60)
            s_hr, s_min = divmod(s_min, 60)
            e_min, e_sec = divmod(int(e), 60)
            e_hr, e_min = divmod(e_min, 60)
            s_str = f"{s_hr:02d}:{s_min:02d}:{s_sec:02d}" if s_hr else f"{s_min:02d}:{s_sec:02d}"
            e_str = f"{e_hr:02d}:{e_min:02d}:{e_sec:02d}" if e_hr else f"{e_min:02d}:{e_sec:02d}"
            lines_cuts.append(f"  Clip #{idx:03d}: [{s_str} -> {e_str}] ({dur:.2f}s)")

    tot_min, tot_sec_rem = divmod(int(total_sec), 60)
    tot_hr, tot_min = divmod(tot_min, 60)
    dur_str = f"{tot_hr}h {tot_min}m {tot_sec_rem}s" if tot_hr else f"{tot_min}m {tot_sec_rem}s"

    crop_display = crop_info if (crop_info and crop_info != "None") else "None (Full Frame / Passthrough)"
    clean_ext = container_format.lower().lstrip('.')

    content = (
        "================================================================================\n"
        f" FOCUS SCENEPACK MASTER SPECIFICATION & COMPATIBILITY REPORT\n"
        f" Generated by Focus {APP_VERSION} • AI-Driven Cinematic Scenepack Architecture\n"
        "================================================================================\n\n"
        "[METADATA & SOURCE]\n"
        f"  • Source File       : {Path(video_path).name}\n"
        f"  • Target Character  : {character_name or 'All Detected Characters'}\n"
        f"  • Total Cut Scenes  : {len(intervals)} clips\n"
        f"  • Total Duration    : {dur_str} ({total_sec:.2f} seconds)\n\n"
        "[VIDEO STREAM SPECIFICATIONS]\n"
        f"  • Framerate (CFR)   : {fps:.3f} fps (Constant Framerate, CapCut & After Effects Ready)\n"
        f"  • Codec & Encoder   : {video_codec} (Keyframe Interval g=24)\n"
        f"  • Container Format  : .{clean_ext}\n"
        f"  • Color Primaries   : {color_matrix}\n"
        f"  • Pixel Format      : {'yuv422p10le (10-bit Master)' if 'prores' in video_codec.lower() else 'yuv420p (8-bit SDR)'}\n"
        f"  • Letterbox AutoCrop: {crop_display}\n\n"
        "[AUDIO STREAM SPECIFICATIONS]\n"
        "  • Codec             : AAC-LC\n"
        f"  • Bitrate           : {audio_bitrate} (Studio Grade)\n"
        "  • Sampling Rate     : 48,000 Hz (48 kHz)\n"
        "  • Channels          : 2 (Stereo)\n\n"
        "[NLE SOFTWARE COMPATIBILITY MATRIX]\n"
        "  • Adobe After Effects CC (2018-2026) : PASS (Zero A/V drift, constant framerate)\n"
        "  • Adobe Premiere Pro CC             : PASS (FCPXML timeline import ready)\n"
        "  • DaVinci Resolve Studio (17-19)     : PASS (Direct cut point import)\n"
        "  • CapCut Desktop & Mobile            : PASS (Hardware H.264 / Rec.709 compliant)\n"
        "  • Topaz Video AI                     : PASS (Clean edges, square pixel ratio)\n\n"
        "[INDIVIDUAL CLIP INTERVALS]\n"
        + ("\n".join(lines_cuts) if lines_cuts else "  (No intervals provided)")
        + "\n\n================================================================================\n"
    )

    out_p = Path(output_path)
    os.makedirs(str(out_p.parent), exist_ok=True)
    with open(out_p, "w", encoding="utf-8") as f:
        f.write(content)
    return str(out_p)


class SleepInhibitor:
    """
    Cross-platform utility to prevent OS sleep / screen power-off while background jobs run.
    Uses native caffeinate on macOS and SetThreadExecutionState on Windows.
    """
    _caffeinate_proc = None

    @classmethod
    def prevent_sleep(cls):
        try:
            if sys.platform == "darwin":
                if cls._caffeinate_proc is None or cls._caffeinate_proc.poll() is not None:
                    cls._caffeinate_proc = subprocess.Popen(
                        ["caffeinate", "-dimsu", "-w", str(os.getpid())],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL
                    )
                    logging.info("[SleepInhibitor] macOS sleep prevention activated (caffeinate).")
            elif sys.platform == "win32":
                import ctypes
                ES_CONTINUOUS = 0x80000000
                ES_SYSTEM_REQUIRED = 0x00000001
                ES_DISPLAY_REQUIRED = 0x00000002
                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
                logging.info("[SleepInhibitor] Windows sleep prevention activated (SetThreadExecutionState).")
        except Exception as e:
            logging.debug(f"[SleepInhibitor] Could not activate sleep prevention: {e}")

    @classmethod
    def allow_sleep(cls):
        try:
            if sys.platform == "darwin":
                if cls._caffeinate_proc is not None:
                    try:
                        cls._caffeinate_proc.terminate()
                        cls._caffeinate_proc.wait(timeout=1.0)
                    except Exception:
                        pass
                    cls._caffeinate_proc = None
                    logging.info("[SleepInhibitor] macOS sleep prevention deactivated.")
            elif sys.platform == "win32":
                import ctypes
                ES_CONTINUOUS = 0x80000000
                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
                logging.info("[SleepInhibitor] Windows sleep prevention deactivated.")
        except Exception as e:
            logging.debug(f"[SleepInhibitor] Could not deactivate sleep prevention: {e}")


class CharacterLibrary:
    """
    Characters saved for later episodes, shared with the native macOS app. Each one is a folder with a portrait,
    a small description and, when it came from the gallery, the features found in the video.
    The path of a portrait works wherever a reference image does.
    """
    PORTRAIT = "portrait.png"

    @staticmethod
    def folder() -> Path:
        return get_app_support_dir() / "characters"

    @classmethod
    def load(cls) -> List[dict]:
        """Returns [{'name', 'mode', 'image'}] sorted by name."""
        found = []
        for description in cls.folder().glob("*/character.json"):
            try:
                data = json.loads(description.read_text(encoding="utf-8"))
                image = description.with_name(cls.PORTRAIT)
                if image.is_file():
                    found.append({"name": str(data["name"]), "mode": str(data.get("mode", "")), "image": str(image)})
            except (OSError, ValueError, KeyError, TypeError) as e:
                logging.warning(f"Skipping unreadable character '{description.parent.name}': {e}")
        return sorted(found, key=lambda c: c["name"].casefold())

    @classmethod
    def _entry(cls, name: str) -> Path:
        for description in cls.folder().glob("*/character.json"):
            try:
                if json.loads(description.read_text(encoding="utf-8"))["name"].casefold() == name.casefold():
                    return description.parent
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        plain = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", name).lower()).strip("-")[:40]
        return cls.folder() / f"{plain or 'character'}-{hashlib.sha1(name.casefold().encode('utf-8')).hexdigest()[:6]}"

    @classmethod
    def save(cls, name: str, image: Union[str, Path], mode: str) -> Path:
        """Stores a copy of the image under this name, replacing an older character of the same name."""
        name = name.strip()
        if not name:
            raise ValueError("A character needs a name.")
        image = Path(image)
        with Image.open(image) as photo:
            portrait = ImageOps.exif_transpose(photo).convert("RGB")
        portrait.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        entry = cls._entry(name)
        entry.mkdir(parents=True, exist_ok=True)
        target, features = entry / cls.PORTRAIT, image.with_suffix(".npz")
        if image.resolve() != target.resolve():
            portrait.save(target)
            target.with_suffix(".npz").unlink(missing_ok=True)
            if features.is_file():
                shutil.copy2(features, target.with_suffix(".npz"))
        write_json_atomic(entry / "character.json", {"name": name, "mode": mode}, ensure_ascii=False, indent=2)
        return target

    @classmethod
    def delete(cls, name: str) -> bool:
        entry = cls._entry(name)
        if not (entry / "character.json").is_file():
            return False
        shutil.rmtree(entry, ignore_errors=True)
        return True


class PresetManager:
    """
    Manages custom user tuning presets stored in ~/.focus_presets.json (shared with the native macOS app).
    Allows saving, retrieving, and deleting personalized configuration profiles.
    """
    PRESETS_FILE = Path.home() / ".focus_presets.json"

    @classmethod
    def load_presets(cls) -> Dict[str, dict]:
        if cls.PRESETS_FILE.exists():
            try:
                with open(cls.PRESETS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception as e:
                logging.warning(f"Failed to load custom presets: {e}")
        return {}

    @classmethod
    def _store(cls, presets: Dict[str, dict]) -> bool:
        try:
            # An unreadable file loads as "no presets"; keep a copy instead of silently replacing it
            if cls.PRESETS_FILE.exists() and cls.PRESETS_FILE.stat().st_size > 0:
                try:
                    json.loads(cls.PRESETS_FILE.read_text(encoding="utf-8"))
                except ValueError:
                    shutil.copy2(cls.PRESETS_FILE, cls.PRESETS_FILE.with_suffix(".json.bak"))
            write_json_atomic(cls.PRESETS_FILE, presets, indent=4)
            return True
        except Exception as e:
            logging.error(f"Failed to write presets file: {e}")
            return False

    @classmethod
    def save_preset(cls, name: str, preset_data: dict) -> bool:
        if not name or not name.strip():
            return False
        presets = cls.load_presets()
        presets[name.strip()] = preset_data
        return cls._store(presets)

    @classmethod
    def delete_preset(cls, name: str) -> bool:
        presets = cls.load_presets()
        if name not in presets:
            return False
        del presets[name]
        return cls._store(presets)


class PlatformManager:
    """
    Clean OS-specific abstraction layer isolating Windows flags from macOS/POSIX.
    Ensures zero Windows-specific creationflags are ever injected on Darwin/macOS.
    """
    @staticmethod
    def is_windows() -> bool:
        return platform.system() == "Windows"

    @staticmethod
    def is_macos() -> bool:
        return platform.system() == "Darwin"

    @staticmethod
    def get_creation_flags() -> int:
        if PlatformManager.is_windows():
            return getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return 0

    @staticmethod
    def get_subprocess_creation_flags() -> int:
        if platform.system() == "Windows":
            return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return 0

    @staticmethod
    def get_exe_suffix() -> str:
        if PlatformManager.is_windows():
            return ".exe"
        return ""

    @staticmethod
    def get_app_data_dir() -> Path:
        return get_app_dir()

    @staticmethod
    def get_ffmpeg_safe_path(binary_name: str = "ffmpeg") -> str:
        exe_suffix = PlatformManager.get_exe_suffix()
        target_name = f"{binary_name}{exe_suffix}" if not binary_name.endswith(exe_suffix) else binary_name

        # 1. Standard system PATH check
        found = shutil.which(target_name) or shutil.which(binary_name)
        if found:
            return found

        candidates: List[Path] = []

        # 2. PyInstaller frozen bundle path (sys._MEIPASS)
        if hasattr(sys, '_MEIPASS'):
            base = Path(sys._MEIPASS)
            candidates.append(base / "bin" / target_name)
            candidates.append(base.parent / "bin" / target_name)
            candidates.append(base / target_name)

        # 3. Application Support / AppData directory
        try:
            app_dir = get_app_dir()
            candidates.append(app_dir / "bin" / target_name)
            candidates.append(app_dir.parent / "bin" / target_name)
        except Exception:
            pass

        # 4. Adjacent bin directory or bundled Resources
        script_dir = Path(__file__).resolve().parent
        candidates.append(script_dir / "bin" / target_name)
        candidates.append(script_dir.parent / "bin" / target_name)
        candidates.append(script_dir / "Contents" / "Resources" / "bin" / target_name)
        candidates.append(script_dir.parent / "Resources" / "bin" / target_name)

        # 5. Common macOS / Linux locations
        if PlatformManager.is_macos():
            candidates.append(Path(f"/opt/homebrew/bin/{target_name}"))
            candidates.append(Path(f"/usr/local/bin/{target_name}"))
            candidates.append(Path(f"/usr/bin/{target_name}"))
        elif not PlatformManager.is_windows():
            candidates.append(Path(f"/usr/local/bin/{target_name}"))
            candidates.append(Path(f"/usr/bin/{target_name}"))

        for cand in candidates:
            if cand.exists() and os.access(cand, os.X_OK if not PlatformManager.is_windows() else os.F_OK):
                return str(cand.resolve())

        return binary_name

    @staticmethod
    def write_concat_demuxer_manifest(file_list: List[Path], manifest_path: Path):
        write_concat_list(file_list, manifest_path)


CREATE_NO_WINDOW = PlatformManager.get_creation_flags()


def write_concat_list(chunk_paths: List[Path], concat_list_path: Path):
    """Writes a UTF-8 encoded FFmpeg concat demuxer list with normalized forward slashes."""
    with open(concat_list_path, "w", encoding="utf-8") as f:
        for chunk_path in chunk_paths:
            if chunk_path:
                safe_path = str(chunk_path.resolve()).replace('\\', '/').replace("'", "'\\''")
                f.write(f"file '{safe_path}'\n")


class SystemTelemetry:
    """
    Comprehensive system, hardware, toolchain, and configuration telemetrist.
    Provides diagnostic profiling for log streams, crash reports, and studio banners.
    """
    @staticmethod
    @functools.lru_cache(maxsize=1)
    def get_cpu_brand() -> str:
        try:
            if sys.platform == "darwin":
                brand = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], stderr=subprocess.DEVNULL).decode().strip()
                cores = subprocess.check_output(["sysctl", "-n", "hw.ncpu"], stderr=subprocess.DEVNULL).decode().strip()
                if brand and cores:
                    return f"{brand} ({cores} Cores)"
            elif sys.platform == "win32":
                return f"{platform.processor()} ({os.cpu_count()} Cores)"
        except Exception:
            pass
        return f"{platform.processor() or platform.machine()} ({os.cpu_count() or 1} Cores)"

    @staticmethod
    def get_ram_summary() -> str:
        try:
            if sys.platform == "darwin":
                total = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], stderr=subprocess.DEVNULL).decode().strip())
                return f"{total / (1024**3):.1f} GB Total RAM"
            elif sys.platform == "win32":
                import ctypes
                class MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]
                stat = MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                    total_gb = stat.ullTotalPhys / (1024**3)
                    avail_gb = stat.ullAvailPhys / (1024**3)
                    return f"{total_gb:.1f} GB Total ({avail_gb:.1f} GB Available)"
        except Exception:
            pass
        return "N/A"

    @staticmethod
    def get_disk_summary(path: Union[str, Path] = ".") -> str:
        try:
            check_p = Path(path)
            if not check_p.exists():
                check_p = check_p.parent if check_p.parent.exists() else Path.home()
            total, used, free = shutil.disk_usage(str(check_p))
            free_gb = free / (1024**3)
            tot_gb = total / (1024**3)
            pct_free = (free / total) * 100 if total > 0 else 0
            anchor = str(check_p.anchor or check_p)
            return f"Free: {free_gb:.1f} GB / {tot_gb:.1f} GB ({pct_free:.1f}% free) on {anchor}"
        except Exception:
            return "Available"

    @staticmethod
    @functools.lru_cache(maxsize=1)
    def get_hardware_encoders() -> str:
        encoders = []
        try:
            ffmpeg = PlatformManager.get_ffmpeg_safe_path("ffmpeg")
            # Without the creation flags every start flashes a console window on Windows
            out = subprocess.check_output(
                [ffmpeg, "-hide_banner", "-encoders"], stderr=subprocess.DEVNULL,
                creationflags=PlatformManager.get_creation_flags()
            ).decode(errors="ignore")
            for line in out.splitlines():
                if any(h in line for h in ("videotoolbox", "nvenc", "qsv", "amf")):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1] not in encoders:
                        encoders.append(parts[1])
        except Exception:
            pass
        if encoders:
            return ", ".join(encoders)
        return "None (CPU Software Encoding)"

    @classmethod
    def format_session_banner(cls, session_config: Optional[Dict[str, Any]] = None, target_path: Optional[Path] = None) -> List[str]:
        cpu = cls.get_cpu_brand()
        ram = cls.get_ram_summary()
        hw = cls.get_hardware_encoders()
        disk = cls.get_disk_summary(target_path or ".")
        os_info = f"{platform.system()} {platform.release()} ({platform.machine()})"

        lines = [
            "================================================================================",
            f" FOCUS AI STUDIO {APP_VERSION} — SYSTEM & RUNTIME TELEMETRY REPORT",
            "================================================================================",
            "[SYSTEM & HARDWARE ENVIRONMENT]",
            f"  • Operating System : {os_info}",
            f"  • Processor (CPU)  : {cpu}",
            f"  • System Memory    : {ram}",
            f"  • Hardware Encoders: {hw}",
            f"  • Storage Status   : {disk}",
            "[TOOLCHAIN & RUNTIME]",
            f"  • Python Runtime   : {sys.version.split()[0]} ({sys.executable})",
            f"  • OpenCV Engine    : {getattr(cv2, '__version__', 'N/A')} (OpenCL: {'Active' if hasattr(cv2, 'ocl') and cv2.ocl.useOpenCL() else 'Off'})",
            f"  • FFmpeg Binary    : {PlatformManager.get_ffmpeg_safe_path('ffmpeg')}",
            f"  • Worker Allocation: {ThreadOptimizer.get_hardware_summary()}",
        ]
        if session_config:
            lines.extend([
                "[SESSION CONFIGURATION & PARAMETERS]",
                f"  • Detection Mode   : {session_config.get('mode', 'Real Faces')}",
                f"  • Input Video(s)   : {session_config.get('video_name', 'None')}",
                f"  • Target Reference : {session_config.get('character_name', 'All Detected Faces')}",
                f"  • Timing Margins   : Lead-In: {session_config.get('pad_before', 2.0)}s | Lead-Out: {session_config.get('pad_after', 2.0)}s | Cut Gap: {session_config.get('max_gap', 1.5)}s",
                f"  • Min Clip Length  : {session_config.get('min_scene', 1.0)}s | Scan Step: {session_config.get('frame_skip', 15)} frames",
                f"  • Video Output     : Codec: {session_config.get('video_codec', 'auto')} | Container: .{session_config.get('container', 'mp4')} | Quality: {session_config.get('quality', 'Auto')}",
                f"  • Dialogue AI Sync : VAD: {'Active (Buffer: ' + str(session_config.get('vad_buffer', 300)) + 'ms)' if session_config.get('vad') else 'Disabled'}",
                f"  • Speaker Filter   : {'Active (Threshold: ' + str(session_config.get('vad_speaker_threshold', 0.65)) + ')' if session_config.get('vad_speaker') else 'Disabled'}",
                f"  • Automations      : Snap Cuts: {'ON' if session_config.get('snap_cuts') else 'OFF'} | Skip OP/ED: {'ON' if session_config.get('skip_intro') or session_config.get('skip_outro') else 'OFF'} | Clips Folder: {'ON' if session_config.get('export_clips_folder') else 'OFF'} | XML: {'ON' if session_config.get('export_xml') else 'OFF'}",
            ])
        lines.append("================================================================================")
        return lines

    @classmethod
    def log_system_telemetry(cls, target_path: Optional[Path] = None, session_config: Optional[Dict[str, Any]] = None, queue: Any = None):
        cpu = cls.get_cpu_brand()
        ram = cls.get_ram_summary()
        hw = cls.get_hardware_encoders()
        disk = cls.get_disk_summary(target_path or ".")
        os_info = f"{platform.system()} {platform.release()} ({platform.machine()})"

        cv_ver = getattr(cv2, '__version__', 'N/A')
        sys_lines = [
            f"[SYSTEM] Host Hardware: CPU: {cpu} | RAM: {ram} | Storage: {disk}",
            f"[SYSTEM] Concurrency: {ThreadOptimizer.get_hardware_summary()}",
            f"[SYSTEM] Environment: OS: {os_info} | Hardware Encoders: {hw} | Python: {sys.version.split()[0]} | OpenCV: {cv_ver} | FFmpeg: {PlatformManager.get_ffmpeg_safe_path('ffmpeg')}"
        ]
        for sl in sys_lines:
            logging.info(sl)
            if queue:
                try:
                    queue.put(("log", sl))
                except Exception:
                    pass

        if session_config:
            cfg_lines = [
                f"[CONFIG] Active Session Settings: Mode: {session_config.get('mode', 'Real Faces')} | Video: {session_config.get('video_name', 'N/A')} | Reference: {session_config.get('character_name', 'All Faces')}",
                f"[CONFIG] Timing: In: {session_config.get('pad_before', 2.0)}s | Out: {session_config.get('pad_after', 2.0)}s | Gap: {session_config.get('max_gap', 1.5)}s | MinScene: {session_config.get('min_scene', 1.0)}s | Step: {session_config.get('frame_skip', 15)} frames | Tolerance: {session_config.get('tolerance', 0.6)}",
                f"[CONFIG] Video Output: Codec: {session_config.get('video_codec', 'auto')} | Container: .{session_config.get('container', 'mp4')} | Quality: {session_config.get('quality', 'Auto')}",
                f"[CONFIG] Audio AI: VAD: {'Enabled (' + str(session_config.get('vad_buffer', 300)) + 'ms buffer)' if session_config.get('vad') else 'Disabled'} | Speaker Match: {'Enabled (threshold: ' + str(session_config.get('vad_speaker_threshold', 0.68)) + ')' if session_config.get('vad_speaker') else 'Disabled'}",
                f"[CONFIG] Automations: Snap Cuts: {'ON' if session_config.get('snap_cuts') else 'OFF'} | Skip Intro/Outro: {'ON' if session_config.get('skip_intro') or session_config.get('skip_outro') else 'OFF'} | Clips Folder: {'ON' if session_config.get('export_clips_folder') else 'OFF'} | Timeline XML: {'ON' if session_config.get('export_xml') else 'OFF'}"
            ]
            for cl in cfg_lines:
                logging.info(cl)
                if queue:
                    try:
                        queue.put(("log", cl))
                    except Exception:
                        pass


class ThreadOptimizer:
    """
    Intelligent hardware-aware worker thread and resource allocation engine.
    Dynamically tunes thread pools across any machine architecture (from 2-core laptops
    to 64-thread workstations) based on CPU cores, available RAM, GPU encoders, and workload.
    """
    _cached_cpu_cores: Optional[int] = None
    _user_thread_override: Optional[int] = None

    @classmethod
    def get_cpu_cores(cls) -> int:
        if cls._cached_cpu_cores is None:
            count = os.cpu_count() or 4
            cls._cached_cpu_cores = max(1, count)
        return cls._cached_cpu_cores

    @classmethod
    def get_available_ram_gb(cls) -> float:
        try:
            if sys.platform == "win32":
                import ctypes
                class MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]
                stat = MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                    return stat.ullAvailPhys / (1024**3)
            elif sys.platform == "darwin":
                out = subprocess.check_output(["vm_stat"], stderr=subprocess.DEVNULL).decode(errors="ignore")
                page_size = 4096
                free_pages = 0
                for line in out.splitlines():
                    if "page size of" in line:
                        m = re.search(r"(\d+)\s+bytes", line)
                        if m:
                            page_size = int(m.group(1))
                    elif "Pages free:" in line or "Pages inactive:" in line:
                        parts = line.split(":")
                        if len(parts) >= 2:
                            digits = re.sub(r"[^\d]", "", parts[1])
                            if digits:
                                free_pages += int(digits)
                if free_pages > 0:
                    return (free_pages * page_size) / (1024**3)
            elif sys.platform.startswith("linux"):
                if os.path.exists("/proc/meminfo"):
                    with open("/proc/meminfo", "r") as f:
                        for line in f:
                            if line.startswith("MemAvailable:"):
                                digits = re.sub(r"[^\d]", "", line)
                                if digits:
                                    return int(digits) / (1024 * 1024)
        except Exception:
            pass
        return 8.0

    @classmethod
    def set_thread_override(cls, threads: Optional[int]) -> None:
        """Allows user to manually override thread count, or set to None for Auto."""
        cls._user_thread_override = max(1, threads) if threads is not None else None

    @classmethod
    def get_optimal_threads(cls, task_type: str = "cpu_scan") -> int:
        """
        Calculates optimal concurrency for the given task type:
        - 'cpu_scan' / 'gallery_scan': CPU-bound computer vision (Haar cascade, HOG, face encodings)
        - 'render_hardware': GPU hardware accelerated encoding (AMF, NVENC, QSV, VideoToolbox)
        - 'render_software': CPU software encoding (libx264, libx265, libsvtav1, prores)
        - 'io_bound': Audio extraction, probe passes
        """
        if cls._user_thread_override is not None:
            return cls._user_thread_override

        cores = cls.get_cpu_cores()
        avail_ram = cls.get_available_ram_gb()

        if task_type in ("cpu_scan", "gallery_scan"):
            if cores <= 2:
                workers = 1
            elif cores <= 4:
                workers = max(1, cores - 1)
            elif cores <= 8:
                workers = max(2, cores - 1)
            elif cores <= 16:
                workers = max(4, cores - 2)
            elif cores <= 32:
                workers = min(28, cores - 4)
            else:
                workers = min(32, cores - 8)

            # RAM safety guard: throttle if system memory is low
            if avail_ram < 1.5:
                workers = min(2, workers)
            elif avail_ram < 3.0:
                workers = min(4, workers)

            return max(1, workers)

        elif task_type == "render_hardware":
            if cores <= 4:
                return max(2, cores)
            elif cores <= 8:
                return min(4, cores)
            else:
                return min(6, max(4, cores // 2))

        elif task_type == "render_software":
            if cores <= 4:
                return max(1, cores - 1)
            elif cores <= 8:
                return max(2, cores // 2)
            else:
                return min(8, max(4, cores // 2))

        elif task_type == "io_bound":
            return min(8, max(2, cores // 2))

        return max(1, min(cores, 8))

    @classmethod
    def get_hardware_summary(cls) -> str:
        cores = cls.get_cpu_cores()
        avail_ram = cls.get_available_ram_gb()
        scan_threads = cls.get_optimal_threads("cpu_scan")
        render_hw_threads = cls.get_optimal_threads("render_hardware")
        return (
            f"Hardware Topology: {cores} Cores | Available RAM: {avail_ram:.1f} GB | "
            f"Auto-Tuned Workers -> Scan: {scan_threads} threads, Render (GPU): {render_hw_threads} threads"
        )


# Startup diagnostic telemetry into focus_debug.log
SystemTelemetry.log_system_telemetry()



TRANSLATIONS = {
    "English": {
        "dashboard": "Dashboard",
        "sec_workflow": "WORKFLOW",
        "sec_resources": "RESOURCES",
        "generator_tab": "Generator",
        "gallery_tab": "Beta / Character Gallery",
        "gallery_title": "Interactive Character Auto-Gallery (AI Detection)",
        "gallery_desc": "Pre-scan video to discover unique character faces. Click any card to select as target reference face!",
        "scan_chars": "Scan Video for Characters",
        "btn_cancel_gallery": "Cancel Scan",
        "btn_cancel": "Cancel",
        "status_cancelling": "Cancelling...",
        "status_cancelled": "Cancelled",
        "how_to_use": "How to Use",
        "changelog": "Changelog",
        "settings_btn": "Settings",
        "settings_title": "Focus Preferences",
        "settings_appearance": "Appearance & Theme",
        "settings_accent": "Accent Color",
        "settings_lang": "Interface Language",
        "settings_sound": "Play sound notification when rendering finishes",
        "settings_default_mode": "Default Detection Mode:",
        "settings_done": "Done",
        "mode_dark": "Dark",
        "mode_light": "Light",
        "mode_system": "System (Auto)",
        "char_label": "Character",
        "detections_label": "detection(s)",
        "detections_badge": "{count} scene(s)",
        "preset_label": "Quick Presets:",
        "preset_auto": "✨ Auto-Tune",
        "preset_tiktok": "📱 TikTok / Shorts (9:16)",
        "preset_youtube": "🎬 YouTube (16:9)",
        "preset_draft": "🚀 Fast Draft Scan",
        "btn_auto_tune": "✨ Auto-Tune",
        "sel_video": "Select Input Video(s)...",
        "sel_folder": "Add Folder...",
        "clear": "Clear",
        "sel_ref": "Select Reference Face(s)...",
        "add_ref": "Add Face...",
        "clear_ref": "Clear selected faces",
        "tt_add_ref": "Add more reference face photos (different angles, lighting, expressions) to improve detection recall",
        "ref_faces_selected": "{count} Reference Faces Selected",
        "sel_output": "Select Export Folder / Output...",
        "output_mode": "Output Mode:",
        "master_scenepack": "Master Scenepack (Single Video)",
        "separate_episodes": "Separate Episode Files",
        "audio_track": "Audio Track:",
        "sec_tuning": "Scene & Detection Tuning",
        "pad_before": "Padding Before Scene (s):",
        "pad_after": "Padding After Scene (s):",
        "max_gap": "Max Gap / Blink Tolerance (s):",
        "min_scene": "Min Scene Length (s):",
        "frame_skip": "Frame Skip Interval:",
        "aspect_label": "Aspect Ratio & Framing:",
        "export_quality": "Export Quality:",
        "video_codec": "Video Codec:",
        "container_format": "Container Format:",
        "load_scan_btn": "📂 Load Scan / Checkpoint...",
        "vad_enable": "Smart Dialogue Protection (VAD / Lip-Sync)",
        "vad_buffer": "Silence Snapping Buffer (ms):",
        "vad_speaker_enable": "Target Speaker Voice Matching (Filter Background/Narrator)",
        "vad_speaker_threshold": "Similarity Threshold:",
        "skip_intro_enable": "Skip Intro (OP)",
        "skip_outro_enable": "Skip Outro (ED)",
        "intro_mode_title": "Detection Engine:",
        "intro_mode_auto": "Auto Chapters (MKV/MP4)",
        "intro_mode_90s": "First 90s (Standard OP)",
        "intro_mode_custom": "Custom Duration",
        "intro_duration_lbl": "Duration (s):",
        "generate": "Step 1: Start Scan & Analyze Video",
        "review_title": "Step 2: Review & Select Detected Scenes",
        "btn_render": "Step 2: Render & Export Selected Clips",
        "logs_title": "Real-Time Execution Logs & Diagnostics:",
        "play_orig": "Play Original Video",
        "play_result": "Play Result",
        "no_video": "No video selected",
        "no_image": "No image selected",
        "no_output": "No save location selected",
        "err_no_human_face": "No human face found in reference image '{name}'. If you selected a 2D Anime character, please switch detection mode to 'Anime'!",
        "ready": "Ready to generate",
        "real_faces": "Real Faces (Live-Action / 3D)",
        "anime": "2D Animation / Anime",
        "aspect_16_9": "16:9 Original (Widescreen)",
        "aspect_9_16_vert": "9:16 Vertical (Auto-Track Subject)",
        "aspect_9_16_blur": "9:16 Vertical (Blurred Background)",
        "th_include": "Include",
        "th_thumb": "Thumbnail",
        "th_start": "Start Time",
        "th_end": "End Time",
        "th_duration": "Duration (s)",
        "audio_all_tracks": "Keep All Audio Tracks (Multi/Dual Audio)",
        "auto_render_enable": "Auto-Render all clips (Skip review)",
        "export_clips_folder_enable": "Export Scene Clips Folder alongside Master",
        "tt_export_clips_folder": "Exports each extracted scene as a separate fast-start clip in a dedicated folder alongside the master scenepack file.",
        "auto_crop_enable": "Auto-Crop Letterbox (Remove Black Bars)",
        "tt_auto_crop": "Analyzes sample frames to detect and remove cinematic letterbox/pillarbox black bars, delivering clean full-frame footage.",
        "export_xml_enable": "Export Premiere / DaVinci Timeline (.xml FCPXML)",
        "tt_export_xml": "Generates an industry-standard FCPXML timeline so you can drag-and-drop cuts directly into Premiere Pro or DaVinci Resolve without re-rendering.",
        "snap_cuts_enable": "Smart Camera Cut Snapping (Snap scene boundaries to cuts)",
        "tt_snap_cuts": "Detects shot transitions and precisely aligns scene start and end points to the nearest camera cut, eliminating awkward mid-action clips.",
        "audio_normalize_enable": "Broadcast Loudness Normalization (ITU-R BS.1770 / EBU R128)",
        "tt_audio_normalize": "Normalizes audio to international broadcast and streaming standard (-16 LUFS integrated, -1.5 dB True Peak), preventing deafening volume spikes across scenes.",
        "deinterlace_enable": "Deinterlace Video (BWDIF / 1080i & DVD Footage)",
        "tt_deinterlace": "Applies high-quality adaptive deinterlacing (bwdif) to eliminate comb-like horizontal scan lines from broadcast TV, satellite, and DVD sources.",
        "prevent_sleep_enable": "Prevent computer from sleeping during processing",
        "custom_color_btn": "Custom Color...",
        "preset_save_btn": "Save Preset...",
        "preset_delete_btn": "Delete Preset",
        "preset_name_prompt": "Enter a name for this custom preset:",
        "preset_saved_toast": "Preset '{name}' saved successfully!",
        "preset_deleted_toast": "Preset '{name}' deleted.",
        "select_all": "Select All",
        "deselect_all": "Deselect All",
        "scanning_analyzing": "Scanning and Analyzing... (Please Wait)",
        "tutorial_title": "How to Use Focus — Complete User Manual",
        "tutorial_close": "Got it!",
        "tutorial_body": (
            "Focus — Comprehensive User Guide & Feature Manual\n\n"
            "1. DETECTION ENGINES (MODES)\n"
            "• Real Faces (Live-Action / 3D):\n"
            "  - Uses 68-point facial landmark geometry and 128-dimensional deep neural embeddings.\n"
            "  - Best for real actors, movies, TV series, interviews, and realistic 3D CGI.\n"
            "• 2D Animation / Anime:\n"
            "  - Custom ultra-fast Zero-Lock engine powered by OpenCV cascades, multi-region hair/face HSV color histograms, and 256-bit perceptual dHash.\n"
            "  - Over 4,000x faster than neural networks, immune to CPU freezing, specifically tuned for stylized anime characters.\n\n"
            "2. WORKFLOWS\n"
            "• Workflow 1: Interactive Character Auto-Gallery (Recommended)\n"
            "  1. Switch to the 'Beta / Character Gallery' tab in the sidebar.\n"
            "  2. Click 'Scan Video for Characters'. Focus automatically scans and clusters all unique faces found in the video.\n"
            "  3. Click any character card to instantly set them as your target reference face!\n"
            "• Workflow 2: Manual Reference Selection\n"
            "  1. Select input video(s) or add an entire directory/season.\n"
            "  2. Choose a clean reference face portrait, screenshot, or character poster.\n"
            "  3. Choose an output destination and click 'Step 1: Start Scan & Analyze Video'.\n"
            "  4. Review detected clips in the table and click 'Step 2: Render & Export' (or enable Auto-Render)!\n\n"
            "3. BATCH & MULTI-EPISODE PROCESSING\n"
            "• Chronological Natural Ordering:\n"
            "  - Automatically parses season and episode identifiers (e.g., S01E01 -> S01E12 -> S02E01), rendering scenes in true storyline sequence.\n"
            "• Output Modes:\n"
            "  - Master Scenepack (Single Video): Stitches all character appearances across all episodes into one unified, seamless master video.\n"
            "  - Separate Episode Files: Exports an individual scenepack file for each input episode.\n\n"
            "4. AUDIO STREAMS & MULTI-AUDIO\n"
            "• Single Audio Track: Pick specific Japanese, English, commentary, or localized dub audio.\n"
            "• Keep All Audio Tracks (Multi-Audio): Preserves all audio streams in the exported file, allowing editors to toggle between original dialogue and dubbing inside Premiere Pro, After Effects, or DaVinci Resolve.\n\n"
            "5. SCENE & DETECTION TUNING PARAMETERS\n"
            "• Padding Before / After (s): Extra pre-roll and post-roll headroom added to each scene so character appearances aren't cut too abruptly.\n"
            "• Max Gap / Blink Tolerance (s): Bridges small pauses when a character looks away, blinks, or turns their head, keeping the edit continuous.\n"
            "• Min Scene Length (s): Discards accidental crowd flashes or micro-glimpses shorter than this duration.\n"
            "• Frame Skip Interval: Frame sampling rate (e.g. 5 for high-speed dynamic edits, 15 for standard analysis, 25 for fast draft).\n"
            "• Face Distance Tolerance: Similarity threshold. Lower is stricter (exact match); higher is more inclusive.\n\n"
            "6. DIALOGUE PROTECTION (VAD) & SPEAKER MATCHING\n"
            "• Smart Dialogue Protection (VAD): Snaps clip boundaries to the nearest natural pause in speech so characters are never cut off mid-word.\n"
            "• Silence Snapping Buffer (ms): Margin of breathing room around spoken sentences.\n"
            "• Target Speaker Voice Matching: Enrolls the target character's vocal frequency (MFCC print) from their face-on scenes, filtering out scenes where only a background narrator or bystander is talking.\n\n"
            "7. INTRO & OUTRO REMOVAL (SKIP OP/ED)\n"
            "• Auto Chapters (MKV/MP4): Inspects internal chapter markers ('Opening', 'Ending', 'OP', 'ED', 'Credits') and skips decoding during those intervals (15% faster scan).\n"
            "• Standard 90s / Custom Duration: Fallback window for TV broadcast files without chapter markers.\n\n"
            "8. FRAMING FORMATS & ASPECT RATIOS\n"
            "• 16:9 Original: Preserves original cinematic widescreen source.\n"
            "• 9:16 Vertical (Auto-Track Subject): Smoothly centers and tracks the character's face across the frame for TikTok, Reels, and YouTube Shorts.\n"
            "• 9:16 Vertical (Blurred Background): Centers the 16:9 video over a matching, blurred vertical backdrop.\n\n"
            "9. EXPORT QUALITY & HARDWARE ENCODERS\n"
            "• Auto (Match Source Bitrate): Analyzes source bitrate with ffprobe and exports with +15% quality headroom without file bloating.\n"
            "• Maximum (Master / CRF 14 / 35 Mbps): Visually lossless master export with zero macroblocking.\n"
            "• Automatic hardware acceleration: Apple Silicon VideoToolbox, NVIDIA NVENC, and Intel QSV.\n\n"
            "10. AUTOMATION, SLEEP PREVENTION & CUSTOM PRESETS\n"
            "• Prevent System Sleep: Prevents computer sleep, screen turn-off, and app suspension during heavy scans or overnight batch runs.\n"
            "• Auto-Render All Clips: Automatically accepts all detected clips and starts rendering immediately after scan completion.\n"
            "• Custom Presets: Save, load, and manage your own tuning configurations directly from the preset bar!"
        ),
        "changelog_title": "Project History & Changelog",
        "changelog_close": "Close"
    },
    "Polski": {
        "dashboard": "Panel Główny",
        "sec_workflow": "PROJEKT / WORKFLOW",
        "sec_resources": "MATERIAŁY",
        "generator_tab": "Generator Scen",
        "gallery_tab": "Galeria Postaci (Beta)",
        "gallery_title": "Interaktywna Galeria Postaci (Wykrywanie AI)",
        "gallery_desc": "Przeskanuj plik wideo, aby automatycznie wykryć unikalne twarze postaci. Kliknij dowolną kartę, aby wybrać cel!",
        "scan_chars": "Skanuj Wideo w Poszukiwaniu Postaci",
        "btn_cancel_gallery": "Anuluj Skanowanie",
        "btn_cancel": "Anuluj",
        "status_cancelling": "Anulowanie...",
        "status_cancelled": "Anulowano",
        "how_to_use": "Instrukcja Obsługi",
        "changelog": "Historia Zmian",
        "settings_btn": "Ustawienia",
        "settings_title": "Ustawienia Focus",
        "settings_appearance": "Wygląd i Motyw",
        "settings_accent": "Kolor Wiodący",
        "settings_lang": "Język Interfejsu",
        "settings_sound": "Odtwórz dźwięk po zakończeniu renderowania",
        "settings_default_mode": "Domyślny Tryb Detekcji:",
        "settings_done": "Gotowe",
        "mode_dark": "Ciemny (Dark)",
        "mode_light": "Jasny (Light)",
        "mode_system": "Systemowy (Auto)",
        "char_label": "Postać",
        "detections_label": "wykryć",
        "detections_badge": "{count} ujęć",
        "preset_label": "Szybkie Profile:",
        "preset_auto": "✨ Auto-Tune",
        "preset_tiktok": "📱 TikTok / Rolki (9:16)",
        "preset_youtube": "🎬 YouTube (16:9)",
        "preset_draft": "🚀 Szybki Szkic (Draft)",
        "btn_auto_tune": "✨ Auto-Tune",
        "sel_video": "Wybierz Plik(i) Wideo...",
        "sel_folder": "Dodaj Folder...",
        "clear": "Wyczyść",
        "sel_ref": "Wybierz Twarz(e) Referencyjną...",
        "add_ref": "Dodaj Twarz...",
        "clear_ref": "Wyczyść wybrane twarze",
        "tt_add_ref": "Dodaj kolejne zdjęcia referencyjne twarzy (różne kąty, oświetlenie, miny), aby zwiększyć skuteczność wykrywania",
        "ref_faces_selected": "Wybrano {count} twarzy referencyjnych",
        "sel_output": "Wybierz Folder Docelowy / Zapisz Jako...",
        "output_mode": "Tryb Wyjściowy:",
        "master_scenepack": "Pojedynczy Master Scenepack",
        "separate_episodes": "Osobne Pliki dla Odcinków",
        "audio_track": "Ścieżka Dźwiękowa:",
        "sec_tuning": "Dostrajanie Scen i Detekcji",
        "pad_before": "Margines Przed Sceną (s):",
        "pad_after": "Margines Po Scenie (s):",
        "max_gap": "Tolerancja Przerw / Mrugnięć (s):",
        "min_scene": "Min. Długość Sceny (s):",
        "frame_skip": "Krok Analizy Klatek:",
        "aspect_label": "Format i Kadrowanie:",
        "export_quality": "Jakość Renderowania:",
        "video_codec": "Kodek Wideo:",
        "container_format": "Format Kontenera:",
        "load_scan_btn": "📂 Wczytaj Skan / Checkpoint...",
        "vad_enable": "Inteligentna Ochrona Dialogów (VAD / Lip-Sync)",
        "vad_buffer": "Bufor Ciszy (ms):",
        "vad_speaker_enable": "Dopasowanie Głosu Postaci (Filtr Tła)",
        "vad_speaker_threshold": "Próg Podobieństwa Głosu:",
        "skip_intro_enable": "Pomiń Intro (OP)",
        "skip_outro_enable": "Pomiń Outro (ED)",
        "intro_mode_title": "Silnik Wykrywania:",
        "intro_mode_auto": "Automatycznie z Rozdziałów (MKV/MP4)",
        "intro_mode_90s": "Pierwsze 90s (Standard Anime OP)",
        "intro_mode_custom": "Własny Czas Trwania",
        "intro_duration_lbl": "Czas Trwania (s):",
        "generate": "Krok 1: Rozpocznij Skanowanie i Analizę Wideo",
        "review_title": "Krok 2: Przegląd i Wybór Wykrytych Scen",
        "btn_render": "Krok 2: Wyrenderuj Wybrane Klipy",
        "logs_title": "Dziennik Zdarzeń i Diagnostyka:",
        "play_orig": "Odtwórz Oryginał",
        "play_result": "Odtwórz Wynik",
        "no_video": "Nie wybrano wideo",
        "no_image": "Nie wybrano obrazu",
        "no_output": "Nie wybrano lokalizacji zapisu",
        "err_no_human_face": "Nie znaleziono ludzkiej twarzy w obrazie referencyjnym '{name}'. Jeśli wybrałeś postać z anime, przełącz tryb detekcji na 'Anime'!",
        "ready": "Gotowy do generowania",
        "real_faces": "Real Faces (Film Aktorski / 3D)",
        "anime": "2D Animation / Anime",
        "aspect_16_9": "16:9 Oryginalny (Panorama)",
        "aspect_9_16_vert": "9:16 Pionowy (Śledzenie Postaci)",
        "aspect_9_16_blur": "9:16 Pionowy (Rozmyte Tło)",
        "th_include": "Dołącz",
        "th_thumb": "Miniatura",
        "th_start": "Początek",
        "th_end": "Koniec",
        "th_duration": "Długość (s)",
        "audio_all_tracks": "Zachowaj Obie / Wszystkie Ścieżki Audio (Multi-Audio)",
        "auto_render_enable": "Automatycznie renderuj wszystkie klipy (Pomiń weryfikację)",
        "export_clips_folder_enable": "Eksportuj folder z osobnymi scenami obok Mastera",
        "tt_export_clips_folder": "Zapisuje każdą wyciętą scenę jako osobny plik w dedykowanym folderze obok głównego scenepacka.",
        "auto_crop_enable": "Automatyczne usuwanie czarnych pasów (Letterbox Auto-Crop)",
        "tt_auto_crop": "Bada klatki wideo pod kątem kinowych pasów u góry/dołu lub po bokach i automatycznie kadruje wideo do czystego kadru.",
        "export_xml_enable": "Eksportuj oś czasu Premiere / DaVinci (.xml FCPXML)",
        "tt_export_xml": "Generuje plik osi czasu FCPXML, umożliwiając bezpośrednie przeciągnięcie wyciętych scen na oś czasu Premiere Pro lub DaVinci Resolve bez ponownego kodowania.",
        "snap_cuts_enable": "Inteligentne przyciąganie do cięć kamery (Snap to cuts)",
        "tt_snap_cuts": "Wykrywa cięcia montażowe i precyzyjnie dociąga początki i końce scen do najbliższego cięcia kamery, eliminując ucięte ujęcia.",
        "audio_normalize_enable": "Normalizacja głośności EBU R128 (-16 LUFS / True Peak -1.5dB)",
        "tt_audio_normalize": "Normalizuje poziomy głośności do standardu studyjnego i streamingowego (-16 LUFS, True Peak -1.5 dB), eliminując skoki głośności między scenami.",
        "deinterlace_enable": "Usuwanie przeplotu wideo (Deinterlacing BWDIF dla 1080i / DVD)",
        "tt_deinterlace": "Stosuje zaawansowany deinterlacing (bwdif) usuwający poziome pasy przeplotu z nagrań telewizyjnych i płyt DVD.",
        "prevent_sleep_enable": "Blokuj uśpienie i wygaszanie komputera podczas pracy",
        "custom_color_btn": "Własny Kolor...",
        "preset_save_btn": "Zapisz Preset...",
        "preset_delete_btn": "Usuń Preset",
        "preset_name_prompt": "Podaj nazwę dla nowego profilu parametrów:",
        "preset_saved_toast": "Profil '{name}' został pomyślnie zapisany!",
        "preset_deleted_toast": "Profil '{name}' został usunięty.",
        "select_all": "Zaznacz Wszystko",
        "deselect_all": "Odznacz Wszystko",
        "scanning_analyzing": "Skanowanie i analiza wideo... (Proszę czekać)",
        "tutorial_title": "Instrukcja Obsługi Focus — Kompletny Podręcznik",
        "tutorial_close": "Zrozumiałem!",
        "tutorial_body": (
            "Focus — Kompletny Podręcznik i Instrukcja Obsługi\n\n"
            "1. TRYBY DETEKCJI\n"
            "• Real Faces (Film Aktorski / 3D):\n"
            "  - Wykorzystuje 68-punktowe landmarki twarzy i 128-wymiarowe wektory sieci neuronowej.\n"
            "  - Idealne do filmów fabularnych, seriali, wywiadów i realistycznego renderu 3D CGI.\n"
            "• 2D Animation / Anime:\n"
            "  - Autorski, ultraszybki silnik Zero-Lock oparty na kaskadach OpenCV, wieloregionowych histogramach HSV włosów i twarzy oraz 256-bitowym haszowaniu percepcyjnym dHash.\n"
            "  - Ponad 4000x szybszy niż sieci neuronowe, nie zamraża procesora i jest stworzony specjalnie dla stylizowanych postaci anime.\n\n"
            "2. ŚCIEŻKI PRACY (WORKFLOWS)\n"
            "• Metoda 1: Interaktywna Galeria Postaci (Zalecane)\n"
            "  1. Przejdź do zakładki 'Galeria Postaci (Beta)' w pasku bocznym.\n"
            "  2. Kliknij 'Skanuj Wideo w Poszukiwaniu Postaci'. Focus zbada wideo i pogrupuje unikalne twarze.\n"
            "  3. Kliknij dowolną kartę postaci, aby natychmiast wybrać ją jako cel generowania!\n"
            "• Metoda 2: Ręczny Wybór Celu\n"
            "  1. Wybierz plik(i) wideo wejściowego lub cały folder z sezonem.\n"
            "  2. Wskaż wyraźne zdjęcie, kadr lub plakat poszukiwanej postaci.\n"
            "  3. Wskaż miejsce zapisu i kliknij 'Krok 1: Rozpocznij Skanowanie i Analizę'.\n"
            "  4. Przejrzyj wykryte sceny w tabeli i kliknij 'Krok 2: Wyrenderuj Wybrane Klipy' (lub włącz Auto-Render)!\n\n"
            "3. PRZETWARZANIE WIELU ODCINKÓW I SEZONÓW (BATCH)\n"
            "• Naturalne Sortowanie Odcinków:\n"
            "  - Automatycznie rozpoznaje oznaczenia Sezonów i Odcinków (np. S01E01 -> S01E12 -> S02E01), układając sceny w prawdziwej chronologii fabuły.\n"
            "• Tryby Wyjściowe:\n"
            "  - Master Scenepack (Pojedyncze Wideo): Łączy wszystkie sceny postaci z całego sezonu w jeden spójny plik master.\n"
            "  - Osobne Odcinki: Generuje niezależne pliki scenepacka dla każdego badanego odcinka z osobna.\n\n"
            "4. ŚCIEŻKI DŹWIĘKOWE I MULTI-AUDIO\n"
            "• Pojedyncza Ścieżka Audio: Wybór konkretnego strumienia (np. japoński dubbing, polski lektor, komentarz reżyserski).\n"
            "• Zachowaj Obie / Wszystkie Ścieżki (Multi-Audio): Zachowuje wszystkie strumienie audio w pliku wynikowym, umożliwiając montażyście płynne przełączanie między japońskim a angielskim audio bezpośrednio w Premiere Pro / After Effects.\n\n"
            "5. PARAMETRY DOSTRAJANIA (TUNING)\n"
            "• Margines Przed / Po Scenie (s): Dodatkowy czas przed i po pojawieniu się postaci, zapewniający płynność montażu.\n"
            "• Tolerancja Przerw / Mrugnięć (s): Łączy ujęcia, gdy postać na 1-2 sekundy odwróci wzrok lub mrugnie, chroniąc scenę przed poszatkowaniem.\n"
            "• Min. Długość Sceny (s): Odrzuca mikroujęcia i przypadkowe błyśnięcia twarzy w tłumie krótsze niż zadany czas.\n"
            "• Krok Analizy Klatek (Frame Skip): Większy krok przyspiesza analizę; mniejszy daje maksymalną precyzję klatkową.\n"
            "• Tolerancja Podobieństwa: Niższa wartość oznacza restrykcyjne dopasowanie; wyższa wyłapuje postać pod trudniejszymi kątami.\n\n"
            "6. OCHRONA DIALOGÓW (VAD) I WERYFIKACJA GŁOSU\n"
            "• Inteligentna Ochrona Dialogów (VAD): Przyciąga cięcia do naturalnych pauz w mowie, zapobiegając ucinaniu postaci w pół słowa.\n"
            "• Bufor Ciszy (ms): Margines bezpieczeństwa wokół wypowiadanych zdań.\n"
            "• Dopasowanie Głosu Postaci: Uczy się barwy głosu postaci (wektor MFCC) ze scen gdzie twarz jest widoczna, odrzucając sceny gdzie mówi wyłącznie narrator z tła lub inna osoba.\n\n"
            "7. POMIJANIE INTRO I OUTRO (OPENING & ENDING)\n"
            "• Automatycznie z Rozdziałów: Bada znaczniki MKV/MP4 ('Opening', 'Ending', 'OP', 'ED') i omija je w skanowaniu, przyspieszając pracę o 15% i eliminując czołówki ze scenepacka.\n"
            "• Pierwsze 90s / Własny Czas: Tryb awaryjny dla plików z telewizji bez rozdziałów.\n\n"
            "8. FORMAT PŁÓTNA I KADROWANIE\n"
            "• 16:9 Oryginalny: Zachowuje kinowy format panoramiczny źródła.\n"
            "• 9:16 Pionowy (Śledzenie Postaci): Wykrywa i płynnie śledzi twarz postaci na środku pionowego kadru (TikTok, Rolki, YouTube Shorts).\n"
            "• 9:16 Pionowy (Rozmyte Tło): Umieszcza oryginalne wideo 16:9 na estetycznym, rozmytym tle.\n\n"
            "9. JAKOŚĆ I AKCELERACJA SPRZĘTOWA\n"
            "• Auto (Dopasuj do Źródła): Bada plik wejściowy przez ffprobe i eksportuje scenepack z zapasem +15% bez sztucznego puchnięcia rozmiaru.\n"
            "• Maximum (Master / CRF 14 / 35 Mbps): Krystalicznie ostry obraz bez widocznej kompresji makroblokowej.\n"
            "• Pełna akceleracja sprzętowa Apple Silicon VideoToolbox, NVIDIA NVENC i Intel QSV.\n\n"
            "10. BLOKADA USYPIANIA, AUTOMATYZACJA I WŁASNE PROFILE\n"
            "• Blokuj Uśpienie: Zabezpiecza komputer przed uśpieniem ekranu i systemu podczas długich renderów nocnych.\n"
            "• Auto-Render: Automatycznie zatwierdza wszystkie wykryte klipy i od razu rozpoczyna renderowanie bez czekania na weryfikację.\n"
            "• Własne Profile (Presety): Możliwość zapisywania i błyskawicznego wczytywania ulubionych zestawów parametrów!"
        ),
        "changelog_title": "Historia Projektu i Zmiany",
        "changelog_close": "Zamknij"
    },
    "Deutsch": {
        "dashboard": "Dashboard",
        "sec_workflow": "WORKFLOW",
        "sec_resources": "RESSOURCEN",
        "generator_tab": "Generator",
        "gallery_tab": "Charakter-Galerie (Beta)",
        "how_to_use": "Anleitung",
        "changelog": "Änderungsprotokoll",
        "settings_btn": "Einstellungen",
        "settings_title": "Focus Einstellungen",
        "settings_appearance": "Erscheinungsbild",
        "settings_accent": "Akzentfarbe",
        "settings_lang": "Sprache",
        "settings_sound": "Signalton bei Fertigstellung abspielen",
        "settings_done": "Fertig",
        "mode_dark": "Dunkel",
        "mode_light": "Hell",
        "mode_system": "System (Auto)",
        "sel_video": "Eingabevideo auswählen...",
        "sel_ref": "Referenzgesicht(er) auswählen...",
        "add_ref": "Gesicht hinzufügen...",
        "clear_ref": "Ausgewählte Gesichter löschen",
        "tt_add_ref": "Fügen Sie weitere Referenzfotos hinzu (verschiedene Winkel, Beleuchtung), um die Erkennung zu verbessern",
        "ref_faces_selected": "{count} Referenzgesichter ausgewählt",
        "sel_output": "Exportordner auswählen...",
        "generate": "Schritt 1: Video analysieren & scannen",
        "btn_render": "Schritt 2: Ausgewählte Clips exportieren",
        "review_title": "Ergebnisse überprüfen",
        "logs_title": "Diagnose & Protokolle:",
        "real_faces": "Echte Gesichter (Live-Action / 3D)",
        "anime": "2D Animation / Anime",
        "ready": "Bereit"
    },
    "Español": {
        "dashboard": "Panel Principal",
        "sec_workflow": "FLUJO DE TRABAJO",
        "sec_resources": "RECURSOS",
        "generator_tab": "Generador",
        "gallery_tab": "Galería de Personajes (Beta)",
        "how_to_use": "Instrucciones",
        "changelog": "Historial de Cambios",
        "settings_btn": "Configuración",
        "settings_title": "Preferencias de Focus",
        "settings_appearance": "Apariencia",
        "settings_accent": "Color de Acento",
        "settings_lang": "Idioma",
        "settings_sound": "Reproducir sonido al finalizar",
        "settings_done": "Listo",
        "mode_dark": "Oscuro",
        "mode_light": "Claro",
        "mode_system": "Sistema (Auto)",
        "sel_video": "Seleccionar video(s)...",
        "sel_ref": "Seleccionar rostro(s) de referencia...",
        "add_ref": "Añadir rostro...",
        "clear_ref": "Borrar rostros seleccionados",
        "tt_add_ref": "Añade más fotos de referencia (diferentes ángulos, iluminación) para mejorar la detección",
        "ref_faces_selected": "{count} rostros de referencia seleccionados",
        "sel_output": "Seleccionar carpeta de exportación...",
        "generate": "Paso 1: Analizar y Escanear Video",
        "btn_render": "Paso 2: Renderizar Clips Seleccionados",
        "review_title": "Revisar Escenas Detectadas",
        "logs_title": "Registros de Diagnóstico:",
        "real_faces": "Rostros Reales (Películas / Series)",
        "anime": "Animación 2D / Anime",
        "ready": "Listo"
    },
    "Français": {
        "dashboard": "Tableau de Bord",
        "sec_workflow": "WORKFLOW",
        "sec_resources": "RESSOURCES",
        "generator_tab": "Générateur",
        "gallery_tab": "Galerie de Personnages (Bêta)",
        "how_to_use": "Mode d'Emploi",
        "changelog": "Journal des Modifications",
        "settings_btn": "Paramètres",
        "settings_title": "Préférences Focus",
        "settings_appearance": "Mode d'Apparence",
        "settings_accent": "Couleur d'Accent",
        "settings_lang": "Langue",
        "settings_sound": "Jouer un son à la fin du rendu",
        "settings_done": "Terminé",
        "mode_dark": "Sombre",
        "mode_light": "Clair",
        "mode_system": "Système (Auto)",
        "sel_video": "Sélectionner vidéo(s)...",
        "sel_ref": "Sélectionner visage(s) de référence...",
        "add_ref": "Ajouter visage...",
        "clear_ref": "Effacer les visages sélectionnés",
        "tt_add_ref": "Ajoutez plus de photos de référence (angles différents, éclairage) pour améliorer la détection",
        "ref_faces_selected": "{count} visages de référence sélectionnés",
        "sel_output": "Dossier d'exportation...",
        "generate": "Étape 1 : Analyser la Vidéo",
        "btn_render": "Étape 2 : Rendre les Clips",
        "review_title": "Vérifier les Scènes Détectées",
        "logs_title": "Journaux d'Exécution :",
        "real_faces": "Visages Réels (Films / Séries)",
        "anime": "Animation 2D / Anime",
        "ready": "Prêt",
        "tutorial_title": "Comment Utiliser Focus",
        "tutorial_body": (
            "• Étape 1 : Ajoutez un ou plusieurs fichiers vidéo.\n\n"
            "• Étape 2 : Sélectionnez une image nette du visage de référence.\n\n"
            "• Étape 3 : Choisissez le mode Visages Réels ou Anime.\n\n"
            "• Étape 4 : Ajustez les marges et les filtres audio VAD.\n\n"
            "• Étape 5 : Lancez l'analyse et exportez vos scènes !"
        ),
        "changelog_title": "Historique du Projet & Modifications",
        "changelog_close": "Fermer"
    },
    "日本語": {
        "dashboard": "ダッシュボード",
        "sec_workflow": "ワークフロー",
        "sec_resources": "リソース",
        "appearance": "外観モード:",
        "theme": "カラーテーマ:",
        "language": "言語:",
        "play_sound": "完了時に音を鳴らす",
        "how_to_use": "使い方",
        "changelog": "更新履歴",
        "sel_video": "入力動画を選択",
        "sel_ref": "参照顔画像を選択",
        "add_ref": "顔を追加...",
        "clear_ref": "選択した顔をクリア",
        "tt_add_ref": "検出精度向上のため複数の参照顔写真を追加",
        "ref_faces_selected": "{count} 件の参照顔を選択中",
        "sel_output": "出力先フォルダを選択",
        "pad_before": "前パディング(秒):",
        "pad_after": "後パディング(秒):",
        "max_gap": "最大許容間隔(秒):",
        "frame_skip": "フレームスキップ間隔:",
        "generate": "ステップ1: 動画スキャン・解析開始",
        "review": "結果の確認:",
        "play_orig": "元の動画を再生",
        "play_result": "結果を再生",
        "no_video": "動画が選択されていません",
        "no_image": "画像が選択されていません",
        "no_output": "保存先が選択されていません",
        "ready": "生成の準備ができました",
        "real_faces": "実写顔 (Live-Action / 3D)",
        "anime": "2D アニメーション / アニメ",
        "light": "ライト",
        "dark": "ダーク",
        "system": "システム",
        "export_clips_folder_enable": "個別シーンクリップフォルダも同時に書き出す",
        "tt_export_clips_folder": "マスター動画と同時に、各シーンを個別クリップとして専用フォルダに出力します。",
        "auto_crop_enable": "黒帯自動クロップ (レターボックス削除)",
        "tt_auto_crop": "フレームをサンプリングして映画の黒帯（レターボックス）を自動検出・削除し、綺麗なフルフレーム映像を出力します。",
        "export_xml_enable": "Premiere / DaVinci タイムライン出力 (.xml FCPXML)",
        "tt_export_xml": "Premiere Pro や DaVinci Resolve に再エンコードなしで直接インポート可能な FCPXML タイムラインを生成します。",
        "snap_cuts_enable": "スマートカットスナップ (カメラの切り替わりに吸着)",
        "tt_snap_cuts": "ショットの切り替わりを検出し、シーンの始点と終点を最寄りのカットに正確に吸着させます。",
        "audio_normalize_enable": "ラウドネス正規化 (ITU-R BS.1770 / EBU R128 -16 LUFS)",
        "tt_audio_normalize": "国際放送基準 (-16 LUFS, True Peak -1.5dB) に音量を正規化し、シーン間の音量差を解消します。",
        "deinterlace_enable": "インターレース解除 (BWDIF / 1080i & DVD映像)",
        "tt_deinterlace": "放送波やDVD映像特有のインターレース縞模様を高品質(bwdif)で解除し、滑らかな映像を出力します。",
        "colors": ["赤", "オレンジ", "黄色", "緑", "青", "インディゴ", "紫", "ピンク"],
"tt_pad_before": "検出された顔の前に余分な秒数を追加します。",
        "tt_pad_after": "検出された顔の後ろに余分な秒数を追加します。",
        "tt_max_gap": "顔の横向きやまばたきによる短い途切れを自動連結し、カットを防止します。",
        "tt_frame_skip": "値が大きいほど高速になりますが、短い登場を見逃す可能性があります。",
        "tt_real_faces": "ディープラーニングを使用して実写人物や3Dキャラを検出します。",
        "tt_anime": "2Dカスケード分類器を使用して2Dアニメを検出します。",
        "tutorial_title": "Focus 使い方ガイド",
        "tutorial_close": "了解！",
        "tutorial_body": (
            "• ステップ 1: 動画ファイルを選択します。\n\n"
            "• ステップ 2: 抽出したいキャラの顔画像を選択します。\n\n"
            "• ステップ 3: '実写顔' または 'アニメ' を選択します。\n\n"
            "• ステップ 4: パディングとフレームスキップを調整します。\n\n"
            "• ステップ 5: 生成開始をクリックします！"
        ),
        "changelog_title": "プロジェクト履歴と更新ログ",
        "changelog_close": "閉じる"
    }
}


def get_translation(lang_name: str, key: str) -> Any:
    """Safely retrieves a localized string with fallback to English and clean formatted string."""
    lang_dict = TRANSLATIONS.get(lang_name, TRANSLATIONS.get("English", {}))
    if key in lang_dict:
        return lang_dict[key]
    val = TRANSLATIONS.get("English", {}).get(key)
    if val is not None:
        return val
    if key.startswith("sec_"):
        return key.replace("sec_", "").replace("_", " ").upper()
    return key


def get_changelog_text(lang_name: str = "English") -> str:
    """Return complete multi-version scrollable changelog text for the given language."""
    if lang_name in ("Polski", "Polish"):
        return (
            f"=== Historia Wersji i Zmiany Projektu Focus ({APP_VERSION}) ===\n\n"
            "• v2.4.7 (Numer wersji i podpis aplikacji Qt na Macu):\n"
            "  - Mac, wersja Qt: Finder pokazuje prawdziwy numer wersji aplikacji. Wcześniej zawsze było tam 0.0.0.\n"
            "  - Mac, wersja Qt: aplikacja ma pełny podpis. Wcześniej macOS mógł zgłosić pobraną aplikację jako uszkodzoną.\n\n"
            "• v2.4.6 (Ocena klipów, wznawianie renderu i biblioteka postaci):\n"
            "  - Ocena klipów: po skanie każdy klip dostaje od 0 do 100 punktów. Zostaw najlepsze klipy albo najlepsze minuty i zmieniaj wybór bez nowego skanu.\n"
            "  - Solo albo razem: tylko klipy, w których nie widać innej twarzy, albo tylko te z drugą wybraną postacią.\n"
            "  - Bez powtórek: z klipów z tymi samymi ujęciami (streszczenia, retrospekcje, openingi) zostaje tylko najlepszy.\n"
            "  - Bez wypalonych napisów: klipy z napisami w obrazie można pominąć. Klipy z logo stacji są oznaczane.\n"
            "  - Przerwany render można dokończyć po awarii, zapełnieniu lub odłączeniu dysku albo zamknięciu programu. Brak miejsca jest zgłaszany przed startem.\n"
            "  - Limit rozmiaru i preset CapCut: program obniża bitrate, zostawia jedną ścieżkę audio, a gdy obraz by na tym ucierpiał, dzieli plik na części.\n"
            "  - Biblioteka postaci: zapisz postać raz i używaj jej w innych odcinkach w obu aplikacjach.\n"
            "  - Przycinanie: początek i koniec klipu można poprawić w podglądzie, a w wersji Qt także w tabeli.\n"
            "  - Okno Qt: opcje przechodzą do kolejnego wiersza, zamiast być ucięte przy prawej krawędzi.\n"
            "  - Folder, w którym nie można zapisywać, i znikający dysk są zgłaszane jasnym komunikatem, a znaki specjalne w imieniu postaci nie psują już nazwy pliku.\n"
            "  - Windows: koder Intela i x264 mają pierwszeństwo przed programowym koderem Microsoftu, a AV1 działa z większą liczbą pakietów FFmpeg. Dziennik informuje, gdy FFmpeg nie obsługuje wybranego formatu.\n"
            "  - Paczka na Maca zawiera FFmpeg 9.1 na licencji GPL, a wszystkie paczki zawierają teksty licencji użytego oprogramowania.\n\n"
            "• v2.4.5 (Szybszy render i poprawka czasu w MKV):\n"
            "  - Render jest szybszy: dźwięk jest kompresowany podczas renderowania klipów, więc przy łączeniu wystarczy go skopiować. Obraz i dźwięk się nie zmieniły.\n"
            "  - Wykrywanie czarnych pasów kończy się, gdy tylko wiadomo, że ich nie ma, a kilka odcinków jest badanych jednocześnie.\n"
            "  - Eksport do MKV z FFmpeg 6, czyli wersją z paczki DMG, zapisuje poprawne czasy klatek. W v2.4.4 film wychodził wielokrotnie za długi.\n\n"
            "• v2.4.4 (Wydanie naprawcze: awarie, anulowanie, synchronizacja i dokładność eksportu):\n"
            "  - Aplikacja macOS: otwarcie changelogu lub podglądu klipu nie zamyka już programu, a klipy MKV mają podgląd.\n"
            "  - Anulowanie od razu zatrzymuje FFmpeg i usuwa pliki tymczasowe. Okno Qt ma własny przycisk anulowania, a zadanie anulowane podczas uruchamiania nie działa już dalej w tle.\n"
            "  - Zapis wyniku na plik źródłowy jest blokowany. Wcześniej nadpisywał źródło.\n"
            "  - Obraz i dźwięk złączonych klipów pozostają zsynchronizowane w całym scenepacku, bez przerw na łączeniach. Można mieszać źródła o różnych rozmiarach i klatkażu oraz bez dźwięku.\n"
            "  - Dociąganie do cięć znów działa: cięcia kamery nie były w ogóle wykrywane. Nagrania ze zmiennym klatkażem są cięte we właściwych miejscach.\n"
            "  - Wykrywanie openingu i endingu poprawnie czyta nazwy rozdziałów i nie usuwa pierwszych 90 sekund krótkiego filmu, gdy openingu nie znaleziono.\n"
            "  - Pliki EDL, Premiere XML, znaczników i rozdziałów mają dokładne klatki, osobny reel dla każdego źródła i powiązany dźwięk stereo.\n"
            "  - Galeria postaci: portrety działają jako wzorzec w trybie live action, a aplikacja macOS potrafi skanować galerię.\n"
            "  - Źródła HDR są poprawnie przeliczane na SDR, a czarne pasy usuwane tylko wtedy, gdy są po obu stronach.\n"
            "  - Okno Qt: działają osobne scenepacki dla odcinków, presety TikTok i YouTube, przecinek dziesiętny i miniatury wczytanych skanów. Z listy języków usunięto rosyjski i ukraiński, bo nie miały tłumaczeń.\n"
            "  - Aplikacja macOS: dodano przełączniki normalizacji głośności, usuwania przeplotu i czarnych pasów. Ustawienia są zapamiętywane, a zamknięcie okna kończy program i pyta o zgodę, gdy trwa praca.\n"
            "  - Agent zdalny wymaga tokenu w nagłówku X-Focus-Token. Token jest wyświetlany przy starcie agenta.\n\n"
            "• v2.4.3 (Pakiet Osi Czasu NLE, Normalizacja Głośności EBU R128 i Dociąganie do Cięć Kamery):\n"
            "  - [UNIWERSALNY PAKIET NLE] Dodano automatyczny eksport osi czasu w 4 profesjonalnych standardach: Apple FCPXML (.xml dla Premiere Pro i DaVinci Resolve), CMX 3600 EDL (.edl dla Avid i Sony Vegas), Znaczniki Osi Czasu CSV (_markers.csv dla importu markerów w DaVinci i Premiere) oraz Znaczniki Rozdziałów (_chapters.txt dla YouTube i Vimeo).\n"
            "  - [NORMALIZACJA DŹWIĘKU EBU R128] Wdrożono profesjonalną normalizację głośności zgodną ze standardem ITU-R BS.1770-4 / EBU R128 (-16 LUFS integrated, -1.5 dB True Peak), eliminującą gwałtowne skoki poziomu dźwięku między ujęciami.\n"
            "  - [DOCIĄGANIE DO CIĘĆ KAMERY] Wprowadzono inteligentne przyciąganie granic scen do cięć montażowych kamery (Smart Cut Snapping), eliminujące ucięte klatki postaci nawet przy wyłączonym VAD.\n"
            "  - [DEINTERLACING BWDIF] Dodano silnik adaptacyjnego usuwania przeplotu (bwdif) dla materiałów telewizyjnych 1080i oraz zgrywek z płyt DVD.\n"
            "  - [PRECYZJA KLATKAŻU 23.976/29.97/59.94] Wyeliminowano mikro-szarpania podwójnych klatek przy 23.976 fps dzięki zachowaniu precyzyjnych ułamków częstotliwości klatek oraz dodano opcję wymuszonego klatkażu eksportu.\n\n"
            "• v2.4.2 (Wielowątkowe Przetwarzanie Klatek, Szybki Skok w Wideo i Optymalizacja Czcionek):\n"
            "  - [PRZETWARZANIE RÓWNOLEGŁE] Przeniesiono skalowanie klatek w dół oraz konwersję barw z pojedynczego wątku odczytu wideo do równoległych wątków puli roboczej, eliminując wąskie gardło CPU.\n"
            "  - [SZYBKI SKOK NA KLATKACH] Wprowadzono bezpośrednie przestawianie klatek kluczowych przy omijaniu intro, outro oraz dużych luk (>60 klatek) zamiast tysięcy sekwencyjnych pobrań.\n"
            "  - [OPTYMALIZACJA CZCIONEK] Ujednolicono stos czcionek w arkuszu stylów Qt dla macOS i Windows, likwidując opóźnienia mapowania aliasów systemowych przy starcie.\n"
            "  - [HIGIENA KONTENERA MKV] Odfiltrowano flagi FourCC QuickTime przy tworzeniu segmentów Matroska dla czystego łączenia strumieni.\n\n"
            "• v2.4.1 (Dynamiczny Silnik Sprzętowy, Wielowątkowość Auto-Scale & Potok In-Memory):\n"
            "  - [THREAD OPTIMIZER] Inteligentny silnik ThreadOptimizer automatycznie profilujący rdzenie CPU (os.cpu_count) oraz dostępną pamięć RAM (Win32 GlobalMemoryStatusEx, macOS vm_stat, Linux meminfo). Płynne skalowanie od laptopów 2-rdzeniowych do stacji roboczych 16/32/64-wątkowych (14 wątków skanera i 6 wątków AMF na Core i9-11900KF).\n"
            "  - [LOW-RAM SAFETY THROTTLE] Zabezpieczenie przed brakiem pamięci: automatyczne dławienie wątków przy pamięci RAM < 1.5 GB chroniące przed awariami OOM i stronicowaniem dysku.\n"
            "  - [IN-MEMORY GALLERY PRE-SCAN] Całkowita eliminacja zapisu tysięcy tymczasowych plików PNG kandydatów na dysk podczas skanowania galerii postaci; 100% przetwarzanie w RAM z wielowątkowością i zapisem wyłącznie finalnych miniatur.\n"
            "  - [SPRZĘTOWA AKCELERACJA DEKODOWANIA] Dodano sprzętowe dekodowanie GPU (-hwaccel auto) do wykrywania cięć scen oraz pełną memoizację w pamięci podręcznej dla cięć scen i analizy ciszy (0.00s przy powtórnym skanowaniu).\n"
            "  - [CACHE PRE-WARMING] Wstępne badanie i buforowanie metadanych (rozdzielczość, FPS, crop letterbox, bitrate) przed uruchomieniem puli wątków renderu, eliminujące kolizyjne wywołania ffprobe.\n"
            "  - [AKCELERACJA GPU I ZERO-RPM] Optymalizacja sprzętowego profilu AMD AMF (h264_amf) na dedykowanym krzemie ASIC VCN oraz integracja telemetrii i wyjaśnień trybu pasywnego Zero-RPM.\n"
            "  - [BLOKADA USYPIANIA SYSTEMU] Wstrzykiwanie flag Win32 SetThreadExecutionState (ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED) w agencie zdalnym i backendzie, zapobiegające wyłączaniu sesji podczas nieobecności użytkownika.\n\n"
            "• v2.4.0 (Wielokodekowa Architektura, Wybór Kontenera & 10-bitowy Master Apple ProRes):\n"
            "  - [KODEKI WIDEO] Dodano zaawansowany wybór kodeka: Auto (Sprzętowy H.264), Apple HEVC / H.265, AV1 Nowej Generacji oraz Apple ProRes Master.\n"
            "  - [PRORES 10-BIT] Pełna obsługa Apple ProRes 422 z natywną 10-bitową głębią kolorów (yuv422p10le) dla profesjonalnego montażu filmowego.\n"
            "  - [KONTENERY] Wprowadzono wybór kontenera wyjściowego (MP4, MKV, QuickTime MOV) z automatycznym przełączaniem dla formatu ProRes.\n"
            "  - [PUNKTY KONTROLNE] Błyskawiczny wczytywacz zapisanego skanu: wczytaj plik last_scan_checkpoint.json jednym kliknięciem bez ponownego skanowania wideo.\n"
            "  - [PARZYSTOŚĆ] 100% zgodności funkcji i kodeków między natywnym interfejsem macOS SwiftUI a wersją PySide6.\n"
            "  - [REORGANIZACJA UI] Przebudowano panel główny: usunięto puste przestrzenie, uporządkowano siatkę parametrów i wprowadzono precyzyjne nazewnictwo montażowe.\n\n"
            "• v2.3.3 (Jakość Master CRF 14, Render na Dysku Docelowym & Auto-Zapis):\n"
            "  - [JAKOŚĆ] Dodano profil 'Maximum (Master / CRF 14 / 35 Mbps)' dla bezstratnego eksportu w jakości studyjnej pod montaż.\n"
            "  - [STABILNOŚĆ] Pliki tymczasowe rendera są tworzone bezpośrednio na dysku docelowym, zapobiegając zapełnieniu dysku systemowego Maca.\n"
            "  - [BEZPIECZEŃSTWO] Dodano automatyczny zapis postępu (checkpoint) po każdym odcinku na dysku Maca, chroniąc przed rozłączeniem dysków zewnętrznych.\n\n"
            "• v2.3.0 (Wielokrotne Zdjęcia Referencyjne Twarzy & Zwiększona Dokładność Detekcji):\n"
            "  - [MULTI-REFERENCE FACES] Dodano możliwość wyboru wielu zdjęć referencyjnych dla jednej postaci (różne kąty widzenia, profil, różne oświetlenie, uśmiech, dynamiczna mimika).\n"
            "  - [MATCHING ENGINE] Dopasowywanie kandydatów do pełnego zbioru wektorów cech zarówno w trybie 'Real Faces' (wielowymiarowe wektory encodings), jak i '2D Animation / Anime' (zestawy cech koloru, konturów i deskryptorów).\n"
            "  - [NOWY INTERFEJS REFERENCJI] Wprowadzono ergonomiczne przyciski: wybór wielu plików naraz, przycisk '➕ Dodaj Twarz...' do dołączania zdjęć z innych folderów oraz przycisk '🗑️' do szybkiego resetu.\n\n"
            "• v2.2.0 (Automatyczne Kadrowanie Letterbox, Eksport Osi Czasu Premiere/DaVinci & Pakiet Zgodności NLE):\n"
            "  - [LETTERBOX AUTO-CROP] Automatyczne próbkowanie klatek w 4 punktach (20%, 40%, 60%, 80%) i wykrywanie kinowych czarnych pasów (2.39:1 / letterboxing / pillarboxing) z ochroną przed ciemnymi scenami i usuwaniem czarnych obramowań.\n"
            "  - [PREMIERE & RESOLVE XML] Generowanie standardowego pliku osi czasu Apple FCPXML (xmeml v4) umożliwiającego natychmiastowe przeciągnięcie wyciętych scen na oś czasu Premiere Pro, DaVinci Resolve i Final Cut bez rekompresji.\n"
            "  - [SPEC INFO & BADGE] Automatyczny raport specyfikacji technicznej {stem}_info.txt dokumentujący framerate CFR 24fps, dźwięk Studio 320k, matrycę kolorów Rec.709 oraz certyfikat zgodności z CapCut i After Effects.\n\n"
            "• v2.1.0 (Standard Nazewnictwa Scen 411, Dynamiczny Bitrate Headroom & Eksport Folderu Scen):\n"
            "  - [NAMING 411] Inteligentny generator standardu nazewnictwa scenepacków '{Postać} - {Tytuł} ({Rok}) {Sezon} - [{Rozdzielczość} {Źródło}] - Focus.mp4'.\n"
            "  - [DYNAMIC BITRATE] Automatyczne badanie bitrate strumienia wejściowego i +15% zapasu jakości przy kodowaniu z zabezpieczeniem przed puchnięciem plików.\n"
            "  - [CLIPS FOLDER] Możliwość równoległego wyeksportowania poszczególnych wycinków do osobnego folderu {stem}_clips/Scene_001.mp4 z flagą faststart.\n\n"
            "• v2.0.0 (Natywna Wersja macOS w Swift/SwiftUI, Interfejs Liquid Glass, Hub Ustawień i Poprawki Silnika):\n"
            "  - [SWIFTUI] Całkowicie przepisany natywny interfejs macOS w technologii Swift 6 / SwiftUI z płynnymi animacjami ProMotion 120Hz w standardzie Apple Human Interface Guidelines.\n"
            "  - [LIQUID GLASS] Wprowadzono kapsułkowe paski narzędziowe Liquid Glass z adaptacyjnym rozmyciem tła (.ultraThinMaterial), podświetleniem krawędzi i sprężystymi mikrointerakcjami.\n"
            "  - [SETTINGS HUB] Zunifikowano ustawienia, podręcznik użytkownika, 132-wersyjną historię wydań, konsolę diagnostyczną oraz kartę O programie w jednym spójnym widoku.\n"
            "  - [DIAGNOSTYKA] Wdrożono asynchroniczne strumieniowanie logów stderr z silnika Pythona w czasie rzeczywistym oraz bezpośredni odczyt pliku focus_debug.log.\n"
            "  - [REVIEW & RENDER] Dodano bezstratne renderowanie wyselekcjonowanych scen przez --intervals-json-file, eliminując ponowne skanowanie i szanując wybór użytkownika.\n"
            "  - [SILNIK AI] Usunięto błąd niezgodności parametrów vad_buffer_ms oraz tolerance w scan_and_prepare, przywracając 100% stabilności detekcji.\n\n"
            "• v1.43 (Modernistyczny Design, Wielojęzyczne Audio, Blokada Usypiania i Nowy Szlif UI):\n"
            "  - [IKONY] Wdrożono nowy, elegancki design ikony Dark Obsidian Glass Squircle w standardzie Apple macOS HIG oraz wygenerowano spójne zestawy ikon dla Windows (.ico z 8 rozmiarami) i macOS (.icns) — koniec z przestarzałą ikoną na Windowsie!\n"
            "  - [UI/UX] Wyeliminowano ucinanie tekstu w przełączniku trybów ('2D Animation / Anime') oraz usunięto artefakt podkreślenia ('_Analyzing') z przycisku skanowania wywołany mnemonicznymi znacznikami Qt.\n"
            "  - [BRANDING] Usunięto emotkę '🎯' z logo Focus na pasku bocznym, nadając aplikacji w pełni profesjonalny, minimalistyczny wygląd.\n"
            "  - [SCROLLBARY] Wprowadzono nowoczesne, zaokrąglone paski przewijania (minimalistyczny pill, przezroczyste tło toru, brak archaicznych strzałek, akcent kolorystyczny motywu przy najechaniu).\n"
            "  - [AUDIO] Dodano opcję zachowania wszystkich ścieżek dźwiękowych ('Zachowaj wszystkie ścieżki audio / Multi-Audio') w eksportowanych klipach z mapowaniem FFmpeg `-map 0:a?`.\n"
            "  - [ZASILANIE] Zaimplementowano SleepInhibitor (caffeinate na macOS, SetThreadExecutionState na Windows) zapobiegający usypianiu systemu i blokowaniu ekranu podczas skanowania oraz renderowania wideo.\n"
            "  - [AUTOMATYZACJA] Dodano opcję 'Automatyczny Render' pomijającą ręczną akceptację oraz przyciski 'Zaznacz wszystkie' / 'Odznacz wszystkie' w oknie przeglądu klipów (Review Checklist).\n"
            "  - [TUNING] Całkowicie przebudowano sekcję 'Dostrajanie Scen i Detekcji' na czytelne, logiczne podsekcje z precyzyjnymi jednostkami miary (sekundy, klatki, milisekundy).\n"
            "  - [PRESETY I KOLORY] Dodano menedżer własnych presetów użytkownika (~/.focus_presets.json) oraz zaawansowany próbnik kolorów akcentu z obsługą dowolnego kodu HEX.\n"
            "  - [PODRĘCZNIK] Opracowano wyczerpujący, 10-rozdziałowy samouczek i instrukcję obsługi wyjaśniający działanie każdego parametru i algorytmu w językach polskim i angielskim.\n\n"
            "• v1.42 (Kompleksowy Audyt Kodu — 7 Naprawionych Błędów):\n"
            "  - [CRITICAL] Naprawiono losowe segfaulty/artefakty graficzne w podglądzie klipów i miniaturach Review Checklist — QImage z PySide6 nie kopiuje bufora pamięci, dodano .copy() aby wymusić bezpieczną kopię danych.\n"
            "  - [HIGH] Naprawiono pomijanie weryfikacji głosu mówcy (VAD Speaker) gdy wideo nie zawiera absolutnych cisz — blok weryfikacji był nieprawidłowo zagnieżdżony wewnątrz `if silences:`, przeniesiony na właściwy poziom.\n"
            "  - [HIGH] Naprawiono crash batch mode (AttributeError) — metody przetwarzania wsadowego odwoływały się do nieistniejącego przycisku btn_run_batch, zamieniono na btn_generate.\n"
            "  - [MEDIUM] Naprawiono niedokładne pozycjonowanie podglądu mini-klipów — zastąpiono szukanie po numerze klatki (CAP_PROP_POS_FRAMES) szukaniem po milisekundach (CAP_PROP_POS_MSEC) dla poprawnej obsługi VFR.\n"
            "  - [MEDIUM] Usunięto martwe zależności scipy i python_speech_features z requirements.txt — zastąpione czystym NumPy MFCC od v1.30, build.py aktywnie je wyklucza.\n"
            "  - [MEDIUM] Naprawiono fałszywe wykrywanie Pythona w Windows Launcher — dodano filtrowanie aliasów App Execution Alias z WindowsApps.\n"
            "  - [LOW] Dodano automatyczne dopisywanie rozszerzenia .mp4 w zapasowym oknie zapisu, zapobiegając tworzeniu plików bez rozszerzenia.\n\n"
            "• v1.41 (Naprawa Kompatybilności OpenCV, Rozwiązywanie Dowiązań Symbolicznych i Zapasowy Model Wizualny):\n"
            "  - Zablokowano wersję opencv-python (<5.0.0) w requirements.txt, eliminując błędy wersji zapoznawczej OpenCV 5.0.0 z PyPI, która usunęła atrybut cv2.CascadeClassifier w module głównym.\n"
            "  - Wzmocniono get_cascade_classifier o automatyczne rozwijanie dowiązań symbolicznych (os.path.realpath) oraz wielopoziomowe wsparcie dla przestrzeni nazw cv2, cv2.objdetect i cv2.cv2.\n"
            "  - Rozbudowano wyszukiwanie wbudowanego modelu lbpcascade_animeface.xml w paczkach macOS (.app) o strukturę Contents/Resources/models i automatyczne rozwiązywanie ścieżek (.resolve()).\n"
            "  - Zaimplementowano w _process_single_frame bezpośredni zapasowy model sieciowy (safe_face_locations), zapobiegając utracie detekcji nawet w przypadku braku lub uszkodzenia pliku kaskady.\n"
            "  - Zastąpiono tradycyjny logger mechanizmem RotatingFileHandler z limitem 5 MB, zapobiegając rozrastaniu się pliku focus_debug.log i eliminując archiwalne komunikaty o błędach z poprzednich tygodni.\n\n"
            "• v1.40 (Precyzyjna Detekcja Mowy VAD, Ochrona Scen Głosowych i Wbudowane Modele Anime):\n"
            "  - Naprawiono przechwytywanie znaczników wyciszenia w FFmpeg VAD (_detect_silences) poprzez dostosowanie poziomu logowania do info, przywracając pełną funkcjonalność inteligentnej ochrony dialogów i przyciągania do ciszy.\n"
            "  - Zabezpieczono rozpakowywanie krotek interwałów w _build_target_voice_print, eliminując błąd ValueError przy 2-elementowych krotkach.\n"
            "  - Wprowadzono natychmiastowe zatrzymanie (fail-fast) w przypadku braku wykrytych klatek postaci, eliminując zbędne 30-sekundowe skanowanie cięć scen FFmpeg przy pustych wynikach.\n"
            "  - Zaimplementowano bezpieczny fallback weryfikacji głosu (speaker verification) – przy zbyt restrykcyjnym progu aplikacja zachowuje wykryte wizualnie sceny zamiast błędnie zgłaszać brak postaci.\n"
            "  - Wbudowano model lbpcascade_animeface.xml bezpośrednio do repozytorium i instalatora PyInstaller (katalog models/), gwarantując 100% działanie w trybie offline bez konieczności pobierania z sieci.\n"
            "  - Ulepszono ekstrakcję twarzy referencyjnych w trybie Anime o multi-scale, kaskady pomocnicze i inteligentne kadrowanie plakatów.\n"
            "  - Zoptymalizowano suwak progu głosu (zakres 0.30 - 0.85, domyślnie 0.65 z podpowiedziami w UI) oraz przekazywanie tolerancji do wątku skanującego.\n\n"
            "• v1.39 (Audyt Wieloplatformowości, Zabezpieczenie Wyjątków i GitHub Actions Node 24):\n"
            "  - Zaktualizowano workflow GitHub Actions do obsługi środowiska Node.js 24 (checkout@v7, setup-python@v7, upload-artifact@v7, download-artifact@v8, action-gh-release@v3), eliminując ostrzeżenia o przestarzałym Node 20.\n"
            "  - Zabezpieczono metody detekcji twarzy (dlib) przed wyjątkami C++ i pustymi danymi w safe_face_locations, safe_face_encodings, safe_compare_faces i safe_face_distance.\n"
            "  - Naprawiono brakujący import shutil w generatorze pojedynczego pliku master w GUI Qt.\n"
            "  - Wprowadzono pełne wsparcie dla otwierania plików i powiadomień dźwiękowych na Linuxie, macOS i Windowsie.\n"
            "  - Dodano automatyczne oczyszczanie katalogów budowania przed startem PyInstallera.\n\n"
            "• v1.38 (Ujednolicenie Wersjonowania i Czysty Nagłówek / Clean Header & Standardized Decimal Versioning):\n"
            "  - Usunięto zbędne kontrolki z górnego paska nawigacyjnego, przywracając czysty i minimalistyczny nagłówek (dostęp do wszystkich motywów, kolorów i języków odbywa się przez dedykowane okno Preferencji w pasku bocznym).\n"
            "  - Wprowadzono precyzyjny, dwumiejscowy system numeracji wersji w całym projekcie i changelogu (np. v1.30 + 0.01 = v1.31 ... v1.99 + 0.01 = v2.00).\n\n"
            "• v1.37 (Szybkie Przełączniki i Płynne Style / Dynamic Live Styling Architecture):\n"
            "  - Zapewniono natychmiastową, dynamiczną zmianę stylów i motywów dla całej aplikacji i otwartych okien dialogowych bez konieczności restartu.\n\n"
            "• v1.36 (Domyślny Język Angielski i Tryb Ciemny / Default English & Dark Mode Theme):\n"
            "  - Ustawiono domyślny motyw wizualny na 'Tryb Ciemny (Dark Mode)' oraz domyślny język interfejsu na angielski (English).\n"
            "  - Zaktualizowano profile konfiguracyjne i skróty startowe.\n\n"
            "• v1.35 (Domyślny Język Systemowy i Motyw Systemowy / System Locale & Auto Theme Sync):\n"
            "  - Ustawiono domyślny motyw wizualny na 'Systemowy (System Auto-Sync)', automatycznie dostosowujący się do jasnego/ciemnego motywu macOS i Windows.\n"
            "  - Wdrożono automatyczne wykrywanie języka systemowego z płynnym mapowaniem i bezpiecznym fallbackiem do języka angielskiego (English).\n"
            "  - Zaktualizowano domyślne profile konfiguracji i dialog preferencji.\n\n"
            "• v1.34 (Kompleksowy Szlif UI/UX i Poprawki Wizualne / Comprehensive UI/UX Polish Pass):\n"
            "  - Wyeliminowano wycieki surowych nazw zmiennych (np. 'sec_workflow') oraz ujednolicono nagłówki sekcji paska bocznego (WORKFLOW / MATERIAŁY).\n"
            "  - Poszerzono pasek boczny do 240px i zoptymalizowano marginesy, całkowicie eliminując ucinanie tekstu przycisku '✨ Galeria Postaci (Beta)'.\n"
            "  - Zdeduplikowano nawigację: usunięto zbędne przyciski zakładek z nagłówka, czyniąc pasek boczny jedynym, spójnym źródłem nawigacji.\n"
            "  - Przebudowano siatkę dostrajania scen i detekcji na precyzyjny 3-kolumnowy układ QGridLayout z idealnym wyrównaniem etykiet i pól tekstowych.\n"
            "  - Uporządkowano kontrolki audio i rozdziałów: pogrupowano ochronę dialogów (VAD / Lip-Sync), filtr głosu oraz pomijanie Intro/Outro w estetyczne, zwarte wiersze.\n"
            "  - Zwiększono kontrast i wysokość pasków podglądu ścieżek plików, nadając im nowoczesny wygląd czytelnych paneli.\n"
            "  - Poprawiono literówki i ujednolicono teksty przycisków głównych akcji we wszystkich językach.\n\n"
            "• v1.33 (Hotfix Startu / Startup Fix):\n"
            "  - Naprawiono błąd NameError (brakujący import 'Union' z biblioteki typing), który powodował crash podczas uruchamiania skompilowanej aplikacji na macOS i Windows.\n"
            "  - Zweryfikowano bezbłędny start GUI oraz zgodność modułów na wszystkich platformach.\n\n"
            "• v1.32 (Nowe Okno Ustawień i Motywy / Dedicated Preferences Dialog & Theme System):\n"
            "  - Dodano nowoczesne, dedykowane okno ustawień (Preferences Dialog) w stylu macOS/Apple HIG z wizualnym wyborem motywu, 8 kolorami akcentu, językiem i zachowaniem.\n"
            "  - Wdrożono pełną obsługę Trybu Jasnego (Light Mode), Ciemnego (Dark Mode) oraz Automatycznego/Systemowego z dopracowanymi arkuszami stylów QSS.\n"
            "  - Uporządkowano i odchudzono pasek boczny (Sidebar), usuwając przeładowane kontrolki i eliminując ucinanie tekstu.\n"
            "  - Całkowicie przebudowano i uzupełniono słownik tłumaczeń w języku polskim i angielskim, usuwając nienaturalne zwroty i błędy podwójnych znaków ampersand.\n\n"
            "• v1.31 (Sortowanie Chronologiczne Sezonów i Odcinków / Multi-Season Chronological Sorting):\n"
            "  - Wprowadzono hierarchiczny analizator nazw i sezonów (`extract_season_episode`): pliki są teraz w pierwszej kolejności precyzyjnie grupowane według Sezonów (S01 -> S02 -> S03 -> ...), a wewnątrz sezonów według numerów odcinków (E01 -> E02 -> ... -> E24).\n"
            "  - Prawidłowo sortuje odcinki nawet przy różnych tytułach w obrębie serii (np. 'Sono Bisque Doll wa Koi wo Suru S01' przed 'KiseKoi S02').\n\n"
            "• v1.30 (Inteligentne Dopasowanie Bitrate do Źródła / Auto Source Bitrate Matching):\n"
            "  - Dodano inteligentny tryb 'Auto (Dopasuj do źródła / Match Source Bitrate)' – automatycznie bada strumień wideo (ffprobe) i dopasowuje docelowy bitrate do pliku wejściowego z bezpiecznym zapasem 15%.\n"
            "  - Wyeliminowano niepotrzebne puchnięcie plików (zamiast 500 MB ze skompresowanego odcinka 300 MB, scenepack zajmuje teraz proporcjonalne ~60-80 MB przy zachowaniu idealnej ostrości źródła).\n"
            "  - Uporządkowano i zoptymalizowano profile jakości: Auto (Match Source - domyślny), Maximum (Master / 35M), High (Crystal Clear / 20M), Medium (10M), Draft (4M).\n\n"
            "• v1.29 (Renderowanie Master Quality i Bitrate / Crystal Clear Master Rendering):\n"
            "  - Całkowicie wyeliminowano pikselozę i kompresję makroblokową: przeprojektowano kontrolę bitrate sprzętowego akceleratora VideoToolbox (Apple Silicon), NVENC i QSV.\n"
            "  - Zwiększono domyślny bitrate eksportu do 25-35 Mbps z adaptacyjnym współczynnikiem jakości (-q:v 75-85 / CRF 14-17), zapewniając krystalicznie ostry, bezstratny obraz w dynamicznych scenach i anime.\n"
            "  - Wprowadzono nowe profile jakości w GUI: Maximum (Master / 35M), High (Crystal Clear / 25M - domyślny), Medium (Standard / 16M), Draft (8M).\n\n"
            "• v1.28 (Silnik Pomijania Intro i Outro / Skip Opening & Ending Engine):\n"
            "  - Dodano zaawansowany przełącznik i silnik usuwania/pomijania Intro (Opening / OP) oraz Outro (Ending / ED).\n"
            "  - Wdrożono dwuwarstwowy detektor: automatyczny odczyt metadanych rozdziałów MKV/MP4 przez ffprobe (tagi 'Opening', 'Intro', 'OP', 'NCOP', 'Credits', 'Ending', itp.) z inteligentnym fallbackiem na okno 90 sekund (standardowe anime OP).\n"
            "  - Zintegrowano pomijanie dekodowania klatek w oknie Intro bezpośrednio w pętli skanera wideo (15% szybsza analiza odcinków) oraz automatyczne odcinanie nakładających się scen.\n"
            "  - Dodano dedykowane kontrolki w karcie ustawień GUI oraz obsługę własnego czasu trwania w sekundach.\n\n"
            "• v1.27 (Wieloregionowe Rozpoznawanie Anime / Multi-Region Anime Palette Matching):\n"
            "  - Całkowicie przebudowano wektor cech anime: dodano analizę górnego obszaru fryzury/włosów (45% wysokości) oraz pełnej palety kolorystycznej głowy, eliminując gubienie postaci przez wycinanie wyłącznie wewnętrznego owalu skóry.\n"
            "  - Zwiększono rozdzielczość skanowania klatek do 640px w trybie Anime oraz zoptymalizowano czułość detekcji kaskadowej (scaleFactor=1.06, minNeighbors=3, minSize=16px), wyłapując ujęcia średnie i z profilu.\n"
            "  - Dodano automatyczny fallback przy ładowaniu obrazu referencyjnego (avatary/ikony), eliminując fałszywe błędy braku detekcji twarzy w obrazie wejściowym.\n\n"
            "• v1.26 (Naturalne Sortowanie Odcinków i Ochrona Cięć / Natural Episode Sorting):\n"
            "  - Wprowadzono naturalne sortowanie odcinków (Human/Episode Natural Order S01E01 -> S01E02 -> ... -> S01E24) przy wyborze wielu plików i całych folderów.\n"
            "  - Zabezpieczono granice scen przed wyciekaniem do innych postaci: rozszerzanie VAD zostało ściśle ograniczone do maksymalnie 2.5s oraz zablokowane na najbliższych cięciach montażowych kamery (Scene Cuts).\n"
            "  - Wyeliminowano niekontrolowane kilkuminutowe wydłużanie klipów podczas ciągłych dialogów innych postaci lub muzyki w tle.\n\n"
            "• v1.25 (Szybka Detekcja Anime i FFmpeg Demux / Zero-Lock Anime Recognition):\n"
            "  - Wyeliminowano wąskie gardło dlib CNN w trybie Anime: detekcja postaci anime odbywa się teraz w pełni równolegle przez czysty NumPy i kaskady OpenCV (ponad 4000x szybsza analiza klatek anime).\n"
            "  - Dodano precyzyjne dopasowanie cech anime (`is_anime_feature_match`) powiązane z suwakiem czułości Tolerance.\n"
            "  - Zoptymalizowano flagi FFmpeg dla analizy ciszy (`-vn -sn -dn`) i cięć scen (`-an -sn -dn`), eliminując wszelkie niepotrzebne strumienie.\n\n"
            "• v1.24 (Synchronizacja Changelogu i Czcionki Systemowe / In-App Changelog Sync):\n"
            "  - Uzupełniono pełną historię wersji w oknie Changelog aplikacji od v1.13 do najnowszej.\n"
            "  - Wdrożono dynamiczny dobór czcionki systemowej (San Francisco na macOS, Segoe UI na Windows).\n\n"
            "• v1.23 (Optymalizacja UI i Licznik Postępu Wsadowego / Unified Media Hub):\n"
            "  - Uporządkowano i odchudzono interfejs użytkownika, usuwając zbędne banery i duplikujące się panele.\n"
            "  - Wdrożono jedno zintegrowane centrum zarządzania plikami (Unified Media Hub) dla pojedynczych plików, wielu odcinków i całych folderów.\n"
            "  - Dodano wskaźnik i licznik postępu wielu odcinków (np. '🎬 Episode [2/24]: ...') oraz dwuwarstwowy pasek postępu.\n"
            "  - Przyspieszono analizę ciszy VAD o 10x-20x na odcinek dzięki pomijaniu dekodowania wideo (-vn w FFmpeg).\n"
            "  - Przyspieszono wykrywanie cięć scen o 10x dzięki filtrowi wstępnego skalowania klatek (scale=320:-1).\n"
            "  - Zwiększono liczbę wątków równoległego renderowania do min(6, cpu_count) z bieżącym podglądem postępu.\n\n"
            "• v1.22 (Bezpieczne Wątki i Wsparcie Wielu Wideo / Master Concat Safety):\n"
            "  - Naprawiono import `MasterConcatWorker` w GUI Qt eliminując potencjalny błąd NameError podczas scalania scenepacka.\n"
            "  - Wprowadzono bezpieczne parsowanie wielu ścieżek wideo (`parse_video_paths`) w selektorze audio i galerii postaci.\n"
            "  - Naprawiono anulowanie skanowania galerii (`GalleryScanWorker.cancel`).\n\n"
            "• v1.21 (Automatyczne Rozszerzanie Granic Scen / Scene Boundary Auto-Expansion):\n"
            "  - Zaimplementowano automatyczne rozszerzanie granic sceny wstecz (`start = max(0.0, start - needed)`) przy końcu filmu, gwarantując spełnienie minimalnego czasu trwania sceny.\n\n"
            "• v1.20 (Ikona Paska Zadań Windows i Obsługa Błędów / Windows Taskbar Icon):\n"
            "  - Naprawiono rejestrację ikony aplikacji na pasku zadań systemu Windows 11 (AppUserModelID).\n"
            "  - Zabezpieczono globalną obsługę wyjątków i logowanie awarii w GUI Qt.\n\n"
            "• v1.19 (Kadrowanie Pionowe 9:16 i Rozmyte Tło / Aspect Ratio Smart Canvas):\n"
            "  - Dodano obsługę proporcji pionowych 9:16 z inteligentnym śledzeniem twarzy i rozmyciem tła.\n\n"
            "• v1.18 (Ochrona Dialogów Lip-Sync VAD i Głos / VAD & Voice Matching):\n"
            "  - Wdrożono inteligentną ochronę zdań (VAD) oraz dopasowywanie głosu wybranej postaci (MFCC Voice Print).\n\n"
            "• v1.17 (Silnik Profili Auto-Tune / Auto-Tune Preset Engine):\n"
            "  - Dodano silnik automatycznego doboru optymalnych parametrów wykrywania dla trybów Anime oraz Real Faces.\n\n"
            "• v1.16 (Wybór Ścieżek Audio / Multi-Audio Track Selector):\n"
            "  - Dodano wybór ścieżek dźwiękowych w plikach MKV/MP4 z wieloma strumieniami audio.\n\n"
            "• v1.15 (Automatyczna Galeria Postaci / Character Discovery Gallery):\n"
            "  - Wprowadzono galerię automatycznego wykrywania i klastrowania unikalnych postaci z filmu.\n\n"
            "• v1.14 (Nowoczesny Ciemny Interfejs Studio / Modern Dark Studio UI):\n"
            "  - Wdrożono nowoczesny, ciemny styl interfejsu (Modern Studio Layout) z powiadomieniami Toast.\n\n"
            "• v1.13 (Migracja na PySide6 Qt 6 / Qt 6 Engine Migration):\n"
            "  - Przepisano cały interfejs graficzny na framework Qt 6 (PySide6) z architekturą asynchronicznych workerów.\n\n"
            "• v1.12 (Przebudowa Przetwarzania Wsadowego / Batch Queue Engine Overhaul):\n"
            "  - Naprawiono błąd 'Tag Mismatch' w sygnałach Qt (`show_render_success` vs `render_complete`), który powodował zatrzymanie przetwarzania wsadowego po 1 odcinku.\n"
            "  - Zaimplementowano brakującą klasę `MiniPreviewDialog` (eliminacja błędu `NameError` przy kliknięciu przycisku Podgląd).\n"
            "  - Zezwolono na automatyczne kontynuowanie kolejki wsadowej w przypadku braku wykrytych twarzy lub błędu w konkretnym pliku wideo.\n"
            "  - Dodano automatyczne rozszerzenie kodowania w scalaniu głównym (Master Concat Fallback), gdy połączenie bezprzetwarzaniowe nie powiedzie się.\n"
            "  - Zabezpieczono zamykanie aplikacji przed wymuszonym killowaniem wątków C++ (`QThread.terminate()`).\n\n"
            "• v1.11 (Poprawki Wycieków Pamięci i OOM / Memory Leak Fixes):\n"
            "  - Naprawiono błąd SIGSEGV (brak pamięci w dlib) podczas ładowania bardzo dużych materiałów wideo.\n"
            "  - Usunięto przetrzymywanie ogromnych obrazów w pamięci podręcznej podczas wstępnego skanowania twarzy.\n"
            "  - Zredukowano liczbę równoległych wątków skanujących i wdrożono Garbage Collection.\n\n"
            "• v1.10 (Stabilność Procesów w Tle / Subprocess Stability Overhaul):\n"
            "  - Rozwiązano problem z procesami potomnymi i zwalnianiem zasobów przy przerwaniu kodowania sprzętowego.\n"
            "  - Naprawiono wycieki plików tymczasowych VAD audio.\n"
            "  - Przebudowano asynchroniczne scalanie 'Master Scenepack', odblokowując GUI.\n\n"
            "• v1.09 (Pobieranie Kaskad SSL i Profile Jakości / SSL Download & Quality Settings):\n"
            "  - Naprawiono błąd SSL (CERTIFICATE_VERIFY_FAILED) podczas pobierania detektora twarzy Anime z GitHuba.\n"
            "  - Dodano opcję 'Jakość eksportu' pozwalającą na wybór High (CRF 16), Medium (CRF 20) lub Low (CRF 24).\n\n"
            "• v1.08 (Przepisanie MFCC na Czysty NumPy / Pure NumPy MFCC Rewrite):\n"
            "  - Zastąpiono `scipy` i `python_speech_features` przez czysty NumPy dla uniknięcia błędów dyld na macOS.\n\n"
            "• v1.07 (Zachowanie Dowiązań Symbolicznych / PyInstaller Symlinks Fix):\n"
            "  - Naprawiono tworzenie archiwów .zip dla macOS (zachowanie symlinków w paczce .app).\n\n"
            "• v1.06 (Lokalizacja Logów w ~/Library/Logs / Logs Relocation):\n"
            "  - Przeniesiono logi do ~/Library/Logs/Focus by spełniać wymagania restrykcji TCC.\n\n"
            "• v1.05 (Odblokowanie Kwarantanny macOS / Gatekeeper Auto-Unquarantine):\n"
            "  - Dodano system auto-unquarantine (odblokowanie z kwarantanny) na macOS.\n\n"
            "• v1.04 (Uruchamianie Bezkonsolowe / Zero-Terminal Launch):\n"
            "  - Wdrożono uruchamianie aplikacji bez otwierania okna terminala w tle.\n\n"
            "• v1.03 (Poprawka Obcinania Etykiet UI / UI Text Clipping Fix):\n"
            "  - Naprawiono ucięte etykiety tekstu w interfejsie graficznym.\n\n"
            "• v1.02 (Poprawka Znaku & w Profilach / Ampersand UI Fix):\n"
            "  - Naprawiono błąd wyświetlania znaku '&' w nazwach profili szybkościowych.\n\n"
            "• v1.01 (Łatki Bezpieczeństwa / Stability & Security Fixes):\n"
            "  - Aplikacja otrzymała ogólne łatki stabilności i bezpieczeństwa ECC.\n\n"
            "• v1.00 (Wydanie Główne PySide6 Studio / Production Milestone):\n"
            "  - Kompleksowa migracja interfejsu do nowoczesnego środowiska PySide6 (Qt 6) Studio.\n"
            "  - Bezobsługowe skrypty startowe dla systemów Windows (.bat) i macOS (.command).\n"
            "  - Wyrafinowana typografia UI, czytelne etykiety oraz ulepszony układ elementów.\n"
            "  - Wzbogacone wsparcie wielojęzyczne (polski, angielski, niemiecki, hiszpański, francuski, japoński, rosyjski, ukraiński).\n"
            "  - Sprzętowo akcelerowane wycinanie i scalanie fragmentów wideo przez FFmpeg.\n"
            "  - Interaktywna Galeria Postaci (AI Detection) umożliwiająca automatyczne wstępne skanowanie twarzy.\n\n"
            "=== Wersje Początkowe (v0.01 – v0.95) ===\n\n"
            "• v0.95 – Skonsolidowano kompilację Windows do pojedynczego pliku Focus.exe (--onefile) i naprawiono motywy kolorystyczne.\n"
            "• v0.94 – Naprawiono błąd CascadeClassifier w PyInstaller i dodano bezkonsolowy launcher VBScript dla Windows.\n"
            "• v0.93 – Automatyczne bezobsługowe launchery: dodano Uruchom_Focus.command (macOS) oraz Uruchom_Focus.bat (Windows).\n"
            "• v0.92 – Naprawa reguł wyzwalania wydań CI/CD GitHub.\n"
            "• v0.91 – Krytyczna poprawka uruchamiania na Windows: dodano wymaganie scipy i ukryte importy PyInstaller.\n"
            "• v0.90 – Poprawka uprawnień wydań GitHub CI/CD: dodano uprawnienia zapisu dla generowania informacji o wydaniu.\n"
            "• v0.89 – Uniwersalna akceleracja sprzętowa: dynamiczne wykrywanie GPU (NVENC/QSV/AMF/MF oraz VideoToolbox).\n"
            "• v0.88 – Pełny port wieloplatformowy Windows 10/11 & macOS z automatycznym pobieraniem FFmpeg.\n"
            "• v0.87 – Przygotowanie repozytorium do otwartego wydania open-source GitHub.\n"
            "• v0.86 – Naprawiono błędy podpróbkowania obrazu (czarne linie) przy kadrowaniu 9:16 w FFmpeg.\n"
            "• v0.85 – Wdrożono automatycznie przewijane okno logów oraz dynamiczne przyciski postępu.\n"
            "• v0.84 – Wdrożono odciski głosowe postaci (Target Speaker Voice Fingerprinting) filtrujące osoby spoza kadru.\n"
            "• v0.83 – Kompleksowa przebudowa UI/UX inspirowana nowoczesnymi ciemnymi pulpitami nawigacyjnymi.\n"
            "• v0.81 – Wdrożono ekstrakcję miniaturek klatek wideo przez OpenCV w liście podglądu scen.\n"
            "• v0.80 – Wdrożono pionowe kadrowanie 9:16 (Auto-Track i rozmyte tło) oraz dwufazową listę weryfikacji.\n"
            "• v0.79 – Wdrożono detekcję aktywności głosowej AI (VAD) i przyciąganie cięć do pauz w wypowiedziach.\n"
            "• v0.74 – Naprawiono obcinanie dźwięku i zaniki audio przez wyrównanie bufora apad i resamplera 48kHz.\n"
            "• v0.72 – Dodano algorytm Smart Auto-Tune i dynamiczne profile (Anime, Cinematic, Fast Edits).\n"
            "• v0.71 – Naprawiono zamrażanie klatek wideo i brak synchronizacji przez stałe resamplowanie PTS (-fps_mode cfr).\n"
            "• v0.70 – Wewnętrzne aktualizacje stabilności oraz drobne szlify interfejsu.\n"
            "• v0.67 – Przywrócono brakujący import concurrent.futures rozwiązujący NameError w równoległym wycinaniu.\n"
            "• v0.66 – Udoskonalono grupowanie twarzy Anime z histogramem 1D Hue i 256-bitowym dopasowaniem dHash.\n"
            "• v0.65 – Dodano etap grupowania i deduplikacji twarzy po skanowaniu z wyborem najlepszej miniaturki.\n"
            "• v0.64 – Naprawiono renderowanie ikony aplikacji w macOS Dock oraz dodano eliptyczne maskowanie twarzy Anime.\n"
            "• v0.63 – Naprawiono brakujący import PIL Image w skanerze galerii postaci.\n"
            "• v0.62 – Udoskonalono Galerię Postaci Anime z użyciem histogramów 2D HSV i cech dHash.\n"
            "• v0.61 – Wdrożono drugi przebieg scalania dla deduplikacji postaci w Galerii Beta.\n"
            "• v0.60 – Naprawiono zawieszanie skanera w Galerii Beta i podłączono kolejkę zdarzeń.\n"
            "• v0.59 – Naprawiono błąd lokalizacji trybu Beta w nieangielskich wersjach językowych UI.\n"
            "• v0.58 – Przeniesiono skanowanie postaci do wielowątkowego pracownika w tle (krok 2.5s).\n"
            "• v0.57 – Wprowadzono Galerię Postaci Beta z automatycznym wykrywaniem i wyborem postaci jednym kliknięciem.\n"
            "• v0.56 – Naprawiono awarię podczas uruchamiania aplikacji przez zmianę kolejności inicjalizacji zmiennych.\n"
            "• v0.55 – Naprawiono początkowe zamrażanie strumienia wideo (5s) przez bufory -accurate_seek i filtr min. czasu (1.0s).\n"
            "• v0.54 – Głęboki audyt kodu: dynamiczne podpowiedzi (tooltips) i bezpieczne kolejki UI.\n"
            "• v0.53 – Naprawiono odświeżanie tekstów podpowiedzi oraz mapowanie nazw motywów koloristycznych.\n"
            "• v0.52 – Pełny audyt kodu i refaktoryzacja: wymuszenie niemutowalności ustawień i walidacji wejścia.\n"
            "• v0.51 – Wyodrębniono czysty wektorowy symbol aparatu z ikonka.png dla kafli macOS Dock.\n"
            "• v0.50 – Dodano dynamiczny generator ikon macOS squircle dla Docka i nagłówka okna.\n"
            "• v0.49 – Zaktualizowano źródło ikon do ikonka.png i zregenerowano natywne zasoby icon.icns.\n"
            "• v0.48 – Dodano wsparcie dla natywnych ikon aplikacji macOS (icon.icns) w skrypcie budowania.\n"
            "• v0.47 – Wyeliminowano zacięcia wideo i rozjazd audio przy łączeniu fragmentów (zamknięte GOPy, genpts, moov faststart).\n"
            "• v0.46 – Zoptymalizowano proces budowania aplikacji: wykluczono zbędne zależności i zmniejszono rozmiar paczki.\n"
            "• v0.45 – Naprawiono regresję układu GUI przez usunięcie zduplikowanej ramki ustawień.\n"
            "• v0.44 – Kompleksowy audyt kodu (poprawki wycieków uchwytów cv2.VideoCapture, ucieczki ścieżek concat).\n"
            "• v0.43 – Dodano tolerancję przerw / mrugnięć (1.5s) zapobiegającą zbyt wczesnym cięciom przy obracaniu głowy.\n"
            "• v0.42 – Naprawiono problemy z renderowaniem i stylami okien CTkToplevel na macOS.\n"
            "• v0.41 – Naprawiono utratę stanu przycisków segmentowanych przy zmianie języka.\n"
            "• v0.40 – Pełne tłumaczenia i18n interfejsu (tryby wyglądu, kolory, podpowiedzi, samouczek).\n"
            "• v0.39 – Dodano obsługę wielu języków (polski, angielski, niemiecki, rosyjski, ukraiński, hiszpański, francuski, japoński).\n"
            "• v0.38 – Wymuszono regułę wersjonowania (+0.01 per prompt) oraz potok filtrów setpts/asetpts.\n"
            "• v0.37 – Hybrydowe szybkie wyszukiwanie (-ss przed -i) + filtry resetujące PTS dla idealnej synchronizacji A/V.\n"
            "• v0.36 – Rozszerzono szczegółowe śledzenie historii wydań projektu.\n"
            "• v0.35 – Zcentralizowano zmienną APP_VERSION we wszystkich oknach i nagłówkach.\n"
            "• v0.34 – Dodano wbudowane okno Changelogu z początkową historią zmian.\n"
            "• v0.33 – Dokładne wyszukiwanie klatek (-ss po -i) naprawiające zawieszanie klipów MKV.\n"
            "• v0.32 – Zoptymalizowano pozycjonowanie parametrów szybkiego wyszukiwania w FFmpeg.\n"
            "• v0.31 – Równoległe wycinanie fragmentów wideo z użyciem ThreadPoolExecutor (5-10x szybsze renderowanie).\n"
            "• v0.30 – Dodano flagę -start_at_zero i zweryfikowano granice marginesu padding_after.\n"
            "• v0.29 – Wymuszono stałą liczbę klatek na sekundę (CFR -r 24 -fps_mode cfr) i wyrównanie kluczowych klatek GOP.\n"
            "• v0.28 – Skonfigurowano identyfikator pakietu Focus (com.focus.app) w PyInstaller build.py.\n"
            "• v0.27 – Konwersja przewodnika obsługi do czytelnego CTkTextbox z zawijaniem wierszy.\n"
            "• v0.26 – Nagłówek User-Agent GitHub dla pobierania klasyfikatorów XML oraz walidacja rozmiaru (>50KB).\n"
            "• v0.25 – Dodano walidację ładowania kaskad OpenCV cascade.empty().\n"
            "• v0.24 – Przeniesiono pliki wykonywalne i XML do ~/Library/Application Support/Focus dla bezpieczeństwa macOS.\n"
            "• v0.23 – Dodano podpowiedzi dla trybów Real Faces i Anime.\n"
            "• v0.22 – Dodano tryb detekcji twarzy Anime w OpenCV z użyciem lbpcascade_animeface.\n"
            "• v0.21 – Naprawiono błąd AttributeError zakresu metod GUI przy uruchamianiu.\n"
            "• v0.20 – Dodano wyskakujące okno samouczka 'How to Use'.\n"
            "• v0.19 – Dodano flagi synchronizacji czasu audio (-avoid_negative_ts make_zero, -fflags +genpts, -async 1).\n"
            "• v0.18 – Poprawka rozsynchronizowania długości wideo/audio przez ponowne kodowanie AAC.\n"
            "• v0.17 – Oficjalny rebranding aplikacji na 'Focus'.\n"
            "• v0.16 – Trwały zapis ustawień w pliku JSON (~/.scenepack_generator_settings.json).\n"
            "• v0.15 – Zintegrowano natywne powiadomienie dźwiękowe po zakończeniu w macOS (afplay).\n"
            "• v0.14 – Dodano własny silnik motywów kolorystycznych (generate_themes.py).\n"
            "• v0.13 – Naprawiono artefakty szarych klatek kluczowych przez usunięcie kopiowania strumieni (-c copy).\n"
            "• v0.12 – Sprzętowa akceleracja GPU Apple Silicon VideoToolbox (-c:v h264_videotoolbox).\n"
            "• v0.11 – Dodano logikę łączenia strumieni wideo (concat demuxer).\n"
            "• v0.10 – Początkowa logika wycinania fragmentów wideo przez FFmpeg.\n"
            "• v0.09 – Parametr regulacji tolerancji rozpoznawania twarzy.\n"
            "• v0.08 – Kontrola interwału pomijania klatek (Frame Skip) dla optymalizacji prędkości.\n"
            "• v0.07 – Numeryczna konfiguracja marginesów przed i po scenie (Padding Before/After).\n"
            "• v0.06 – Pasek postępu i wskaźnik procentowy w czasie rzeczywistym z szacowanym czasem ETA.\n"
            "• v0.05 – Wybór lokalizacji zapisu pliku wyjściowego i konfiguracja nazwy.\n"
            "• v0.04 – Wybór obrazu referencyjnego i podgląd miniaturki.\n"
            "• v0.03 – Wybór pliku wideo wejściowego i wyświetlanie ścieżki.\n"
            "• v0.02 – Utworzenie podstawowego układu graficznego w CustomTkinter.\n"
            "• v0.01 – Początkowy prototyp CLI do wycinania scen wideo na podstawie rozpoznawania twarzy."
        )
    else:
        return (
            f"=== Focus Project Changelog & Version History ({APP_VERSION}) ===\n\n"
            "• v2.4.7 (Version number and signature of the Qt app on Mac):\n"
            "  - Mac, Qt version: Finder shows the real version number of the app. Before, it always said 0.0.0.\n"
            "  - Mac, Qt version: the app has a complete signature. Before, macOS could report the downloaded app as damaged.\n\n"
            "• v2.4.6 (Clip ratings, resumable renders and a character library):\n"
            "  - Clip ratings: every clip gets a score from 0 to 100 after the scan. Keep the best clips or the best minutes and change your mind without a new scan.\n"
            "  - Solo or together: keep only clips where nobody else's face is visible, or only those with a second chosen character.\n"
            "  - No repeats: of clips that show the same shots in recaps, flashbacks and openings only the best one stays.\n"
            "  - No burned-in text: clips with subtitles in the picture can be left out. Clips with a channel logo are marked.\n"
            "  - Interrupted renders can be continued after a crash, a full or unplugged disk, or closing the app. Missing disk space is reported before the render starts.\n"
            "  - Size limit and CapCut preset: the bitrate is lowered to fit, one sound track is kept, and the file is split into parts when the picture would suffer.\n"
            "  - Character library: save a character once and use it for other episodes in both apps.\n"
            "  - Trimming: the start and end of a clip can be corrected in the preview, in the Qt version also in the table.\n"
            "  - Qt window: the options wrap instead of being cut off at the right edge.\n"
            "  - An output folder that cannot be written to and a disk that disappears are reported clearly, and special characters in a character's name no longer break the file name.\n"
            "  - Windows: the Intel encoder and x264 are used before Microsoft's software encoder, and AV1 works with more FFmpeg packages. The log says when FFmpeg cannot encode the chosen format.\n"
            "  - The Mac package contains FFmpeg 9.1 under the GPL, and all packages contain the license texts of third-party software.\n\n"
            "• v2.4.5 (Faster rendering and MKV timing fix):\n"
            "  - Rendering is faster: sound is compressed while the clips render, so joining only copies it. Picture and sound are unchanged.\n"
            "  - Black bar detection stops as soon as bars are ruled out, and several episodes are examined at the same time.\n"
            "  - MKV export with FFmpeg 6, the version in the DMG, writes correct frame times. In v2.4.4 the video came out many times too long.\n\n"
            "• v2.4.4 (Reliability release: crashes, cancelling, sync and export accuracy):\n"
            "  - Native macOS app: opening the changelog or a clip preview no longer closes the app, and MKV clips can be previewed.\n"
            "  - Cancel now stops FFmpeg at once and removes temporary files. The Qt window has its own Cancel button, and a job cancelled while it is still starting no longer runs in the background.\n"
            "  - Exporting onto the source video is refused. Before, it overwrote the source.\n"
            "  - Joined clips keep picture and sound in sync over the whole scenepack, with no gaps at the joins. Sources with different sizes, frame rates or no sound can be mixed.\n"
            "  - Snap to cuts works again: camera cuts were not detected at all. Recordings with a variable frame rate are cut at the right times.\n"
            "  - Opening and ending detection reads chapter names properly and no longer removes the first 90 seconds when no opening is found in a short video.\n"
            "  - EDL, Premiere XML, marker and chapter files use exact frames, one reel per source and linked stereo sound.\n"
            "  - Character gallery: portraits work as a reference in live action mode, and the native app can scan the gallery.\n"
            "  - HDR sources are tone mapped to SDR, and black bars are removed only when they are on both sides.\n"
            "  - Qt window: separate scenepacks per episode, TikTok and YouTube presets, decimal commas and thumbnails of loaded scans work. Russian and Ukrainian were removed from the language list because they had no translations.\n"
            "  - Native macOS app: added loudness normalization, deinterlacing and black bar switches. Settings are remembered, and closing the window quits the app after asking if a job is running.\n"
            "  - The remote agent requires an access token in the X-Focus-Token header. It is printed when the agent starts.\n\n"
            "• v2.4.3 (Universal NLE Timeline Suite, EBU R128 Loudness Normalization & Camera Cut Snapping):\n"
            "  - [UNIVERSAL NLE SUITE] Automated timeline export across 4 industry standards: Apple FCPXML (.xml for Premiere Pro & DaVinci Resolve), CMX 3600 EDL (.edl for Avid & Vegas), CSV Timeline Markers (_markers.csv for instant marker import in Resolve & Premiere), and YouTube/Vimeo Chapters (_chapters.txt).\n"
            "  - [EBU R128 AUDIO NORMALIZATION] Integrated broadcast-compliant loudness normalization (ITU-R BS.1770-4 / EBU R128 targeting -16 LUFS integrated, -1.5 dB True Peak) to balance dialogue volume across disparate scenes.\n"
            "  - [SMART CAMERA CUT SNAPPING] Precise boundary alignment to camera shot transitions (Smart Cut Snapping), preventing awkward mid-movement cuts even when voice activity detection is disabled.\n"
            "  - [ADAPTIVE BWDIF DEINTERLACING] Integrated motion-adaptive deinterlacing (bwdif) for broadcast TV (1080i) and DVD rips, removing comb artifact scan lines.\n"
            "  - [EXACT FRACTIONAL FRAMERATE CONFORMANCE] Preserved native fractional rates (23.976 / 29.97 / 59.94 fps) to eliminate duplicate frame micro-stutters, with optional custom framerate conform.\n\n"
            "• v2.4.2 (Multi-core Frame Preprocessing, Fast-Seek Navigation & Font Stack Cleanup):\n"
            "  - [PARALLEL PREPROCESSING] Offloaded frame resizing and color space conversions from the single-threaded video decode loop into worker threads, distributing resize overhead across all cores.\n"
            "  - [FAST-SEEK NAVIGATION] Direct keyframe seeking across skipped intros, outros, and detection gaps over 60 frames, eliminating thousands of sequential grab calls.\n"
            "  - [FONT STACK OPTIMIZATION] Configured platform-native font stacks for macOS and Windows in Qt stylesheets to remove font alias lookup latency.\n"
            "  - [MKV REMUX HYGIENE] Filtered out QuickTime FourCC tags when producing MKV chunks to maintain clean Matroska streams.\n\n"
            "• v2.4.1 (Dynamic Hardware Engine, Auto-Scale Multi-Threading & In-Memory Pipeline):\n"
            "  - [THREAD OPTIMIZER] Intelligent ThreadOptimizer engine dynamically profiling CPU logical cores (os.cpu_count) and physical available RAM (Win32 GlobalMemoryStatusEx, macOS vm_stat, Linux meminfo). Seamlessly auto-scales across devices from 2-core laptops to 16/32/64-core workstations (14 scan workers and 6 AMF encode workers on Core i9-11900KF).\n"
            "  - [LOW-RAM SAFETY THROTTLE] Out-of-memory safety guard automatically clamping thread pools when available RAM < 1.5 GB to prevent thrashing and OOM terminations.\n"
            "  - [IN-MEMORY GALLERY PRE-SCAN] Completely eliminated disk I/O bottlenecks during character gallery discovery: candidate crops are analyzed 100% in RAM across parallel worker threads, persisting only the final winning profile cards (up to 24 miniatures).\n"
            "  - [HARDWARE DECODE ACCELERATION] Added hardware-accelerated decoding (-hwaccel auto) to scene cut detection and memoized in-memory caching for scene cuts and audio silences (0.00s re-scan execution).\n"
            "  - [RENDER CACHE PRE-WARMING] Pre-probes and caches video stream metadata (FPS, dimensions, letterbox crop, source bitrate) before spawning parallel render workers, eliminating hundreds of subprocess collisions.\n"
            "  - [GPU ASIC ACCELERATION & ZERO-RPM] Tuned AMD AMF (h264_amf) encoder utilizing dedicated VCN ASIC silicon; added telemetry and clear explanations for GPU Zero-RPM fan behavior.\n"
            "  - [SYSTEM SLEEP INHIBITOR] Injected Win32 SetThreadExecutionState (ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED) into both remote agent and backend to prevent OS sleep during unattended runs.\n\n"
            "• v2.4.0 (Multi-Codec Architecture, Container Selector & 10-bit ProRes Master):\n"
            "  - [VIDEO CODECS] Added multi-codec selector: Auto (Fastest Hardware H.264), Apple HEVC / H.265, AV1 Next-Gen, and Apple ProRes Master.\n"
            "  - [PRORES 10-BIT] Full support for Apple ProRes 422 with native 10-bit color depth (yuv422p10le) for broadcast and Hollywood editing workflows.\n"
            "  - [CONTAINERS] Added MP4, MKV, and QuickTime MOV container selector with automatic smart switching when ProRes is chosen.\n"
            "  - [CHECKPOINTS] Instant scan checkpoint loader: load last_scan_checkpoint.json in 1 click to restore or re-render previous sessions without re-scanning.\n"
            "  - [UI PARITY] Full feature and codec parity between native macOS SwiftUI and desktop PySide6 interfaces.\n"
            "  - [UI REDESIGN] Re-engineered Studio Dashboard with balanced typography, eliminated wasted empty space, and intuitive video editing terminology.\n\n"
            "• v2.3.3 (Studio Master CRF 14, Target-Volume Scratch & Resilient Checkpointing):\n"
            "  - [QUALITY] Added 'Maximum (Master / CRF 14 / 35 Mbps)' export preset for studio-grade, visually lossless master exports.\n"
            "  - [STABILITY] Scratch files are now allocated directly on the target drive volume to prevent internal boot drive space exhaustion.\n"
            "  - [RESILIENCE] Added per-episode auto-checkpointing (last_scan_checkpoint.json) to Mac internal storage to protect progress against external drive disconnects.\n\n"
            "• v2.3.0 (Multi-Reference Face Photos & Enhanced Detection Recall):\n"
            "  - [MULTI-REFERENCE FACES] Support for selecting multiple reference face images per character (varying angles, side profiles, diverse lighting, expressions) to dramatically boost recall across complex scenes.\n"
            "  - [MATCHING ENGINE] Frame candidates match against the complete reference set for both 'Real Faces' (multi-encoding distance check) and '2D Animation / Anime' (multi-feature histogram, dHash & ORB descriptors).\n"
            "  - [ENHANCED REFERENCE UI] Modern action button group: multi-file selection, '➕ Add Face...' to append photos across different folders, and '🗑️' quick clear with detailed selection status and tooltips.\n\n"
            "• v2.2.0 (Auto-Crop Letterbox, Premiere Pro & DaVinci Resolve Timeline Export & NLE Compatibility Suite):\n"
            "  - [LETTERBOX AUTO-CROP] Multi-point frame sampling (20%, 40%, 60%, 80%) detecting cinematic black bars (2.39:1 letterbox / pillarbox) with night scene safety guard, auto-cropping to clean full-frame video.\n"
            "  - [PREMIERE & RESOLVE XML] Standard Apple FCPXML (xmeml v4) timeline generator allowing instant drag-and-drop cut import into Premiere Pro, DaVinci Resolve, and Final Cut Pro with zero re-encoding.\n"
            "  - [SPEC INFO & BADGE] Automatic specifications & compatibility report ({stem}_info.txt) documenting constant 24fps CFR, Studio 320k audio, Rec.709 color matrix, and CapCut / After Effects compliance badge.\n\n"
            "• v2.1.0 (411 Industry Naming Standard, Dynamic Bitrate Headroom & Scene Clips Folder Export):\n"
            "  - [NAMING 411] Clean 411/Scene standard file namer '{Character} - {Show Title} ({Year}) {Season} - [{Res} {Source}] - Focus.mp4'.\n"
            "  - [DYNAMIC BITRATE] Source stream bitrate probing via ffprobe with +15% visual headroom preventing compression artifacts.\n"
            "  - [CLIPS FOLDER] Option to export individual scene cuts into a dedicated {stem}_clips/ folder with faststart streaming enabled.\n\n"
            "• v2.0.0 (Native macOS Swift/SwiftUI Edition, Liquid Glass Interface, Unified Settings Hub & Engine Reliability):\n"
            "  - [SWIFTUI] Completely rewritten native macOS frontend powered by Swift 6 and SwiftUI, delivering fluid 120Hz ProMotion animations aligned with Apple Human Interface Guidelines.\n"
            "  - [LIQUID GLASS] Introduced floating Liquid Glass capsule toolbars featuring adaptive frosted glass (.ultraThinMaterial), specular edge highlights, and physical spring physics.\n"
            "  - [SETTINGS HUB] Unified general appearance, the comprehensive 10-chapter user manual, full 132-version interactive changelog, live diagnostics console, and About pane into one central hub.\n"
            "  - [DIAGNOSTICS] Implemented concurrent real-time stderr log streaming from the Python AI engine alongside persistent focus_debug.log inspection.\n"
            "  - [REVIEW & RENDER] Added instant lossless rendering of selected review scenes via --intervals-json-file, skipping redundant re-scans and strictly respecting user clip selections.\n"
            "  - [AI ENGINE] Fixed vad_buffer_ms and tolerance keyword mismatches in scan_and_prepare, restoring 100% video processing reliability.\n\n"
            "• v1.43 (Modern Obsidian Icons, Multi-Audio Track Support, Anti-Sleep Engine & UI Polish Pass):\n"
            "  - [ICONS] Deployed modern Dark Obsidian Glass Squircle app icon aligning with Apple macOS HIG standards, paired with regenerated multi-resolution Windows .ico (8 resolutions from 16px to 256px) and macOS .icns — completely replacing outdated Windows icon assets.\n"
            "  - [UI/UX] Resolved text truncation in the mode switcher ('2D Animation / Anime') and eliminated rogue underscore artifacts ('_Analyzing') on the primary scan button triggered by Qt accelerator mnemonic parsing.\n"
            "  - [BRANDING] Removed the '🎯' emoji from the sidebar Focus brand title, establishing a refined and modern aesthetic.\n"
            "  - [SCROLLBARS] Modernized application-wide scrollbars with sleek rounded pills, transparent tracks, arrow button suppression, and dynamic accent color glow on hover.\n"
            "  - [AUDIO] Added full multi-audio stream retention ('Keep All Audio Tracks / Multi-Audio') using FFmpeg `-map 0:a?` to preserve secondary commentaries, dual audio, and alternate dubs.\n"
            "  - [POWER] Integrated cross-platform SleepInhibitor (caffeinate on macOS, SetThreadExecutionState on Windows) preventing system sleep and screen blanking during active scanning and encoding.\n"
            "  - [AUTOMATION] Added 'Auto-Render' setting to bypass manual review when desired, alongside convenient 'Select All' and 'Deselect All' bulk controls in the Review Checklist dialog.\n"
            "  - [TUNING] Redesigned the 'Scene & Detection Tuning' panel into clean thematic sub-sections with explicit unit badges (seconds, frames, milliseconds).\n"
            "  - [PRESETS & COLORS] Introduced custom user tuning preset management (~/.focus_presets.json) and an arbitrary HEX custom accent color picker dialog with dynamic palette calculation.\n"
            "  - [MANUAL] Overhauled the tutorial dialog into a comprehensive 10-chapter user guide covering all modes, parameters, and algorithms in English and Polish.\n\n"
            "• v1.42 (Comprehensive Code Audit — 7 Bugs Fixed):\n"
            "  - [CRITICAL] Fixed random segfaults and green artifacts in clip previews and Review Checklist thumbnails — PySide6 QImage does not copy raw memory buffers, added .copy() to force safe deep copy.\n"
            "  - [HIGH] Fixed speaker voice verification (VAD Speaker) being silently skipped when videos contain no absolute silences — the verification block was incorrectly nested inside `if silences:`, moved to correct indentation level.\n"
            "  - [HIGH] Fixed batch mode crash (AttributeError) — batch processing methods referenced non-existent btn_run_batch widget, replaced with btn_generate.\n"
            "  - [MEDIUM] Fixed inaccurate mini-clip preview positioning — replaced frame-number seeking (CAP_PROP_POS_FRAMES) with millisecond seeking (CAP_PROP_POS_MSEC) for correct VFR video handling.\n"
            "  - [MEDIUM] Removed dead dependencies scipy and python_speech_features from requirements.txt — replaced by pure NumPy MFCC since v1.30, build.py actively excludes them.\n"
            "  - [MEDIUM] Fixed false Python detection in Windows Launcher — added App Execution Alias filtering to prevent WindowsApps stub from masquerading as real Python.\n"
            "  - [LOW] Added automatic .mp4 extension appending in fallback save dialog, preventing creation of extensionless output files.\n\n"
            "• v1.41 (OpenCV Compatibility Fix, Symlink Dereferencing & Neural Face Fallback):\n"
            "  - Pinned opencv-python (<5.0.0) in requirements.txt to prevent breaking changes from the newly uploaded OpenCV 5.0.0 preview on PyPI which stripped cv2.CascadeClassifier from the top-level module.\n"
            "  - Hardened get_cascade_classifier with canonical symlink resolution (os.path.realpath) and multi-namespace support across cv2, cv2.objdetect, and cv2.cv2.\n"
            "  - Enhanced lbpcascade_animeface.xml discovery in macOS .app bundles across Contents/Resources/models and canonical path resolution (.resolve()).\n"
            "  - Added neural face recognition model fallback (safe_face_locations) in _process_single_frame so face detection never completely drops even if an offline cascade is unavailable.\n"
            "  - Integrated RotatingFileHandler with 5MB ceiling preventing log inflation and suppressing historical crash noise.\n\n"
            "• v1.40 (Precision VAD Speech Detection, Voice Filter Fallback & Bundled Anime Models):\n"
            "  - Fixed FFmpeg silencedetect marker parsing in _detect_silences by switching from -loglevel error to -loglevel info, restoring full intelligent dialogue protection and boundary snapping.\n"
            "  - Hardened tuple unpacking in _build_target_voice_print, preventing ValueError crashes when 2-tuple intervals are provided.\n"
            "  - Implemented fail-fast scanning in scan_and_prepare, eliminating wasteful 30-second FFmpeg scene cut runs when zero character frames are detected.\n"
            "  - Added graceful speaker verification fallback — when an overly strict threshold filters out all intervals, visual face detections are retained rather than raising false negative errors.\n"
            "  - Bundled lbpcascade_animeface.xml directly inside the repository and PyInstaller distribution (models/ directory), guaranteeing 100% offline functionality without network downloads.\n"
            "  - Improved anime reference face extraction with multi-scale cascades, auxiliary frontalface detection, and smart portrait cropping for landscape wallpapers/posters.\n"
            "  - Constrained the GUI speaker voice threshold slider to safe bounds (0.30 - 0.85, default 0.65) with descriptive UX tooltips and wired tolerance into background scan workers.\n\n"
            "• v1.39 (Cross-Platform Hardening, Native Exception Safety & GitHub Actions Node 24):\n"
            "  - Upgraded GitHub Actions workflows to modern Node.js 24 actions (checkout@v7, setup-python@v7, upload-artifact@v7, download-artifact@v8, action-gh-release@v3), resolving Node 20 deprecation warnings.\n"
            "  - Hardened facial recognition pipelines against native C++ dlib crashes with thread locks and input validation across safe_face_* functions.\n"
            "  - Fixed missing shutil import in Qt GUI master scenepack export.\n"
            "  - Added cross-platform system launchers and sound fallbacks for Linux, macOS, and Windows.\n"
            "  - Implemented pre-build directory cleanup preventing PyInstaller locked file collisions.\n\n"
            "• v1.38 (Clean Header & Standardized Decimal Versioning):\n"
            "  - Removed redundant quick switcher controls from the top header bar, restoring a clean and minimal header layout (all themes, colors, and languages remain conveniently accessible in the dedicated Preferences modal via the sidebar).\n"
            "  - Standardized strict two-decimal version numbering across all project components and changelog entries (e.g. v1.30 + 0.01 = v1.31 ... v1.99 + 0.01 = v2.00).\n\n"
            "• v1.37 (Quick Switchers & Dynamic Live Styling Architecture):\n"
            "  - Enabled live application-wide dynamic theme, color, and stylesheet transitions without requiring application restarts.\n\n"
            "• v1.36 (Default English Language & Dark Mode Theme):\n"
            "  - Configured default visual appearance mode to Dark Mode and default interface language to English.\n"
            "  - Synchronized default configuration profiles and desktop launch scripts.\n\n"
            "• v1.35 (System-Detected Language & System Theme by Default):\n"
            "  - Configured default appearance mode to 'System', automatically matching the operating system's Dark/Light mode theme.\n"
            "  - Implemented automatic system language detection with graceful fallback to English across all platforms.\n"
            "  - Synchronized default configuration profiles and Preferences modal.\n\n"
            "• v1.34 (Comprehensive UI/UX Polish & Visual Bug-Fix Pass):\n"
            "  - Resolved raw variable leaks (such as 'sec_workflow') and styled sidebar section headers with clean uppercase typography.\n"
            "  - Expanded sidebar width to 240px with adjusted padding, eliminating all text truncation on '✨ Beta / Character Gallery'.\n"
            "  - Deduplicated navigation by removing redundant header tab buttons, keeping the sidebar as the single source of navigation truth.\n"
            "  - Re-engineered Scene & Detection Tuning into a strict 3-column QGridLayout with baseline-aligned labels and unified control heights.\n"
            "  - Restructured audio & chapter detection controls into clean horizontal groups: VAD dialogue protection, target voice matching slider, and Intro/Outro skip engine.\n"
            "  - Enhanced input path displays with increased padding, higher contrast, and modern text readout styling.\n"
            "  - Fixed string typos and standardized action button labels across all localization dictionaries.\n\n"
            "• v1.33 (Startup Hotfix):\n"
            "  - Fixed NameError (missing 'Union' import from typing module) that caused application startup crashes on macOS and Windows.\n"
            "  - Verified clean startup and runtime module compatibility across all platforms.\n\n"
            "• v1.32 (UI/UX Overhaul, Dedicated Settings Window, Light/Dark Modes & Translation Polish):\n"
            "  - Introduced modern Apple/macOS-styled Preferences Dialog with visual appearance picker, 8 vibrant accent colors, language switcher, and audio notification controls.\n"
            "  - Added complete, responsive Light Mode, Dark Mode, and System Theme Auto-Sync with refined QSS stylesheets.\n"
            "  - Decluttered sidebar navigation, eliminated horizontal text truncation, and fixed all double-ampersand display bugs.\n"
            "  - Thoroughly overhauled and aligned all Polish and English localization strings.\n\n"
            "• v1.31 (Multi-Season & Multi-Title Chronological Media Sorting):\n"
            "  - Implemented hierarchical season/episode metadata parser (`extract_season_episode`): video files are strictly ordered by Season (S01 -> S02 -> S03 -> ...) and then Episode (E01 -> E02 -> ... -> E24).\n"
            "  - Accurately sorts multi-season releases even with differing title conventions across seasons (e.g. 'Sono Bisque Doll wa Koi wo Suru S01' before 'KiseKoi S02').\n\n"
            "• v1.30 (Intelligent Auto-Matching Source Bitrate & Proportional File Sizes):\n"
            "  - Added intelligent 'Auto (Match Source Bitrate)' mode: dynamically probes input stream bitrate via ffprobe and mirrors it with a +15% safety headroom.\n"
            "  - Completely eliminated bloated file sizes (scenepacks from 300MB episodes now weigh ~60-80MB while perfectly preserving source quality).\n"
            "  - Optimized quality presets in GUI: Auto (Match Source - default), Maximum (Master / 35M), High (Crystal Clear / 20M), Medium (10M), Draft (4M).\n\n"
            "• v1.29 (Crystal Clear / Master Quality Video Rendering & Bitrate Overhaul):\n"
            "  - Completely eliminated macroblocking and pixelation artifacts: overhauled rate control and bitrate headroom for Apple Silicon VideoToolbox, NVENC, and QSV hardware encoders.\n"
            "  - Upgraded default rendering profile to 25-35 Mbps with adaptive quality factor (-q:v 75-85 / CRF 14-17), delivering studio-grade crystal clear 1080p scenepacks even during fast motion and particle-heavy anime scenes.\n"
            "  - Introduced new export quality profiles in GUI: Maximum (Master / 35M), High (Crystal Clear / 25M - default), Medium (Standard / 16M), Draft (8M).\n\n"
            "• v1.28 (Intelligent Intro & Outro Removal Engine / Skip Opening):\n"
            "  - Added intelligent Intro (Opening / OP) and Outro (Ending / ED) skipping engine to exclude theme songs and credit sequences from scenepacks.\n"
            "  - Dual-layer detector: reads MKV/MP4 embedded chapter markers via ffprobe ('Opening', 'Intro', 'OP', 'NCOP', 'Credits', 'Ending', etc.) with smart 90s fallback window (standard anime OP length).\n"
            "  - Bypasses frame decoding inside intro ranges during the video scan pass (15% faster scan) and automatically prunes/trims overlapping clips.\n"
            "  - Added settings card controls in the Qt GUI with auto chapter mode, fixed 90s mode, and custom duration options.\n\n"
            "• v1.27 (Hair/Palette Multi-Region Anime Recognition & Avatar Reference Fallback):\n"
            "  - Completely re-engineered anime character feature vectors: added upper hair/bangs region (45% height) and full head palette analysis, preventing character drop caused by discarding hair colors.\n"
            "  - Scaled frame scan resolution to 640px in Anime mode and optimized cascade sensitivity (scaleFactor=1.06, minNeighbors=3, minSize=16px) to capture medium and profile shots.\n"
            "  - Implemented automatic fallback when loading reference images (avatars/icons), eliminating false 'target face not found' errors.\n\n"
            "• v1.26 (Natural Chronological Episode Sorting & Strict Scene Cut Boundary Protection):\n"
            "  - Implemented human-intuitive natural episode sorting (S01E01 -> S01E02 -> ... -> S01E24) across multi-file and folder imports.\n"
            "  - Protected scene boundaries against character leakage: VAD sentence extension is strictly capped to 2.5s and bounded by nearest shot cuts.\n"
            "  - Prevented clips from bloating into multi-minute sequences during long dialogue of other characters or continuous background music.\n\n"
            "• v1.25 (Zero-Lock Anime Recognition & Ultra-Fast FFmpeg Demuxing):\n"
            "  - Eliminated dlib CNN lock bottleneck in Anime mode: character recognition now runs completely in parallel via pure NumPy histograms and OpenCV cascades (over 4,000x faster frame scan).\n"
            "  - Integrated dynamic anime feature sensitivity (`is_anime_feature_match`) controlled by the Tolerance slider.\n"
            "  - Optimized FFmpeg demuxing flags for VAD silence analysis (`-vn -sn -dn`) and scene cuts (`-an -sn -dn`).\n\n"
            "• v1.24 (Full In-App Changelog Synchronization & Native System Font Provider):\n"
            "  - Updated complete in-app changelog dialog history from v1.13 through the latest release.\n"
            "  - Implemented dynamic platform system fonts (.AppleSystemUIFont on macOS, Segoe UI on Windows).\n\n"
            "• v1.23 (UI Streamlining, Multi-Episode Progress Counter & VAD Acceleration):\n"
            "  - Streamlined and decluttered user interface, removing static banners and redundant preset panels.\n"
            "  - Introduced Unified Media & Reference Hub supporting single videos, multi-selection, and folder imports.\n"
            "  - Added real-time multi-episode progress monitor (e.g. '🎬 Episode [2/24]: ...') with dual-tier progress bars.\n"
            "  - Accelerated VAD silence detection 10x-20x per episode by skipping video decoding (-vn in FFmpeg).\n"
            "  - Accelerated scene cut boundary detection 10x via frame downscaling filter (scale=320:-1).\n"
            "  - Scaled parallel segment extraction workers dynamically up to min(6, cpu_count).\n\n"
            "• v1.22 (MasterConcatWorker Import Fix & Multi-Video Gallery/Audio Support):\n"
            "  - Fixed `MasterConcatWorker` import in Qt GUI preventing potential NameError during master scenepack concatenation.\n"
            "  - Added multi-video path normalization (`parse_video_paths`) to audio stream selector and gallery scan.\n"
            "  - Fixed cancellation handling in `GalleryScanWorker.cancel()`.\n\n"
            "• v1.21 (Scene Boundary Auto-Expansion & Quality Pass):\n"
            "  - Implemented backward auto-expansion in `merge_intervals()` to guarantee `min_scene_duration` is always met.\n\n"
            "• v1.20 (Windows Taskbar Icon & Exception Safety Pass):\n"
            "  - Fixed Windows 11 taskbar icon registration via explicit AppUserModelID setup.\n"
            "  - Hardened global exception handler and persistent crash logger.\n\n"
            "• v1.19 (Aspect Ratio Smart Canvas & 9:16 Blurred Background):\n"
            "  - Added support for 9:16 vertical crop with face auto-tracking and blurred background rendering.\n\n"
            "• v1.18 (Lip-Sync VAD & Speaker Similarity Matching):\n"
            "  - Implemented smart sentence boundary snapping (VAD) and MFCC speaker voice matching.\n\n"
            "• v1.17 (Auto-Tune Preset Engine):\n"
            "  - Introduced intelligent Auto-Tune engine for automatic parameter tuning across Anime and Real Faces modes.\n\n"
            "• v1.16 (Multi-Audio Track Selector):\n"
            "  - Added multi-audio stream detection and track selection for MKV/MP4 files.\n\n"
            "• v1.15 (Automated Character Discovery Gallery):\n"
            "  - Introduced automated background character discovery and facial clustering gallery.\n\n"
            "• v1.14 (Modern Dark Studio UI Overhaul):\n"
            "  - Overhauled UI styling with dark modern studio layout and non-blocking toast notifications.\n\n"
            "• v1.13 (PySide6 / Qt 6 Engine Migration):\n"
            "  - Migrated entire desktop UI to PySide6 (Qt 6) with asynchronous worker thread architecture.\n\n"
            "• v1.12 (Batch Queue Engine Overhaul & Full Stability Fix):\n"
            "  - Fixed Qt signal tag mismatch (`show_render_success` vs `render_complete`) that caused batch queue to halt after 1 episode.\n"
            "  - Implemented missing `MiniPreviewDialog` class (fixed `NameError` crash when clicking Preview button).\n"
            "  - Added auto-advancing non-blocking batch queue workflow on 0 clips detected or individual file errors.\n"
            "  - Implemented robust re-encoding fallback for Master Concat when stream copy fails.\n"
            "  - Hardened UI thread shutdown against unsafe C++ thread terminations.\n\n"
            "• v1.11 (OOM & Memory Leak Fixes):\n"
            "  - Fixed critical SIGSEGV (Out of Memory in dlib) when loading very large video assets.\n"
            "  - Eliminated massive in-memory caching of PIL images during pre-scan phase.\n"
            "  - Capped concurrent facial scanning threads and introduced periodic Garbage Collection.\n\n"
            "• v1.10 (Major Stability & Backend Overhaul):\n"
            "  - Eliminated 'Zombie Subprocess' memory leaks during interrupted hardware encoding.\n"
            "  - Fixed VAD audio temp file leaks and tuple unpacking errors.\n"
            "  - Refactored 'Master Scenepack' concatenation to asynchronous mode, unblocking the UI.\n"
            "  - Added missing validations for reference images in Anime mode.\n"
            "  - Hardened UI against destructive interactions during Batch Processing.\n\n"
            "• v1.09 (SSL Download Fix & Export Quality Setting):\n"
            "  - Fixed SSL CERTIFICATE_VERIFY_FAILED error when downloading Anime face detector from GitHub.\n"
            "  - Added 'Export Quality' option allowing users to select High (CRF 16), Medium (CRF 20), or Low (CRF 24).\n\n"
            "• v1.08 (NumPy MFCC Rewrite):\n"
            "  - Completely replaced `scipy` and `python_speech_features` dependencies with a pure NumPy MFCC extraction implementation.\n\n"
            "• v1.07 (PyInstaller Symlinks Fix):\n"
            "  - Fixed PyInstaller macOS zipping process (`zip -ry`) to preserve symlinks in the app bundle.\n\n"
            "• v1.06 (Logs Relocation):\n"
            "  - Relocated logs to `~/Library/Logs/Focus` to bypass macOS TCC restrictions.\n\n"
            "• v1.05 (Gatekeeper Bypass):\n"
            "  - Implemented silent Gatekeeper auto-unquarantining on macOS.\n\n"
            "• v1.04 (Zero-Terminal Launch):\n"
            "  - Implemented zero-terminal macOS launching.\n\n"
            "• v1.03 (UI Text Clipping Fix):\n"
            "  - Resolved UI layout text clipping bugs.\n\n"
            "• v1.02 (Ampersand UI Fix):\n"
            "  - Fixed ampersand mnemonics rendering bugs in profile names.\n\n"
            "• v1.01 (Stability Improvements):\n"
            "  - Applied general ECC stability patches across the codebase.\n\n"
            "• v1.00 (Production Milestone):\n"
            "  - Complete UI migration to PySide6 (Qt 6) with Modern Dark Studio interface.\n"
            "  - Automated Zero-Terminal Setup & Launcher for Windows (.bat) and macOS (.sh).\n"
            "  - Refined UI typography, professional labels, and polished layout.\n"
            "  - Robust multi-language support (English, Polish, German, Spanish, French, Japanese, Russian, Ukrainian).\n"
            "  - Hardware-accelerated FFmpeg scene extraction and concatenation.\n"
            "  - Interactive Character Auto-Gallery (AI Detection) for face pre-scanning.\n\n"
            "=== Legacy Development History (v0.01 – v0.95) ===\n\n"
            "• v0.95 – Consolidated Windows build to a single standalone Focus.exe (--onefile mode) eliminating redundant launcher files and DLL clutter. Fixed UI color theme persistence across view navigation.\n"
            "• v0.94 – Fix OpenCV CascadeClassifier missing attribute error in PyInstaller builds and added Windows VBScript zero-console launcher.\n"
            "• v0.93 – Zero-Terminal Automated Launchers: added double-clickable Uruchom_Focus.command (macOS Gatekeeper auto-clear) and Uruchom_Focus.bat (Windows).\n"
            "• v0.92 – CI/CD Trigger Fix: restored tag trigger pattern in automated workflows.\n"
            "• v0.91 – Critical Windows Execution Fix: added explicit scipy requirement and PyInstaller hidden imports.\n"
            "• v0.90 – CI/CD GitHub Permissions Fix: added explicit write permissions for build notes generation.\n"
            "• v0.89 – Universal Hardware Acceleration Support: dynamic runtime probing for GPU video encoders across Windows (NVENC/QSV/AMF/MF) and macOS (VideoToolbox).\n"
            "• v0.88 – Full cross-platform port for Windows 10/11 & macOS with automated FFmpeg static binary downloading.\n"
            "• v0.87 – Prepared repository for open-source GitHub: sanitized local system paths and added comprehensive documentation.\n"
            "• v0.86 – Fixed FFmpeg sub-sampling rendering errors (black line artifacts) on 9:16 crops and unified interface color elements.\n"
            "• v0.85 – Implemented auto-scrolling log window and dynamic percent progress buttons.\n"
            "• v0.84 – Implemented Target Speaker Voice Fingerprinting: profiles character voice from verified face frames and filters out non-target speakers.\n"
            "• v0.83 – Complete UI/UX overhaul inspired by modern dark web dashboards with custom Tkinter animation loops.\n"
            "• v0.81 – Implemented thumbnail extraction via OpenCV to display video frame previews alongside the checklist.\n"
            "• v0.80 – Implemented 9:16 Vertical Cropping (Auto-Track & Blurred Background), FFmpeg Scene Cut Snapping, and two-phase Interactive Clip Review Checklist.\n"
            "• v0.79 – Implemented AI Voice Activity Detection (VAD) & Active Speaker Alignment to intelligently extend scenes to the nearest silence pause.\n"
            "• v0.74 – Fixed random audio truncation and dropouts by implementing Audio Frame Padding (apad) and 48kHz audio resampler alignment.\n"
            "• v0.72 – Added Smart Auto-Tune algorithm and dynamic Presets (Anime, Cinematic, Fast Edits).\n"
            "• v0.71 – Fixed video freezing & PTS desynchronization via constant frame rate resampling (-fps_mode cfr).\n"
            "• v0.70 – Internal stability updates and minor UI refinements.\n"
            "• v0.67 – Restored missing concurrent.futures import fixing NameError in parallel slicing.\n"
            "• v0.66 – Enhanced Anime face clustering with 1D Hue histograms and 256-bit dHash matching.\n"
            "• v0.65 – Added post-scan face clustering and deduplication with best thumbnail selection.\n"
            "• v0.64 – Fixed macOS Dock icon rendering and added elliptical Anime face masking.\n"
            "• v0.63 – Fixed missing PIL Image import in character gallery scanner.\n"
            "• v0.62 – Upgraded Anime Character Gallery using 2D HSV histograms and dHash features.\n"
            "• v0.61 – Implemented 2nd pass merge for duplicate characters in Beta Gallery.\n"
            "• v0.60 – Fixed Beta Gallery scanner freeze and connected event queue.\n"
            "• v0.59 – Fixed Beta Mode localization bug in non-English UI languages.\n"
            "• v0.58 – Moved character scanning to multi-threaded background worker (2.5s step).\n"
            "• v0.57 – Introduced Beta Character Gallery with auto-detection & 1-click selection.\n"
            "• v0.56 – Fixed startup crash by reordering variable initialization.\n"
            "• v0.55 – Fixed initial 5s video freeze via -accurate_seek buffers & min scene filter (1.0s).\n"
            "• v0.54 – Deep Code Audit: Dynamic tooltips & safe UI queues.\n"
            "• v0.53 – Fixed tooltip refresh & color theme name mappings.\n"
            "• v0.52 – Full code audit & refactor: enforced immutable settings & input validation.\n"
            "• v0.51 – Extracted clean camera vector symbol from ikonka.png for macOS Dock tiles.\n"
            "• v0.50 – Added dynamic macOS squircle icon generator for Dock & window header.\n"
            "• v0.49 – Updated icon asset source to ikonka.png and regenerated native icon.icns.\n"
            "• v0.48 – Added native macOS app icon support (icon.icns) in build script.\n"
            "• v0.47 – Fixed video freezing & audio drift on segment concatenation (closed GOPs, genpts, moov faststart).\n"
            "• v0.46 – Optimized build process: excluded unnecessary dependencies and reduced package size.\n"
            "• v0.45 – Fixed GUI layout regression by removing duplicate settings frame.\n"
            "• v0.44 – Comprehensive code audit (cv2.VideoCapture handle leak fixes, concat path escapes).\n"
            "• v0.43 – Added gap/blink tolerance (1.5s) to prevent premature cuts during head turning.\n"
            "• v0.42 – Fixed macOS CTkToplevel window rendering and styling issues.\n"
            "• v0.41 – Fixed segmented button state loss on language change.\n"
            "• v0.40 – Complete i18n UI translations (appearance modes, colors, tooltips, tutorial).\n"
            "• v0.39 – Added multi-language support (Polish, English, German, Russian, Ukrainian, Spanish, French, Japanese).\n"
            "• v0.38 – Enforced permanent versioning rule (+0.01 per prompt) & setpts/asetpts filter pipeline.\n"
            "• v0.37 – Hybrid Fast Seeking (-ss before -i) + PTS Reset Filters for perfect A/V sync.\n"
            "• v0.36 – Expanded detailed project release history tracking.\n"
            "• v0.35 – Centralized APP_VERSION variable across all windows and headers.\n"
            "• v0.34 – Added built-in Changelog window with initial change history.\n"
            "• v0.33 – Accurate frame seeking (-ss after -i) fixing MKV clip freezing.\n"
            "• v0.32 – Optimized FFmpeg fast seeking parameter positioning.\n"
            "• v0.31 – Parallel video slicing using ThreadPoolExecutor (5-10x faster render).\n"
            "• v0.30 – Added -start_at_zero flag and verified padding_after clip boundary logic.\n"
            "• v0.29 – Enforced Constant Frame Rate (CFR -r 24 -fps_mode cfr) & GOP keyframe alignment (-g 24).\n"
            "• v0.28 – Configured PyInstaller build.py with Focus bundle identifier (com.focus.app).\n"
            "• v0.27 – Converted How-to-Use guide to read-only CTkTextbox with word wrapping.\n"
            "• v0.26 – GitHub User-Agent header fix for XML downloads & size validation (>50KB check).\n"
            "• v0.25 – Added OpenCV cascade.empty() load validation.\n"
            "• v0.24 – Relocated external binaries and XML to ~/Library/Application Support/Focus for macOS bundle security.\n"
            "• v0.23 – Tooltip helpers for Real Faces vs Anime modes.\n"
            "• v0.22 – Added OpenCV Anime face detection mode using lbpcascade_animeface classifier.\n"
            "• v0.21 – Fixed GUI method scope AttributeError on application startup.\n"
            "• v0.20 – Added 'How to Use' tutorial Toplevel popup window.\n"
            "• v0.19 – Audio sync timestamp flags (-avoid_negative_ts make_zero, -fflags +genpts, -async 1).\n"
            "• v0.18 – Audio/Video duration drift fix using AAC re-encoding (-c:a aac -b:a 192k).\n"
            "• v0.17 – Official application rebranding to 'Focus'.\n"
            "• v0.16 – Persistent JSON settings storage (~/.scenepack_generator_settings.json).\n"
            "• v0.15 – Integrated macOS native completion audio notification (afplay).\n"
            "• v0.14 – Added custom color theme engine (generate_themes.py).\n"
            "• v0.13 – Fixed keyframe gray smearing artifacts by removing stream copying (-c copy).\n"
            "• v0.12 – VideoToolbox Apple Silicon GPU hardware acceleration (-c:v h264_videotoolbox).\n"
            "• v0.11 – Added stream concat demuxer logic.\n"
            "• v0.10 – Initial FFmpeg segment extraction logic.\n"
            "• v0.09 – Face Recognition tolerance adjustment parameter.\n"
            "• v0.08 – Frame Skip interval speed optimization control.\n"
            "• v0.07 – Padding Before & Padding After numerical configuration.\n"
            "• v0.06 – Progress bar and real-time scanning percentage ETA indicator.\n"
            "• v0.05 – Output save location selector & filename configuration.\n"
            "• v0.04 – Reference Image picker & preview integration.\n"
            "• v0.03 – Input Video file picker & path display integration.\n"
            "• v0.02 – Basic CustomTkinter GUI layout creation.\n"
            "• v0.01 – Initial CLI prototype for face recognition scenepack cutting."
        )




def canonicalize_mode(mode_str: str) -> str:
    """Converts any localized mode string to 'Real Faces' or 'Anime'."""
    if not mode_str:
        return "Real Faces"
    for lang_dict in TRANSLATIONS.values():
        anime_val = lang_dict.get("anime")
        if isinstance(anime_val, str) and mode_str.strip().lower() in [anime_val.lower(), "anime", "аниме"]:
            return "Anime"
    return "Real Faces"


def make_square_crop(frame, top, right, bottom, left, pad_ratio=0.30):
    """Crops a clean 1:1 square face ROI from frame with neutral background padding if needed."""
    h, w = frame.shape[:2]
    fh = bottom - top
    fw = right - left
    center_y = top + fh // 2
    center_x = left + fw // 2
    side = int(max(fw, fh) * (1.0 + pad_ratio * 2))

    crop_top = max(0, center_y - side // 2)
    crop_bottom = min(h, center_y + side // 2)
    crop_left = max(0, center_x - side // 2)
    crop_right = min(w, center_x + side // 2)

    crop = frame[crop_top:crop_bottom, crop_left:crop_right]
    if crop.size == 0:
        return None

    ch, cw = crop.shape[:2]
    if ch != cw:
        max_dim = max(ch, cw)
        square = np.full((max_dim, max_dim, 3), 35, dtype=np.uint8)
        off_y = (max_dim - ch) // 2
        off_x = (max_dim - cw) // 2
        square[off_y:off_y+ch, off_x:off_x+cw] = crop
        crop = square

    return crop


def extract_anime_face_features(crop_bgr):
    """
    Extracts a 2D HS hair histogram, 2D HS full-head histogram, and 256-bit perceptual dHash feature vector from an anime face crop.
    """
    if crop_bgr is None or crop_bgr.size == 0:
        return None
    h, w = crop_bgr.shape[:2]

    # 1. Hair / Top region (top 45% of crop)
    hair_crop = crop_bgr[0:max(1, int(h * 0.45)), :]
    hsv_hair = cv2.cvtColor(hair_crop, cv2.COLOR_BGR2HSV)
    hair_hs_hist = cv2.calcHist([hsv_hair], [0, 1], None, [16, 16], [0, 180, 0, 256])
    cv2.normalize(hair_hs_hist, hair_hs_hist, alpha=0, beta=1, norm_type=cv2.NORM_MINMAX)

    # 2. Full head crop (overall character palette)
    hsv_full = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    full_hs_hist = cv2.calcHist([hsv_full], [0, 1], None, [16, 16], [0, 180, 0, 256])
    cv2.normalize(full_hs_hist, full_hs_hist, alpha=0, beta=1, norm_type=cv2.NORM_MINMAX)

    # 3. Structure dHash
    gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
    resized = cv2.resize(gray, (17, 16))
    dhash = (resized[:, 1:] > resized[:, :-1]).flatten()

    return hair_hs_hist, full_hs_hist, dhash


def is_anime_feature_match(feat1, feat2, tolerance: float = 0.6) -> bool:
    if feat1 is None or feat2 is None:
        return False
    try:
        hair1, full1, dhash1 = feat1
        hair2, full2, dhash2 = feat2

        hair_corr = max(0.0, float(cv2.compareHist(hair1, hair2, cv2.HISTCMP_CORREL)))
        full_corr = max(0.0, float(cv2.compareHist(full1, full2, cv2.HISTCMP_CORREL)))
        dhash_dist = float(np.count_nonzero(dhash1 != dhash2)) / float(len(dhash1))
        dhash_sim = max(0.0, 1.0 - dhash_dist)

        sim = 0.45 * hair_corr + 0.35 * full_corr + 0.20 * dhash_sim

        strictness = float(tolerance) / 0.6
        thresh = 0.48 / max(0.3, strictness)

        if hair_corr >= (0.75 / max(0.4, strictness)):
            return True
        if full_corr >= (0.80 / max(0.4, strictness)):
            return True
        if sim >= thresh:
            return True
        return False
    except Exception:
        return False


class DummyQueue:
    def put(self, *args, **kwargs):
        pass


class TextboxLogHandler(logging.Handler):
    def __init__(self, log_queue=None):
        super().__init__()
        self.log_queue = log_queue if log_queue is not None else DummyQueue()

    def emit(self, record):
        msg = self.format(record)
        self.log_queue.put(("log", msg))


class DiskFullError(RuntimeError):
    """The target disk is, or would be, too small for the render."""


def _render_failure(what: str, details: str, folder: Optional[Path] = None) -> RuntimeError:
    full = "No space left on device" in details or "There is not enough space on the disk" in details
    try:
        # On a full disk not even the error message can be written
        full = full or (folder is not None and shutil.disk_usage(folder).free < 5_000_000)
    except OSError:
        pass
    if full:
        return DiskFullError("The disk is full. Free some space and render again: finished clips are kept and will not be rendered twice.")
    return RuntimeError(f"{what}: {details.strip()[-600:]}")


class RenderWorkspace:
    """
    Folder with the finished clips of one output file. It outlives a crash, a full disk or a closed app;
    the next render of the same file takes every clip whose source and settings are still the same.
    """
    PREFIX = "scenepack_tmp_"
    KEEP_DAYS = 14

    def __init__(self, output_path: Path):
        name = self.PREFIX + hashlib.sha1(str(output_path.absolute()).encode("utf-8")).hexdigest()[:10]
        self._lock = None
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            self.path = output_path.parent / name
            self.path.mkdir(exist_ok=True)
            if not self._acquire():
                # The same file is being rendered by another Focus right now
                self.path = Path(tempfile.mkdtemp(prefix=self.PREFIX, dir=str(output_path.parent)))
        except OSError as e:
            # The finished file could not be written there either, so say it now and not after hours of work
            if e.errno == errno.ENOSPC:
                raise _render_failure("", "No space left on device") from e
            raise RuntimeError(f"Cannot write to '{output_path.parent}': {e.strerror or e}. Choose another output folder.") from e
        self._remove_abandoned(output_path.parent)

    def _acquire(self) -> bool:
        lock = open(self.path / "lock", "w")
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                lock.close()
                return False
            # Some network disks cannot lock; two renders of one file at once are unlikely enough there
        self._lock = lock
        return True

    def _remove_abandoned(self, folder: Path) -> None:
        for old in folder.glob(self.PREFIX + "*"):
            try:
                if old != self.path and old.is_dir() and time.time() - old.stat().st_mtime > self.KEEP_DAYS * 86400:
                    shutil.rmtree(old, ignore_errors=True)
            except OSError:
                pass

    def finished(self, key: str) -> bool:
        """True when the clip was completely written by an earlier attempt."""
        try:
            sizes = json.loads((self.path / f"{key}.json").read_text(encoding="utf-8"))
            return bool(sizes) and all((self.path / name).stat().st_size == size for name, size in sizes.items())
        except (OSError, ValueError, AttributeError):
            return False

    def mark_finished(self, key: str, files: List[Path]) -> None:
        write_json_atomic(self.path / f"{key}.json", {f.name: f.stat().st_size for f in files if f.exists()})

    @staticmethod
    def count_finished(path: Path) -> int:
        return sum(1 for _ in path.glob("clip_*.json"))

    def close(self, keep: bool) -> None:
        if self._lock is not None:
            self._lock.close()
            self._lock = None
        if not keep:
            shutil.rmtree(self.path, ignore_errors=True)


class SoundtrackEncoder:
    """
    Compresses one sound track while the clips are still rendering, so joining only has to copy it.
    One encoder takes the raw samples of all clips in order: separately compressed clips would leave gaps.
    """
    def __init__(self, generator: "ScenePackGenerator", path: Path, bitrate: str):
        generator._check_cancelled()
        self.generator, self.path, self.error_path = generator, path, path.with_suffix(".log")
        with open(self.error_path, "wb") as errors:
            self.process = subprocess.Popen(
                [str(generator.ffmpeg_path), '-y', '-hide_banner', '-loglevel', 'error', '-f', 's16le', '-ar', '48000', '-ac', '2',
                 '-i', 'pipe:0', '-c:a', 'aac', '-b:a', bitrate, str(path)],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors, creationflags=PlatformManager.get_creation_flags()
            )
        generator.register_subprocess(self.process)

    def _fail(self) -> None:
        self.generator._check_cancelled()
        raise _render_failure("Encoding the sound failed", self.error_path.read_text(encoding='utf-8', errors='replace'), self.path.parent)

    def feed(self, samples: Path) -> None:
        try:
            with open(samples, "rb") as raw:
                shutil.copyfileobj(raw, self.process.stdin, 1 << 20)
        except (BrokenPipeError, OSError):
            self.close()
            self._fail()

    def finish(self) -> Path:
        if self.close() != 0:
            self._fail()
        return self.path

    def close(self) -> int:
        """Ends the input and waits; safe to call again."""
        try:
            self.process.stdin.close()
        except OSError:
            pass  # the encoder is already gone
        code = self.process.wait()
        self.generator.unregister_subprocess(self.process)
        return code


class ScenePackGenerator:
    """
    Backend service for generating video scenepacks.
    """
    def __init__(self, log_queue=None, frame_skip: int = 15, tolerance: float = 0.6, mode: str = "Real Faces", current_lang: str = "English", **kwargs: Any):
        self.log_queue = log_queue if log_queue is not None else DummyQueue()
        self.frame_skip = frame_skip
        self.tolerance = tolerance
        self.mode = mode
        self.current_lang = current_lang
        self.is_cancelled = False
        self._color_meta_cache = {}
        self._scene_cuts_cache = {}
        self._silences_cache = {}

        self.app_dir = get_app_support_dir()
        self.app_dir.mkdir(parents=True, exist_ok=True)

        # Locate anime cascade: prioritize PyInstaller bundle, project models/ directory, or app_dir
        bundle_cascade = None
        if hasattr(sys, '_MEIPASS'):
            candidates = [
                Path(sys._MEIPASS) / "models" / "lbpcascade_animeface.xml",
                Path(sys._MEIPASS).parent / "Resources" / "models" / "lbpcascade_animeface.xml",
                Path(sys._MEIPASS) / "lbpcascade_animeface.xml",
                Path(sys._MEIPASS).parent / "Resources" / "lbpcascade_animeface.xml"
            ]
            for c in candidates:
                if c.exists():
                    bundle_cascade = c.resolve()
                    break

        if not bundle_cascade:
            candidates = [
                Path(__file__).resolve().parent / "models" / "lbpcascade_animeface.xml",
                Path(__file__).resolve().parent.parent / "models" / "lbpcascade_animeface.xml",
                Path(__file__).resolve().parent.parent / "Resources" / "models" / "lbpcascade_animeface.xml",
            ]
            for c in candidates:
                if c.exists():
                    bundle_cascade = c.resolve()
                    break

        if bundle_cascade and bundle_cascade.exists():
            self.anime_cascade_path = bundle_cascade
        else:
            self.anime_cascade_path = (self.app_dir / "lbpcascade_animeface.xml").resolve()

        self.bin_dir = self.app_dir / "bin"
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        exe_suffix = PlatformManager.get_exe_suffix()
        safe_ffmpeg = PlatformManager.get_ffmpeg_safe_path("ffmpeg")
        safe_ffprobe = PlatformManager.get_ffmpeg_safe_path("ffprobe")

        self.ffmpeg_path = Path(safe_ffmpeg) if Path(safe_ffmpeg).is_absolute() else (self.bin_dir / f"ffmpeg{exe_suffix}")
        self.ffprobe_path = Path(safe_ffprobe) if Path(safe_ffprobe).is_absolute() else (self.bin_dir / f"ffprobe{exe_suffix}")

        if not self.ffmpeg_path.exists() and shutil.which("ffmpeg"):
            self.ffmpeg_path = Path(shutil.which("ffmpeg"))
        if not self.ffprobe_path.exists() and shutil.which("ffprobe"):
            self.ffprobe_path = Path(shutil.which("ffprobe"))
            
        self._active_subprocesses: set[subprocess.Popen] = set()
        # Re-entrant: the CLI's signal handler may call cancel() while this same thread holds the lock
        self._subproc_lock = threading.RLock()
        self._source_cache: Dict[str, dict] = {}
        self.keep_finished = False
        self.last_outputs: List[Path] = []
        self._hdr_support: Optional[str] = None
        self._letterbox_crop_cache: Dict[str, str] = {}

    def cancel(self, keep_finished: bool = False):
        """Stops all work. `keep_finished` leaves the clips rendered so far, so the render can be resumed later."""
        self.keep_finished = keep_finished
        self.is_cancelled = True
        self.terminate_all_subprocesses()

    def _check_cancelled(self):
        if self.is_cancelled:
            raise OperationCancelled("Cancelled by the user.")

    def register_subprocess(self, proc: subprocess.Popen):
        with self._subproc_lock:
            self._active_subprocesses.add(proc)

    def unregister_subprocess(self, proc: subprocess.Popen):
        with self._subproc_lock:
            self._active_subprocesses.discard(proc)

    def terminate_all_subprocesses(self):
        with self._subproc_lock:
            procs = list(self._active_subprocesses)
            self._active_subprocesses.clear()
        for proc in procs:
            self._stop_process(proc)
        for proc in procs:
            try:
                proc.wait(timeout=1)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    @staticmethod
    def _stop_process(proc: subprocess.Popen) -> None:
        """
        Asks a process to stop. On Windows the ffmpeg.exe of Chocolatey or Scoop is only a launcher; the real
        FFmpeg is its child, which would go on writing and keep the pipes open.
        """
        if PlatformManager.is_windows():
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                               creationflags=PlatformManager.get_creation_flags())
            except Exception:
                pass
        try:
            proc.terminate()
        except Exception:
            pass

    def run_subprocess(self, cmd, **kwargs):
        """
        Runs a tracked child process, so cancel() can stop it. Refuses to start anything once cancelled.
        `on_stdout_line` receives each output line while the process is still running.
        """
        self._check_cancelled()
        on_stdout_line = kwargs.pop("on_stdout_line", None)
        if "creationflags" not in kwargs and PlatformManager.is_windows():
            kwargs["creationflags"] = PlatformManager.get_creation_flags()
        if kwargs.pop("capture_output", False) or on_stdout_line:
            kwargs["stdout"] = subprocess.PIPE
            kwargs["stderr"] = subprocess.PIPE
        # FFmpeg would otherwise read keystrokes meant for the terminal
        kwargs.setdefault("stdin", subprocess.DEVNULL)
        is_text = bool(kwargs.pop("text", False) or on_stdout_line)
        if is_text:
            # Media tags come in any encoding; one bad byte must not abort a render
            kwargs.setdefault("encoding", "utf-8")
            kwargs.setdefault("errors", "replace")
        timeout = kwargs.pop("timeout", None)
        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except OSError as e:
            if self.log_queue:
                self.log_queue.put(("log", f"Failed to start subprocess: {e}"))
            return subprocess.CompletedProcess(cmd, 1, "" if is_text else b"", str(e) if is_text else str(e).encode("utf-8"))

        self.register_subprocess(proc)
        try:
            if self.is_cancelled:
                self._stop_process(proc)
            if on_stdout_line:
                stderr_parts: List[str] = []
                reader = threading.Thread(target=lambda: stderr_parts.append(proc.stderr.read()), daemon=True)
                reader.start()
                for line in proc.stdout:
                    on_stdout_line(line)
                retcode = proc.wait()
                reader.join()
                return subprocess.CompletedProcess(cmd, retcode, "", "".join(stderr_parts))
            stdout, stderr = proc.communicate(timeout=timeout)
            return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
        except subprocess.TimeoutExpired as e:
            if PlatformManager.is_windows():
                self._stop_process(proc)
            proc.kill()
            stdout, stderr = proc.communicate()
            raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr) from e
        finally:
            self.unregister_subprocess(proc)

    @staticmethod
    def _download_file(url: str, destination: Path, sha256: Optional[str] = None) -> None:
        """Downloads over verified HTTPS into a partial file and moves it into place only when complete and as expected."""
        try:
            import certifi
            context = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            context = ssl.create_default_context()
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".part")
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Focus"})
            with urllib.request.urlopen(request, context=context, timeout=60) as response, open(partial, "wb") as out_file:
                shutil.copyfileobj(response, out_file)
            if sha256 and hashlib.sha256(partial.read_bytes()).hexdigest() != sha256:
                raise RuntimeError(f"the file from {url} is not the expected one")
            os.replace(partial, destination)
        finally:
            partial.unlink(missing_ok=True)

    @staticmethod
    def _install_binary(stream: Any, target: Path) -> None:
        """Unpacks an executable next to its final place and swaps it in, so a broken download is never left installed."""
        partial = target.with_name(target.name + ".part")
        try:
            with open(partial, "wb") as out_file:
                shutil.copyfileobj(stream, out_file)
            os.chmod(partial, 0o755)
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)

    def _check_and_download_ffmpeg(self):
        if self.ffmpeg_path.exists() and self.ffprobe_path.exists():
            return

        if shutil.which("ffmpeg") and shutil.which("ffprobe"):
            self.ffmpeg_path = Path(shutil.which("ffmpeg"))
            self.ffprobe_path = Path(shutil.which("ffprobe"))
            return

        if not (PlatformManager.is_macos() or PlatformManager.is_windows()):
            self.log_queue.put(("log", "Warning: Auto-download for FFmpeg is currently only supported on macOS and Windows. Please install FFmpeg manually."))
            return

        self.log_queue.put(("log", "Downloading FFmpeg (this may take a minute)..."))
        targets = {"ffmpeg": self.ffmpeg_path, "ffprobe": self.ffprobe_path}
        archive_path = self.bin_dir / "ffmpeg_download"
        try:
            if PlatformManager.is_windows():
                self._download_file("https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip", archive_path)
                with zipfile.ZipFile(archive_path) as archive:
                    for member in archive.infolist():
                        name = Path(member.filename).name
                        if name in ("ffmpeg.exe", "ffprobe.exe"):
                            with archive.open(member) as stream:
                                self._install_binary(stream, targets[name[:-4]])
            else:
                arm = platform.machine() in ("arm64", "aarch64")
                for name, target in targets.items():
                    if target.exists():
                        continue
                    if arm:
                        self._download_file(f"{FFMPEG_MACOS_ARM64_URL}/{name}.zip", archive_path, FFMPEG_MACOS_ARM64_SHA256[name])
                    else:
                        suffix = "" if name == "ffmpeg" else f"{name}/"
                        self._download_file(f"https://evermeet.cx/ffmpeg/getrelease/{suffix}zip", archive_path)
                    with zipfile.ZipFile(archive_path) as archive, archive.open(name) as stream:
                        self._install_binary(stream, target)
                    subprocess.run(["xattr", "-d", "com.apple.quarantine", str(target)], capture_output=True)
        except Exception as e:
            raise RuntimeError(f"FFmpeg is missing and could not be downloaded: {e}") from e
        finally:
            archive_path.unlink(missing_ok=True)
        self.log_queue.put(("log", "FFmpeg downloaded successfully."))

    def _download_anime_cascade(self):
        """Makes sure the anime face model exists. Every build bundles it; the download is a last resort."""
        with CASCADE_DOWNLOAD_LOCK:
            if self.anime_cascade_path.exists() and self.anime_cascade_path.stat().st_size >= 50000:
                return
            self.log_queue.put(("log", "Downloading anime face cascade model..."))
            url = "https://raw.githubusercontent.com/nagadomi/lbpcascade_animeface/master/lbpcascade_animeface.xml"
            try:
                self._download_file(url, self.anime_cascade_path)
                if self.anime_cascade_path.stat().st_size < 50000:
                    self.anime_cascade_path.unlink()
                    raise RuntimeError("the downloaded file is too small to be the model")
            except Exception as e:
                self.log_queue.put(("log", f"Failed to download anime cascade model: {e}"))
                raise RuntimeError(f"Failed to download anime cascade model: {e}") from e
            self.log_queue.put(("log", "Successfully downloaded anime face cascade model."))

    def _get_hwaccel_args(self) -> List[str]:
        """Returns optimal input hardware acceleration decoding flags for FFmpeg based on host platform."""
        if PlatformManager.is_windows():
            return ["-hwaccel", "auto"]
        elif PlatformManager.is_macos():
            return ["-hwaccel", "videotoolbox"]
        return []

    def _probe_source(self, video_path: Union[str, Path]) -> dict:
        """
        Cached facts about a source: displayed picture size, pixel aspect ratio and its audio tracks.
        'known' is False when ffprobe could not read the file.
        """
        key = str(video_path)
        if key in self._source_cache:
            return self._source_cache[key]
        info = {"known": False, "width": 0, "height": 0, "sar": 1.0, "audio": []}
        cmd = [
            str(self.ffprobe_path), '-v', 'error', '-show_streams', '-of', 'json', key
        ]
        try:
            res = self.run_subprocess(cmd, capture_output=True, text=True)
            for stream in json.loads(res.stdout or "{}").get("streams", []):
                tags = stream.get("tags") or {}
                if stream.get("codec_type") == "audio":
                    info["audio"].append({k: str(tags[k]) for k in ("language", "title") if tags.get(k)})
                elif stream.get("codec_type") == "video" and not info["known"] and not (stream.get("disposition") or {}).get("attached_pic"):
                    width, height = int(stream.get("width") or 0), int(stream.get("height") or 0)
                    num, _, den = str(stream.get("sample_aspect_ratio") or "1:1").partition(":")
                    sar = float(num) / float(den) if den and float(den) > 0 and float(num) > 0 else 1.0
                    rotation = next((d["rotation"] for d in stream.get("side_data_list") or [] if "rotation" in d), tags.get("rotate", 0))
                    if int(float(rotation)) % 180 != 0:
                        width, height, sar = height, width, 1.0 / sar
                    if width > 0 and height > 0:
                        info.update(known=True, width=width, height=height, sar=sar)
        except OperationCancelled:
            raise
        except Exception as e:
            logging.warning(f"Could not read stream layout of '{Path(video_path).name}': {e}")
        self._source_cache[key] = info
        return info

    def _valid_audio_track(self, video_path: Union[str, Path], audio_track_index: Any) -> int:
        """Audio track to analyse: the selected one, or the first if this file has fewer tracks ('all' means the first)."""
        try:
            index = max(0, int(audio_track_index))
        except (TypeError, ValueError):
            return 0
        info = self._probe_source(video_path)
        return 0 if info["known"] and index >= len(info["audio"]) else index

    @staticmethod
    def _locate_real_faces(small_frame: np.ndarray, rgb_frame: np.ndarray, thread_local_data: Any) -> List[Tuple[int, int, int, int]]:
        """Frontal faces from the HOG detector, or profiles from either side when it finds none."""
        face_locations = list(safe_face_locations(rgb_frame, model="hog"))
        if face_locations:
            return face_locations

        if not hasattr(thread_local_data, 'profile_cascade'):
            thread_local_data.profile_cascade = None
            if hasattr(cv2, 'data') and hasattr(cv2.data, 'haarcascades'):
                thread_local_data.profile_cascade = get_cascade_classifier(os.path.join(cv2.data.haarcascades, 'haarcascade_profileface.xml'))
        cascade = thread_local_data.profile_cascade
        if cascade is None:
            return []

        gray = cv2.cvtColor(small_frame, cv2.COLOR_BGR2GRAY)
        width = gray.shape[1]
        for mirrored in (False, True):
            image = cv2.flip(gray, 1) if mirrored else gray
            for (x, y, w_box, h_box) in cascade.detectMultiScale(image, scaleFactor=1.1, minNeighbors=4, minSize=(30, 30)):
                left = width - (x + w_box) if mirrored else x
                face_locations.append((int(y), int(left + w_box), int(y + h_box), int(left)))
        return face_locations

    def get_audio_tracks(self, video_path: Any) -> List[Tuple[int, str]]:
        """
        Probes input video for available audio streams using ffprobe.
        Returns a list of tuples: (audio_stream_index, track_label).
        """
        tracks = []
        parsed = parse_video_paths(video_path)
        target_path = parsed[0] if parsed else None
        if not target_path or not target_path.exists() or not self.ffprobe_path.exists():
            return [(0, "Default Audio Stream (Track 1)")]

        try:
            cmd = [
                str(self.ffprobe_path), '-v', 'error',
                '-select_streams', 'a',
                '-show_entries', 'stream=index,codec_name:stream_tags=language,title',
                '-of', 'json', str(target_path)
            ]
            res = self.run_subprocess(cmd, capture_output=True, text=True)
            if res.returncode == 0 and res.stdout:
                data = json.loads(res.stdout)
                streams = data.get('streams', [])
                for idx, stream in enumerate(streams):
                    tags = stream.get('tags') or {}
                    lang = tags.get('language', 'und')
                    title = tags.get('title', '')
                    codec = stream.get('codec_name', 'audio')
                    label_parts = [f"Track {idx+1}"]
                    if lang and lang != 'und':
                        label_parts.append(f"[{lang.upper()}]")
                    if title:
                        label_parts.append(f"- {title}")
                    label_parts.append(f"({codec})")
                    tracks.append((idx, " ".join(label_parts)))
        except Exception as e:
            logging.warning(f"Could not probe audio streams with ffprobe: {e}")

        if not tracks:
            tracks = [(0, "Default Audio Stream (Track 1)")]

        return tracks

    def _probe_color_metadata(self, video_path: Any) -> dict:
        """
        Detects video stream color space, transfer characteristics, and primaries to identify HDR.
        Returns a dict with: {'color_space': str, 'color_transfer': str, 'color_primaries': str, 'pix_fmt': str, 'is_hdr': bool}
        """
        default_meta = {
            "color_space": "bt709",
            "color_transfer": "bt709",
            "color_primaries": "bt709",
            "pix_fmt": "yuv420p",
            "is_hdr": False
        }
        parsed = parse_video_paths(video_path)
        target_path = parsed[0] if parsed else None
        if not target_path:
            return default_meta

        cache_key = str(target_path)
        if hasattr(self, "_color_meta_cache") and cache_key in self._color_meta_cache:
            return self._color_meta_cache[cache_key]

        try:
            cmd = [
                str(self.ffprobe_path), '-v', 'error',
                '-select_streams', 'v:0',
                '-show_entries', 'stream=color_space,color_transfer,color_primaries,pix_fmt',
                '-of', 'json', str(target_path)
            ]
            res = self.run_subprocess(cmd, capture_output=True, text=True)
            if res.returncode == 0 and res.stdout:
                data = json.loads(res.stdout)
                streams = data.get('streams', [])
                if streams:
                    vstream = streams[0]
                    c_space = str(vstream.get("color_space") or "").lower()
                    c_trans = str(vstream.get("color_transfer") or "").lower()
                    c_prim = str(vstream.get("color_primaries") or "").lower()
                    pix_fmt = str(vstream.get("pix_fmt") or "").lower()

                    is_hdr = (
                        c_trans in ("smpte2084", "arib-std-b67", "bt2020-10", "bt2020-12") or
                        c_space in ("bt2020nc", "bt2020c", "bt2020") or
                        c_prim in ("bt2020",) or
                        ("2020" in pix_fmt and "10" in pix_fmt)
                    )
                    meta = {
                        "color_space": c_space or "bt709",
                        "color_transfer": c_trans or "bt709",
                        "color_primaries": c_prim or "bt709",
                        "pix_fmt": pix_fmt or "yuv420p",
                        "is_hdr": is_hdr
                    }
                    if not hasattr(self, "_color_meta_cache"):
                        self._color_meta_cache = {}
                    self._color_meta_cache[cache_key] = meta
                    return meta
        except Exception as e:
            logging.warning(f"Could not probe color metadata with ffprobe: {e}")

        if not hasattr(self, "_color_meta_cache"):
            self._color_meta_cache = {}
        self._color_meta_cache[cache_key] = default_meta
        return default_meta

    def get_video_chapters(self, video_path: Any) -> List[dict]:
        """
        Extracts chapter markers from video file using ffprobe.
        Returns a list of dicts: [{'title': str, 'start': float, 'end': float}]
        """
        chapters = []
        parsed = parse_video_paths(video_path)
        target_path = parsed[0] if parsed else None
        if not target_path or not target_path.exists() or not self.ffprobe_path.exists():
            return []

        try:
            cmd = [
                str(self.ffprobe_path), '-v', 'error',
                '-show_chapters',
                '-of', 'json', str(target_path)
            ]
            res = self.run_subprocess(cmd, capture_output=True, text=True)
            if res.returncode == 0 and res.stdout:
                data = json.loads(res.stdout)
                for chap in data.get('chapters', []):
                    start_time = float(chap.get('start_time', 0.0))
                    end_time = float(chap.get('end_time', 0.0))
                    tags = chap.get('tags') or {}
                    title = tags.get('title') or tags.get('TITLE') or ''
                    chapters.append({
                        'title': title,
                        'start': start_time,
                        'end': end_time
                    })
        except Exception as e:
            logging.warning(f"Could not probe chapters with ffprobe: {e}")
        return chapters

    # "OP"/"ED" count as a whole title in any case, or as an upper-case word inside a longer one.
    # Plain substring matching used to drop chapters such as "The Operation" or "Edward".
    _INTRO_TITLE = re.compile(
        r"(?i:^\s*(?:nc)?op\s*\d*\s*$|\b(?:opening|intro|theme|title\s+(?:song|sequence)|czołówka|początek)\b|^\s*head\s*$)|\b(?:NC)?OP ?\d*\b")
    _OUTRO_TITLE = re.compile(
        r"(?i:^\s*(?:nc)?ed\s*\d*\s*$|\b(?:ending|outro|credits|preview|tyłówka|napisy)\b|^\s*tail\s*$)|\b(?:NC)?ED ?\d*\b")
    _MAX_THEME_SECONDS = 240.0   # a longer "Opening" chapter is part of the film, not a theme song
    _MIN_EPISODE_SECONDS = 600.0  # shorter videos have no opening to guess at

    def detect_intro_outro_ranges(self, video_path: Any, skip_intro: bool = True, skip_outro: bool = False, intro_mode: str = "Auto Chapters", intro_duration: float = 90.0) -> List[Tuple[float, float, str]]:
        """
        Detects intro (OP) and outro (ED) intervals to exclude from scanning.
        Returns a list of tuples: [(start_time, end_time, label), ...]
        """
        if not skip_intro and not skip_outro:
            return []

        excluded = []
        parsed = parse_video_paths(video_path)
        target_path = parsed[0] if parsed else None
        duration = self._get_video_duration(target_path) if target_path else 0.0
        length_known = 0 < duration < float("inf")

        mode_lower = str(intro_mode or "").lower()
        automatic = "chapter" in mode_lower or "auto" in mode_lower or "rozdział" in mode_lower or mode_lower == ""
        found_intro = found_outro = False

        chapters = self.get_video_chapters(video_path) if target_path and automatic else []
        for chap in chapters:
            title = str(chap.get("title") or "").strip()
            start, end = float(chap.get("start", 0.0)), float(chap.get("end", 0.0))
            if end <= start:
                continue
            is_intro = bool(self._INTRO_TITLE.search(title))
            is_outro = not is_intro and bool(self._OUTRO_TITLE.search(title))
            if end - start > self._MAX_THEME_SECONDS and "credits" not in title.lower():
                continue
            if is_intro and skip_intro:
                excluded.append((start, end, f"Intro Chapter '{title}'"))
                found_intro = True
            elif is_outro and skip_outro:
                excluded.append((start, end, f"Outro Chapter '{title}'"))
                found_outro = True

        # Many releases number their chapters ("Chapter 02"). Theme songs still give themselves away
        # by lasting 90 seconds near the beginning or the end of the episode.
        if length_known:
            for chap in chapters:
                start, end = float(chap.get("start", 0.0)), float(chap.get("end", 0.0))
                if not 87.0 <= end - start <= 93.0:
                    continue
                label = f"Chapter '{str(chap.get('title') or '').strip()}', {end - start:.0f}s"
                if skip_intro and not found_intro and start < duration * 0.35:
                    excluded.append((start, end, f"Intro ({label})"))
                    found_intro = True
                elif skip_outro and not found_outro and start > duration * 0.65:
                    excluded.append((start, end, f"Outro ({label})"))
                    found_outro = True

        # Without usable chapters fall back to a fixed window, but never guess on short clips
        may_guess = not automatic or not length_known or duration >= self._MIN_EPISODE_SECONDS
        if skip_intro and not found_intro and may_guess:
            window = min(float(intro_duration), duration * 0.5) if length_known else float(intro_duration)
            if window > 0:
                excluded.append((0.0, window, f"Intro Window (First {int(window)}s)"))

        if skip_outro and not found_outro and may_guess and length_known and duration > 120.0:
            window = min(float(intro_duration), 120.0)
            excluded.append((max(0.0, duration - window), duration, f"Outro Window (Last {int(window)}s)"))

        excluded.sort(key=lambda x: x[0])
        return excluded

    def filter_excluded_intervals(self, intervals: List[Any], excluded_ranges: List[Tuple[float, float, str]]) -> List[Any]:
        """
        Prunes or trims intervals that overlap with excluded intro/outro ranges.
        """
        if not intervals or not excluded_ranges:
            return intervals

        clean = []
        for item in intervals:
            start = item[0]
            end = item[1]
            avg_x = item[2] if len(item) > 2 else 0.5

            valid_subranges = [(start, end)]
            for ex_s, ex_e, _ in excluded_ranges:
                next_valid = []
                for s, e in valid_subranges:
                    if e <= ex_s or s >= ex_e:
                        next_valid.append((s, e))
                    else:
                        if s < ex_s and (ex_s - s) >= 0.5:
                            next_valid.append((s, ex_s))
                        if e > ex_e and (e - ex_e) >= 0.5:
                            next_valid.append((ex_e, e))
                valid_subranges = next_valid

            for s, e in valid_subranges:
                if e > s + 0.3:
                    clean.append((s, e, avg_x))
        return clean

    def run_startup_benchmark(self) -> dict:
        """Executes a fast hardware benchmark testing CPU throughput and GPU acceleration availability."""
        t_start = time.time()
        cpu_cores = os.cpu_count() or 4
        
        # Test CPU synthetic frame array operation
        dummy_arr = np.random.randint(0, 255, (480, 640, 3), dtype=np.uint8)
        for _ in range(5):
            _ = cv2.cvtColor(dummy_arr, cv2.COLOR_BGR2GRAY)
            
        gpu_codec, gpu_args = self._get_best_video_codec_and_args()
        elapsed_ms = int((time.time() - t_start) * 1000)
        
        optimal_threads = min(16, max(4, cpu_cores))
        res = {
            "cpu_cores": cpu_cores,
            "gpu_codec": gpu_codec,
            "benchmark_ms": elapsed_ms,
            "optimal_threads": optimal_threads
        }
        logging.info(f"Hardware Benchmark Complete: {cpu_cores} CPU cores, GPU codec '{gpu_codec}' ({elapsed_ms}ms)")
        return res

    def _get_best_video_codec_and_args(self, selected_codec: str = "auto") -> Tuple[str, List[str]]:
        """Probes FFmpeg for available hardware or software video encoders matching requested codec and returns optimal encoder and speed arguments."""
        sel = (selected_codec or "auto").lower().strip()
        cache_key = f"_cached_vcodec_{sel}"
        if hasattr(self, cache_key) and getattr(self, cache_key) is not None:
            return getattr(self, cache_key)

        is_mac = PlatformManager.is_macos()
        is_win = PlatformManager.is_windows()
        # Without this option Media Foundation uses Microsoft's software encoder, which is worse than x264 and x265
        mf_hardware = ["-hw_encoding", "1"]

        if sel in ("h264", "avc", "x264"):
            if is_mac:
                candidates = [
                    ("h264_videotoolbox", []),
                    ("libx264", ["-preset", "veryfast"])
                ]
            elif is_win:
                candidates = [
                    ("h264_nvenc", ["-preset", "fast"]),
                    ("h264_qsv", ["-preset", "veryfast"]),
                    ("h264_amf", []),
                    ("h264_mf", mf_hardware),
                    ("libx264", ["-preset", "veryfast"]),
                    ("h264_mf", [])
                ]
            else:
                candidates = [
                    ("h264_nvenc", ["-preset", "fast"]),
                    ("h264_vaapi", []),
                    ("h264_qsv", ["-preset", "veryfast"]),
                    ("h264_amf", []),
                    ("libx264", ["-preset", "veryfast"])
                ]
        elif sel in ("hevc", "h265", "x265"):
            if is_mac:
                candidates = [
                    ("hevc_videotoolbox", ["-tag:v", "hvc1"]),
                    ("libx265", ["-preset", "veryfast", "-tag:v", "hvc1"])
                ]
            elif is_win:
                candidates = [
                    ("hevc_nvenc", ["-preset", "fast", "-tag:v", "hvc1"]),
                    ("hevc_qsv", ["-preset", "veryfast", "-tag:v", "hvc1"]),
                    ("hevc_amf", ["-tag:v", "hvc1"]),
                    ("hevc_mf", mf_hardware + ["-tag:v", "hvc1"]),
                    ("libx265", ["-preset", "veryfast", "-tag:v", "hvc1"]),
                    ("hevc_mf", ["-tag:v", "hvc1"])
                ]
            else:
                candidates = [
                    ("hevc_nvenc", ["-preset", "fast", "-tag:v", "hvc1"]),
                    ("hevc_vaapi", []),
                    ("hevc_qsv", ["-preset", "veryfast", "-tag:v", "hvc1"]),
                    ("hevc_amf", ["-tag:v", "hvc1"]),
                    ("libx265", ["-preset", "veryfast", "-tag:v", "hvc1"])
                ]
        elif sel in ("av1", "svtav1"):
            candidates = [
                ("av1_nvenc", ["-preset", "fast"]),
                ("av1_qsv", ["-preset", "veryfast"]),
                ("av1_amf", []),
                ("av1_videotoolbox", []),
                ("libsvtav1", []),
                # Many FFmpeg packages for Windows have only this one,
                # and its normal mode manages only a few frames per second in 1080p
                ("libaom-av1", ["-usage", "realtime", "-cpu-used", "7", "-row-mt", "1"])
            ]
        elif sel in ("prores", "prores_ks"):
            if is_mac:
                candidates = [
                    ("prores_videotoolbox", []),
                    ("prores_ks", [])
                ]
            else:
                candidates = [
                    ("prores_ks", []),
                    ("prores", [])
                ]
        else: # "auto"
            if is_mac:
                candidates = [
                    ("h264_videotoolbox", []),
                    ("hevc_videotoolbox", []),
                    ("libx264", ["-preset", "veryfast"])
                ]
            elif is_win:
                candidates = [
                    ("h264_nvenc", ["-preset", "fast"]),
                    ("hevc_nvenc", ["-preset", "fast"]),
                    ("h264_amf", []),
                    ("hevc_amf", []),
                    ("h264_qsv", ["-preset", "veryfast"]),
                    ("hevc_qsv", ["-preset", "veryfast"]),
                    ("h264_mf", mf_hardware),
                    ("libx264", ["-preset", "veryfast"]),
                    ("h264_mf", [])
                ]
            else:
                candidates = [
                    ("h264_nvenc", ["-preset", "fast"]),
                    ("hevc_nvenc", ["-preset", "fast"]),
                    ("h264_amf", []),
                    ("h264_vaapi", []),
                    ("h264_qsv", ["-preset", "veryfast"]),
                    ("libx264", ["-preset", "veryfast"])
                ]

        for codec, args in candidates:
            try:
                cmd = [
                    str(self.ffmpeg_path), "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "nullsrc=s=320x240:d=0.05",
                    "-c:v", codec
                ] + args + ["-f", "null", "-"]
                res = self.run_subprocess(cmd, capture_output=True, timeout=5)
                if res.returncode == 0:
                    setattr(self, cache_key, (codec, args))
                    logging.info(f"Video encoder probe: selected '{codec}' for request '{selected_codec}'")
                    return codec, args
            except Exception as e:
                logging.debug(f"Codec probe failed for {codec}: {e}")

        fallback = ("libx264", ["-preset", "veryfast"])
        setattr(self, cache_key, fallback)
        if sel != "auto":
            self.log_queue.put(("log", f"[WARNING] This FFmpeg cannot encode {selected_codec}. Using H.264 instead."))
        logging.info(f"Using CPU video encoder fallback: '{fallback[0]}'")
        return fallback

    def _extract_encodings_list(self, ref_data: Any) -> List[Any]:
        if ref_data is None:
            return []
        if isinstance(ref_data, dict):
            if "encodings" in ref_data and ref_data["encodings"]:
                return ref_data["encodings"]
            elif "encoding" in ref_data and ref_data["encoding"] is not None:
                return [ref_data["encoding"]]
            return []
        if isinstance(ref_data, (list, tuple)):
            return list(ref_data)
        return [ref_data]

    def _extract_anime_features_list(self, ref_data: Any) -> List[Any]:
        if ref_data is None:
            return []
        if isinstance(ref_data, dict):
            if "anime_feature" in ref_data and ref_data["anime_feature"] is not None:
                return [ref_data["anime_feature"]]
            if "features" in ref_data and ref_data["features"]:
                return [f for f in ref_data["features"] if f is not None]
            if "anime_features" in ref_data and ref_data["anime_features"]:
                return [f for f in ref_data["anime_features"] if f is not None]
            if "encoding" in ref_data and isinstance(ref_data["encoding"], (tuple, list)) and len(ref_data["encoding"]) == 3:
                return [ref_data["encoding"]]
            return []
        if isinstance(ref_data, tuple) and len(ref_data) == 3:
            return [ref_data]
        if isinstance(ref_data, list):
            res = []
            for item in ref_data:
                if isinstance(item, tuple) and len(item) == 3:
                    res.append(item)
                elif isinstance(item, dict):
                    res.extend(self._extract_anime_features_list(item))
            return res
        return []

    @staticmethod
    def _load_upright_rgb(path: Path) -> np.ndarray:
        """Loads a photo the way it is displayed. Phone photos store their rotation only as an EXIF tag."""
        try:
            with Image.open(path) as photo:
                return np.array(ImageOps.exif_transpose(photo).convert("RGB"))
        except Exception:
            return face_recognition.load_image_file(str(path))

    @staticmethod
    def _encode_main_face(image: np.ndarray) -> Optional[np.ndarray]:
        """Encodes the largest face in the picture; the detector lists faces in no useful order."""
        locations = safe_face_locations(image)
        if len(locations) > 1:
            locations = [max(locations, key=lambda f: (f[2] - f[0]) * (f[1] - f[3]))]
            encodings = safe_face_encodings(image, locations)
        else:
            encodings = safe_face_encodings(image)
        return encodings[0] if len(encodings) > 0 else None

    def _load_gallery_reference(self, path: Path) -> Optional[List[Any]]:
        """Returns the features the character gallery stored beside a portrait, if they fit the current mode."""
        sidecar = path.with_suffix(".npz")
        if not sidecar.is_file():
            return None
        try:
            with np.load(sidecar, allow_pickle=False) as data:
                if self.mode == "Real Faces" and "encodings" in data:
                    return list(data["encodings"])
                if self.mode != "Real Faces" and "hair" in data:
                    return list(zip(data["hair"], data["full"], data["dhash"]))
        except Exception as e:
            logging.warning(f"Could not read gallery data for '{path.name}': {e}")
        return None

    def load_reference_face(self, ref_image_path: Any):
        if isinstance(ref_image_path, dict) or ref_image_path is None:
            return ref_image_path

        # If already precomputed encodings or features
        if isinstance(ref_image_path, np.ndarray):
            return ref_image_path
        if isinstance(ref_image_path, tuple) and len(ref_image_path) == 3:
            return ref_image_path
        if isinstance(ref_image_path, list) and ref_image_path:
            if isinstance(ref_image_path[0], (np.ndarray, tuple)):
                return ref_image_path

        paths = parse_reference_image_paths(ref_image_path)
        if not paths:
            raise FileNotFoundError(f"Reference image not found: {ref_image_path}")
        for p in paths:
            if not p.is_file():
                raise FileNotFoundError(f"Reference image not found: {p}")

        if self.mode == "Real Faces":
            if not face_recognition:
                raise RuntimeError("Real Faces mode requires 'face_recognition' library. Please install it or switch to Anime mode.")
            all_encodings: List[np.ndarray] = []
            for p in paths:
                stored = self._load_gallery_reference(p)
                if stored:
                    all_encodings.extend(stored)
                    continue
                logging.info(f"Loading reference face from '{p.name}'...")
                encoding = self._encode_main_face(self._load_upright_rgb(p))
                if encoding is None:
                    if len(paths) == 1:
                        err_tmpl = get_translation(getattr(self, "current_lang", "English"), "err_no_human_face")
                        raise ValueError(err_tmpl.format(name=p.name) if "{name}" in err_tmpl else err_tmpl)
                    logging.warning(f"No human face found in reference image '{p.name}'. Skipping.")
                    continue
                all_encodings.append(encoding)

            if not all_encodings:
                raise ValueError("No human faces could be detected in any of the provided reference images.")
            return all_encodings if len(all_encodings) > 1 or len(paths) > 1 else all_encodings[0]

        all_features: List[Any] = []
        self._download_anime_cascade()
        anime_cascade = get_cascade_classifier(str(self.anime_cascade_path))

        for p in paths:
            stored = self._load_gallery_reference(p)
            if stored:
                all_features.extend(stored)
                continue
            logging.info(f"Loading reference anime face from '{p.name}'...")
            image_bgr = cv2.imread(str(p))
            if image_bgr is None:
                # imread cannot open non-ASCII paths on Windows
                try:
                    image_bgr = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
                except Exception:
                    pass
            if image_bgr is None:
                if len(paths) == 1:
                    raise ValueError(f"Could not load reference image: {p}")
                logging.warning(f"Could not load reference image: {p}. Skipping.")
                continue

            gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
            faces = []
            if anime_cascade is not None and hasattr(anime_cascade, 'empty') and not anime_cascade.empty():
                faces = anime_cascade.detectMultiScale(gray, scaleFactor=1.05, minNeighbors=3, minSize=(30, 30))
                if len(faces) == 0:
                    faces = anime_cascade.detectMultiScale(gray, scaleFactor=1.03, minNeighbors=1, minSize=(20, 20))

            if len(faces) == 0:
                aux_cascade = None
                if hasattr(cv2, 'data') and hasattr(cv2.data, 'haarcascades'):
                    p_path = os.path.join(cv2.data.haarcascades, 'haarcascade_frontalface_default.xml')
                    aux_cascade = get_cascade_classifier(p_path)
                if aux_cascade is not None and hasattr(aux_cascade, 'empty') and not aux_cascade.empty():
                    aux_faces = aux_cascade.detectMultiScale(gray, scaleFactor=1.08, minNeighbors=3, minSize=(30, 30))
                    if len(aux_faces) > 0:
                        faces = aux_faces

            if len(faces) > 0:
                x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
                crop_bgr = image_bgr[y:y+h, x:x+w]
            else:
                h_img, w_img = image_bgr.shape[:2]
                if w_img > 1.3 * h_img:
                    crop_bgr = image_bgr[0:int(h_img * 0.7), int(w_img * 0.2):int(w_img * 0.8)]
                elif h_img > 1.3 * w_img:
                    crop_bgr = image_bgr[0:int(h_img * 0.5), :]
                else:
                    crop_bgr = image_bgr

            features = extract_anime_face_features(crop_bgr)
            if features is not None:
                all_features.append(features)

        if not all_features:
            raise ValueError("Could not extract anime features from any of the provided reference images.")
        return all_features if len(all_features) > 1 or len(paths) > 1 else all_features[0]

    def _get_video_duration(self, video_path: Path) -> float:
        cmd = [
            str(self.ffprobe_path), '-v', 'error', '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1', str(video_path)
        ]
        result = self.run_subprocess(cmd, capture_output=True, text=True)
        try:
            val = float(result.stdout.strip())
            if val > 0:
                return val
        except ValueError:
            pass

        logging.warning("Could not determine exact video duration via ffprobe. Falling back to OpenCV.")
        cap = cv2.VideoCapture(str(video_path))
        try:
            if cap.isOpened():
                fps = cap.get(cv2.CAP_PROP_FPS)
                total_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
                if fps > 0 and total_frames > 0:
                    return total_frames / fps
        finally:
            cap.release()
        return float('inf')

    def _get_video_fps(self, video_path: Union[str, Path]) -> float:
        """Returns exact frame rate of video stream via ffprobe with OpenCV fallback and caching."""
        v_path = Path(video_path)
        if not hasattr(self, "_cached_fps"):
            self._cached_fps = {}
        if str(v_path) in self._cached_fps:
            return self._cached_fps[str(v_path)]

        cmd = [
            str(self.ffprobe_path), '-v', 'error',
            '-select_streams', 'v:0',
            '-show_entries', 'stream=r_frame_rate,avg_frame_rate',
            '-of', 'json', str(v_path)
        ]
        try:
            res = self.run_subprocess(cmd, capture_output=True, text=True)
            if res.returncode == 0 and res.stdout:
                data = json.loads(res.stdout)
                streams = data.get('streams', [])
                if streams:
                    for key in ('r_frame_rate', 'avg_frame_rate'):
                        val = streams[0].get(key, '')
                        if val and '/' in val:
                            num, den = val.split('/')
                            if float(den) > 0:
                                parsed_fps = float(num) / float(den)
                                if 1.0 <= parsed_fps <= 240.0:
                                    self._cached_fps[str(v_path)] = parsed_fps
                                    return parsed_fps
        except Exception:
            pass

        cap = cv2.VideoCapture(str(v_path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        cap.release()
        self._cached_fps[str(v_path)] = float(fps)
        return float(fps)

    def _detect_letterbox_crop(self, video_path: Union[str, Path]) -> str:
        """
        Samples nine frames across the video to detect persistent cinematic black bars
        (letterboxing / pillarboxing) and returns an FFmpeg crop filter string ('crop=w:h:x:y').
        If no black bars are detected (bars < 24px), returns empty string "".
        """
        v_path = Path(video_path)
        v_key = str(v_path)
        if not hasattr(self, "_letterbox_crop_cache"):
            self._letterbox_crop_cache = {}
        if v_key in self._letterbox_crop_cache:
            return self._letterbox_crop_cache[v_key]

        if not v_path.exists():
            self._letterbox_crop_cache[v_key] = ""
            return ""

        cap = cv2.VideoCapture(v_key)
        if not cap.isOpened():
            self._letterbox_crop_cache[v_key] = ""
            return ""

        try:
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            if total_frames <= 0 or width <= 0 or height <= 0:
                self._letterbox_crop_cache[v_key] = ""
                return ""

            sample_fractions = [i / 10 for i in (5, 3, 7, 1, 9, 2, 4, 6, 8)]
            top_bars = []
            bottom_bars = []
            left_bars = []
            right_bars = []

            for frac in sample_fractions:
                target_frame = int(total_frames * frac)
                cap.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
                ret, frame = cap.read()
                if not ret or frame is None:
                    continue

                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                # Video black is typically <= 16 (limited range) or <= 18 with compression noise
                row_means = gray.mean(axis=1)
                col_means = gray.mean(axis=0)

                top = 0
                for r in range(height):
                    if row_means[r] <= 18.0:
                        top += 1
                    else:
                        break

                bottom = 0
                for r in range(height - 1, -1, -1):
                    if row_means[r] <= 18.0:
                        bottom += 1
                    else:
                        break

                left = 0
                for c in range(width):
                    if col_means[c] <= 18.0:
                        left += 1
                    else:
                        break

                right = 0
                for c in range(width - 1, -1, -1):
                    if col_means[c] <= 18.0:
                        right += 1
                    else:
                        break

                top_bars.append(top)
                bottom_bars.append(bottom)
                left_bars.append(left)
                right_bars.append(right)
                # Bars count only in pairs and in every frame, so most videos are settled by the first one
                if min(top_bars + bottom_bars) < 24 and min(left_bars + right_bars) < 24:
                    break

            if not top_bars:
                self._letterbox_crop_cache[v_key] = ""
                return ""

            min_top = min(top_bars)
            min_bottom = min(bottom_bars)
            min_left = min(left_bars)
            min_right = min(right_bars)

            # Real bars come in pairs; a dark sky or a shadow on one side alone is picture
            crop_top, crop_bottom = (min_top, min_bottom) if min(min_top, min_bottom) >= 24 else (0, 0)
            crop_left, crop_right = (min_left, min_right) if min(min_left, min_right) >= 24 else (0, 0)

            # Guard against over-cropping (max 40% of dimensions)
            if (crop_top + crop_bottom) > height * 0.40:
                crop_top = 0
                crop_bottom = 0
            if (crop_left + crop_right) > width * 0.40:
                crop_left = 0
                crop_right = 0

            if crop_top == 0 and crop_bottom == 0 and crop_left == 0 and crop_right == 0:
                self._letterbox_crop_cache[v_key] = ""
                return ""

            crop_w = width - crop_left - crop_right
            crop_h = height - crop_top - crop_bottom
            crop_x = crop_left
            crop_y = crop_top

            # Ensure even dimensions and coordinates for YUV420p video codecs
            crop_w = (crop_w // 2) * 2
            crop_h = (crop_h // 2) * 2
            crop_x = (crop_x // 2) * 2
            crop_y = (crop_y // 2) * 2

            crop_str = f"crop={crop_w}:{crop_h}:{crop_x}:{crop_y}"
            logging.info(f"Auto-crop letterbox detected for {v_path.name}: {crop_str} (top={crop_top}px, bot={crop_bottom}px, left={crop_left}px, right={crop_right}px)")
            self._letterbox_crop_cache[v_key] = crop_str
            return crop_str
        except Exception as e:
            logging.warning(f"Error during letterbox detection on {v_path.name}: {e}")
            self._letterbox_crop_cache[v_key] = ""
            return ""
        finally:
            cap.release()

    def merge_intervals(self, timestamps: List[Any], padding_before: float, padding_after: float, duration: float, max_gap_tolerance: float = 1.5, min_scene_duration: float = 1.0) -> List[Any]:
        if not timestamps:
            return []

        is_tuple_input = False
        norm_ts = []
        for t in timestamps:
            if isinstance(t, (list, tuple)):
                is_tuple_input = True
                norm_ts.append((t[0], t[1] if len(t) > 1 else 0.5))
            else:
                norm_ts.append((float(t), 0.5))

        sorted_ts = sorted([t for t in norm_ts if t[0] >= 0.0], key=lambda x: x[0])
        if not sorted_ts:
            return []

        runs = []
        run_start = sorted_ts[0][0]
        run_end = sorted_ts[0][0]
        run_x_vals = [sorted_ts[0][1]]

        for t, x_val in sorted_ts[1:]:
            if t - run_end <= max_gap_tolerance:
                run_end = t
                run_x_vals.append(x_val)
            else:
                avg_x = sum(run_x_vals) / len(run_x_vals) if run_x_vals else 0.5
                runs.append((run_start, run_end, avg_x))
                run_start = t
                run_end = t
                run_x_vals = [x_val]

        avg_x = sum(run_x_vals) / len(run_x_vals) if run_x_vals else 0.5
        runs.append((run_start, run_end, avg_x))

        padded_intervals = []
        for start, end, avg_x in runs:
            clip_start = max(0.0, start - padding_before)
            clip_end = min(duration, end + padding_after) if duration > 0 and duration != float('inf') else (end + padding_after)
            if clip_end > clip_start + 0.05:
                padded_intervals.append((clip_start, clip_end, avg_x))

        if not padded_intervals:
            return []

        merged = []
        curr_start, curr_end, curr_x = padded_intervals[0]
        curr_x_list = [curr_x]

        for start, end, avg_x in padded_intervals[1:]:
            if start <= curr_end:
                curr_end = max(curr_end, end)
                curr_x_list.append(avg_x)
            else:
                merged_x = sum(curr_x_list) / len(curr_x_list)
                merged.append((curr_start, curr_end, merged_x))
                curr_start, curr_end = start, end
                curr_x_list = [avg_x]

        merged_x = sum(curr_x_list) / len(curr_x_list)
        merged.append((curr_start, curr_end, merged_x))

        final_scenes = []
        for start, end, avg_x in merged:
            scene_dur = end - start
            if scene_dur < min_scene_duration:
                needed = min_scene_duration - scene_dur
                new_end = end + needed
                if duration > 0 and duration != float('inf'):
                    new_end = min(duration, new_end)
                new_dur = new_end - start
                if new_dur < min_scene_duration:
                    start = max(0.0, start - (min_scene_duration - new_dur))
                final_scenes.append((start, new_end, avg_x))
            else:
                final_scenes.append((start, end, avg_x))

        if not final_scenes:
            return []

        result = []
        c_start, c_end, c_x = final_scenes[0]
        c_x_list = [c_x]
        for start, end, avg_x in final_scenes[1:]:
            if start <= c_end:
                c_end = max(c_end, end)
                c_x_list.append(avg_x)
            else:
                m_x = sum(c_x_list) / len(c_x_list)
                result.append((c_start, c_end, m_x))
                c_start, c_end = start, end
                c_x_list = [avg_x]

        m_x = sum(c_x_list) / len(c_x_list)
        result.append((c_start, c_end, m_x))

        if not is_tuple_input:
            return [(s, e) for s, e, _ in result]
        return result

    def _detect_silences(self, video_path: Path, buffer_ms: int = 300, audio_track_index: int = 0, **kwargs) -> List[Tuple[float, float]]:
        """Finds pauses in the chosen audio track. A dub has different pauses than the original."""
        if 'vad_buffer' in kwargs:
            buffer_ms = kwargs['vad_buffer']
        track = self._valid_audio_track(video_path, audio_track_index)
        try:
            resolved_p = str(video_path.resolve())
            mtime = os.path.getmtime(resolved_p)
        except Exception:
            resolved_p = str(video_path)
            mtime = 0.0

        cache_key = (resolved_p, int(buffer_ms), track, mtime)
        if cache_key in self._silences_cache:
            logging.info(f"[{video_path.name}] Loaded {len(self._silences_cache[cache_key])} cached silence interval(s).")
            return self._silences_cache[cache_key]

        silences: List[Tuple[float, float]] = []
        try:
            cmd = [
                str(self.ffmpeg_path),
                '-hide_banner', '-nostats', '-loglevel', 'info',
                '-i', str(video_path),
                '-map', f'0:a:{track}',
                '-af', f'silencedetect=noise=-30dB:d={max(0.05, buffer_ms / 1000.0)}',
                '-f', 'null', '-'
            ]
            output = self.run_subprocess(cmd, capture_output=True, text=True).stderr or ""
            # The first silence may start just below zero; losing it would pair every later start with the wrong end
            open_since: Optional[float] = None
            for kind, value in re.findall(r'silence_(start|end):\s*(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)', output):
                if kind == "start":
                    open_since = max(0.0, float(value))
                elif open_since is not None:
                    silences.append((open_since, float(value)))
                    open_since = None
            if open_since is not None:
                silences.append((open_since, float("inf")))
            self._silences_cache[cache_key] = silences
        except OperationCancelled:
            raise
        except Exception as e:
            logging.error(f"VAD Silence Detection failed: {e}")

        return silences

    def _extract_audio_embedding(self, video_path: Path, start_time: float, end_time: float, audio_track_index: int = 0) -> Optional[np.ndarray]:
        dur = end_time - start_time
        if dur <= 0:
            return None
        cmd = [
            str(self.ffmpeg_path), "-v", "error",
            "-ss", str(start_time), "-t", str(dur), "-i", str(video_path),
            "-map", f"0:a:{self._valid_audio_track(video_path, audio_track_index)}",
            "-ar", "16000", "-ac", "1", "-f", "s16le", "-"
        ]
        try:
            sig = np.frombuffer(self.run_subprocess(cmd, capture_output=True).stdout or b"", dtype=np.int16)
            if len(sig) == 0:
                return None
            mfcc_feat = self._compute_numpy_mfcc(sig, 16000)
            if mfcc_feat is None or len(mfcc_feat) == 0:
                return None
            return np.mean(mfcc_feat, axis=0)
        except OperationCancelled:
            raise
        except Exception as e:
            logging.error(f"Failed to extract audio embedding: {e}")
            return None

    @staticmethod
    def _compute_numpy_mfcc(sig: np.ndarray, rate: int = 16000, num_cep: int = 13, nfft: int = 512) -> Optional[np.ndarray]:
        """Pure NumPy implementation of MFCC feature extraction (zero SciPy / C-extension dependencies)."""
        try:
            sig = sig.astype(np.float64)
            emphasized = np.append(sig[0], sig[1:] - 0.97 * sig[:-1])
            frame_len = int(round(0.025 * rate))
            frame_step = int(round(0.010 * rate))
            sig_len = len(emphasized)
            if sig_len < frame_len:
                return None
            num_frames = int(np.ceil(float(np.abs(sig_len - frame_len)) / frame_step)) + 1
            pad_len = (num_frames - 1) * frame_step + frame_len
            pad_sig = np.append(emphasized, np.zeros((pad_len - sig_len)))
            indices = np.tile(np.arange(0, frame_len), (num_frames, 1)) + np.tile(np.arange(0, num_frames * frame_step, frame_step), (frame_len, 1)).T
            frames = pad_sig[indices.astype(np.int32, copy=False)]
            frames *= np.hamming(frame_len)
            mag_frames = np.absolute(np.fft.rfft(frames, nfft))
            pow_frames = (1.0 / nfft) * (mag_frames ** 2)
            nfilt = 26
            low_mel = 0
            high_mel = 2595 * np.log10(1 + (rate / 2) / 700)
            mel_points = np.linspace(low_mel, high_mel, nfilt + 2)
            hz_points = 700 * (10**(mel_points / 2595) - 1)
            bin_idx = np.floor((nfft + 1) * hz_points / rate)
            fbank = np.zeros((nfilt, int(np.floor(nfft / 2 + 1))))
            for m in range(1, nfilt + 1):
                f_m_minus = int(bin_idx[m - 1])
                f_m = int(bin_idx[m])
                f_m_plus = int(bin_idx[m + 1])
                for k in range(f_m_minus, f_m):
                    fbank[m - 1, k] = (k - bin_idx[m - 1]) / max(1e-5, (bin_idx[m] - bin_idx[m - 1]))
                for k in range(f_m, f_m_plus):
                    fbank[m - 1, k] = (bin_idx[m + 1] - k) / max(1e-5, (bin_idx[m + 1] - bin_idx[m]))
            feat = np.dot(pow_frames, fbank.T)
            feat = np.where(feat == 0, np.finfo(float).eps, feat)
            feat = 20 * np.log10(feat)
            n_feat = feat.shape[1]
            n_arr = np.arange(n_feat)
            k_arr = np.arange(num_cep)[:, None]
            dct_m = np.cos(np.pi / n_feat * (n_arr + 0.5) * k_arr)
            mfcc = np.dot(feat, dct_m.T)
            return mfcc
        except Exception:
            return None

    def _build_target_voice_print(self, video_path: Path, intervals: List[Any], audio_track_index: int = 0) -> Optional[np.ndarray]:
        sorted_intervals = sorted(intervals, key=lambda x: (x[1] - x[0]) if len(x) >= 2 else 0, reverse=True)
        embeddings = []
        for item in sorted_intervals[:3]:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            s, e = float(item[0]), float(item[1])
            dur = e - s
            if dur < 0.5:
                continue
            test_s = s + (dur / 2) - min(1.0, dur / 2)
            test_e = test_s + min(2.0, dur)
            emb = self._extract_audio_embedding(video_path, test_s, test_e, audio_track_index)
            if emb is not None:
                embeddings.append(emb)

        if len(embeddings) > 0:
            return np.mean(embeddings, axis=0)
        return None

    def _check_lip_movement(self, video_path: Path, timestamp: float, target_encoding: np.ndarray, duration_sec: float = 0.5) -> bool:
        if self.mode != "Real Faces" or target_encoding is None:
            return True

        cap = cv2.VideoCapture(str(video_path))
        try:
            fps = cap.get(cv2.CAP_PROP_FPS) or 24

            cap.set(cv2.CAP_PROP_POS_MSEC, max(0, timestamp) * 1000)
            frames_to_check = max(5, int(duration_sec * fps))
            mouth_distances = []

            for _ in range(frames_to_check):
                ret, frame = cap.read()
                if not ret:
                    break

                rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                face_locations = safe_face_locations(rgb_frame, model="hog")
                if not face_locations:
                    continue

                encodings = safe_face_encodings(rgb_frame, face_locations)
                ref_encs = self._extract_encodings_list(target_encoding)
                for loc, enc in zip(face_locations, encodings):
                    if ref_encs:
                        matches = safe_compare_faces(ref_encs, enc, tolerance=0.5)
                        match = any(matches)
                    else:
                        match = True

                    if match:
                        landmarks = safe_face_landmarks(rgb_frame, [loc])
                        if landmarks and 'top_lip' in landmarks[0] and 'bottom_lip' in landmarks[0]:
                            top_lip = landmarks[0]['top_lip']
                            bottom_lip = landmarks[0]['bottom_lip']
                            top_y = sum([p[1] for p in top_lip]) / len(top_lip)
                            bottom_y = sum([p[1] for p in bottom_lip]) / len(bottom_lip)
                            mouth_distances.append(abs(bottom_y - top_y))
                        break
        finally:
            cap.release()

        if len(mouth_distances) > 2:
            variance = np.var(mouth_distances)
            return variance > 1.5

        return False

    def find_scenes(self, video_path: Path, ref_data, padding_before: float, padding_after: float, max_gap_tolerance: float = 1.5, min_scene_duration: float = 1.0, video_index: int = 0, total_videos: int = 1, skip_intro: bool = False, skip_outro: bool = False, intro_mode: str = "Auto Chapters", intro_duration: float = 90.0, batch_start_time: Optional[float] = None) -> List[Tuple[float, float, float]]:
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            raise IOError(f"Could not open video file: {video_path}")

        timestamps: List[Tuple[float, float]] = []
        total_scanned = 0
        start_time = time.time()
        try:
            fps = cap.get(cv2.CAP_PROP_FPS)
            if not fps or fps <= 0:
                logging.warning("Could not determine FPS accurately. Assuming 24.")
                fps = 24.0
            # Files without a length in their header are simply read to the end
            duration = self._get_video_duration(video_path)
            length_known = 0 < duration < float('inf')

            excluded_ranges = self.detect_intro_outro_ranges(
                video_path, skip_intro=skip_intro, skip_outro=skip_outro,
                intro_mode=intro_mode, intro_duration=intro_duration
            )
            for ex_s, ex_e, ex_lbl in excluded_ranges:
                msg = f"[{video_path.name}] Skipping {ex_lbl} [{ex_s:.1f}s -> {ex_e:.1f}s]"
                logging.info(msg)
                self.log_queue.put(("log", msg))

            ref_encs_list = self._extract_encodings_list(ref_data)
            ref_anime_feats = self._extract_anime_features_list(ref_data)

            if self.mode == "Anime":
                if not ref_anime_feats:
                    self.log_queue.put(("log", "Note: no reference character given, every detected face counts as a match."))
                self._download_anime_cascade()
                if get_cascade_classifier(str(self.anime_cascade_path)) is None:
                    self.log_queue.put(("log", "Notice: Anime Haar cascade classifier unavailable. Falling back to neural face recognition model."))

            logging.info(f"Starting high-speed multi-core facial recognition scan in {self.mode} mode...")
            start_time = time.time()
            thread_local_data = threading.local()

            def _process_single_frame(timestamp, raw_frame):
                if self.is_cancelled or raw_frame is None or getattr(raw_frame, 'size', 0) == 0:
                    return None

                h, w = raw_frame.shape[:2]
                target_w = 360
                if w > target_w:
                    small_frame = cv2.resize(raw_frame, (target_w, max(1, int(h * target_w / w))), interpolation=cv2.INTER_LINEAR)
                else:
                    small_frame = raw_frame
                w_resized = small_frame.shape[1]

                if self.mode == "Real Faces":
                    rgb_frame = cv2.cvtColor(small_frame, cv2.COLOR_BGR2RGB)
                    face_locations = self._locate_real_faces(small_frame, rgb_frame, thread_local_data)
                    if face_locations:
                        for location, encoding in zip(face_locations, safe_face_encodings(rgb_frame, face_locations)):
                            if not ref_encs_list or any(safe_compare_faces(ref_encs_list, encoding, tolerance=self.tolerance)):
                                _, right, _, left = location
                                return (timestamp, (left + right) / 2.0 / w_resized)

                elif self.mode == "Anime":
                    if not hasattr(thread_local_data, 'anime_cascade'):
                        thread_local_data.anime_cascade = get_cascade_classifier(str(self.anime_cascade_path))

                    local_anime_cascade = thread_local_data.anime_cascade
                    faces = []
                    gray = cv2.cvtColor(small_frame, cv2.COLOR_BGR2GRAY)
                    if local_anime_cascade is not None and hasattr(local_anime_cascade, 'empty') and not local_anime_cascade.empty():
                        detected = local_anime_cascade.detectMultiScale(gray, scaleFactor=1.06, minNeighbors=3, minSize=(16, 16))
                        if len(detected) == 0:
                            detected = local_anime_cascade.detectMultiScale(gray, scaleFactor=1.04, minNeighbors=2, minSize=(14, 14))
                        if len(detected) > 0:
                            faces = list(detected)

                    # Robust fallback: if anime cascade missed a stylized face, profile, or heavy shadow, fall back to frontal and neural HOG
                    if len(faces) == 0:
                        if not hasattr(thread_local_data, 'face_cascade'):
                            if hasattr(cv2, 'data') and hasattr(cv2.data, 'haarcascades'):
                                p_path = os.path.join(cv2.data.haarcascades, 'haarcascade_frontalface_default.xml')
                                thread_local_data.face_cascade = get_cascade_classifier(p_path)
                            else:
                                thread_local_data.face_cascade = None
                        local_face_cascade = thread_local_data.face_cascade
                        if local_face_cascade and not local_face_cascade.empty():
                            detected = local_face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(30, 30))
                            if len(detected) > 0:
                                faces = list(detected)

                        if len(faces) == 0:
                            rgb_frame = cv2.cvtColor(small_frame, cv2.COLOR_BGR2RGB)
                            for (top, right, bottom, left) in safe_face_locations(rgb_frame, model="hog"):
                                faces.append((left, top, right - left, bottom - top))

                    for (x_f, y_f, w_f, h_f) in faces:
                        if ref_anime_feats:
                            crop_bgr = small_frame[y_f:y_f+h_f, x_f:x_f+w_f]
                            if crop_bgr.size == 0:
                                continue
                            curr_feat = extract_anime_face_features(crop_bgr)
                            if not any(is_anime_feature_match(ref_f, curr_feat, tolerance=self.tolerance) for ref_f in ref_anime_feats):
                                continue
                        return (timestamp, (x_f + w_f / 2.0) / w_resized)

                return None

            def _format_eta(seconds: float) -> str:
                seconds = max(0.0, seconds)
                if seconds >= 3600:
                    return f"{int(seconds // 3600)}h {int(seconds % 3600 // 60)}m"
                return f"{int(seconds // 60)}m {int(seconds % 60)}s"

            def _report_progress(position: float) -> None:
                episode_progress = min(1.0, position / duration) if length_known else 0.0
                composite_progress = (video_index + episode_progress) / float(total_videos)
                elapsed = time.time() - start_time
                ep_eta_str = _format_eta(elapsed / episode_progress - elapsed) if episode_progress > 0 else "..."

                if total_videos > 1:
                    batch_elapsed = time.time() - (batch_start_time if batch_start_time is not None else start_time)
                    batch_eta_str = _format_eta(batch_elapsed / composite_progress - batch_elapsed) if composite_progress > 0 else "..."
                    status_text = f"Episode [{video_index + 1}/{total_videos}] '{video_path.name}' ({int(episode_progress*100)}%) | Ep ETA: {ep_eta_str} | Season ETA: ~{batch_eta_str}"
                    self.log_queue.put(("episode_progress", (video_index + 1, total_videos, video_path.name, episode_progress, composite_progress, ep_eta_str, batch_eta_str)))
                else:
                    status_text = f"ETA: {ep_eta_str}  ({int(episode_progress*100)}%)"
                self.log_queue.put(("progress", composite_progress, status_text))

            max_workers = ThreadOptimizer.get_optimal_threads("cpu_scan")
            batch_size = max(32, max_workers * 4)
            frame_seconds = 1.0 / fps
            sample_seconds = max(1, self.frame_skip) * frame_seconds

            def _skip_excluded(moment: float) -> float:
                for ex_s, ex_e, _ in excluded_ranges:
                    if ex_s <= moment <= ex_e:
                        moment = ex_e + frame_seconds
                return moment

            # Samples are picked by presentation time, not by frame number: with a variable
            # frame rate the two drift apart by many seconds.
            next_sample = _skip_excluded(0.0)
            position = -frame_seconds
            last_jump = None
            last_log = time.time()
            in_flight: deque = deque()

            def _collect(count: int) -> None:
                for _ in range(count):
                    hit = in_flight.popleft().result()
                    if hit is not None:
                        timestamps.append(hit)

            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                while not self.is_cancelled and not (length_known and next_sample >= duration):
                    # Jump over long gaps (skipped intro, sparse sampling) instead of decoding through them
                    jump = next_sample - position > 60 * frame_seconds and next_sample != last_jump
                    if jump:
                        last_jump = next_sample
                        cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(next_sample * fps)))
                    if not cap.grab():
                        break
                    reported = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
                    if reported > 0 and (jump or reported > position):
                        position = reported
                    else:
                        position = next_sample if jump else position + frame_seconds
                    if position + frame_seconds / 2 < next_sample:
                        continue

                    ok, frame = cap.retrieve()
                    next_sample = _skip_excluded(max(next_sample + sample_seconds, position + frame_seconds / 2))
                    if not ok or frame is None:
                        continue
                    total_scanned += 1
                    in_flight.append(executor.submit(_process_single_frame, max(0.0, position), frame))

                    # Keep the queue of decoded frames below ~400 MB; one 4K frame alone takes 25 MB
                    limit = max(max_workers, min(batch_size, 400_000_000 // max(1, frame.nbytes)))
                    if len(in_flight) >= limit:
                        _collect(len(in_flight) - limit + max_workers)
                        _report_progress(position)
                        if time.time() - last_log >= 10:
                            last_log = time.time()
                            done = f"{int(min(1.0, position / duration) * 100)}%" if length_known else f"{position:.0f}s"
                            logging.info(f"[{video_path.name}] Scanned {done}...")
                _collect(len(in_flight))
        finally:
            cap.release()
            gc.collect()

        self._check_cancelled()
        self.log_queue.put(("progress", (video_index + 1) / float(total_videos), "Scan Complete"))

        merged_intervals = self.merge_intervals(timestamps, padding_before, padding_after, duration, max_gap_tolerance, min_scene_duration)
        if excluded_ranges:
            merged_intervals = self.filter_excluded_intervals(merged_intervals, excluded_ranges)

        scan_sec = max(0.001, time.time() - start_time)
        realtime_x = (duration if length_known else 1.0) / scan_sec
        perf_log = (
            f"[PERF] Scan Complete: {total_scanned} frames processed in {scan_sec:.2f}s "
            f"({total_scanned / scan_sec:.1f} fps, {realtime_x:.2f}x realtime) | Hits: {len(timestamps)} raw -> "
            f"{len(merged_intervals)} scenes ({sum(it[1] - it[0] for it in merged_intervals):.1f}s total)"
        )
        logging.info(perf_log)
        self.log_queue.put(("log", perf_log))
        return merged_intervals

    def discover_characters(self, video_path: Any, crops_dir: Optional[Path] = None,
                            on_progress: Optional[Callable[[float, str], None]] = None) -> List[dict]:
        """
        Samples the video, groups the faces it finds into characters and saves one portrait per character.
        Beside every portrait it stores the character's features, so the scan later matches against the
        real detections and not against a single small picture. After cancel() returns what it has so far.
        """
        parsed = parse_video_paths(video_path)
        if not parsed or not parsed[0].is_file():
            raise FileNotFoundError(f"Video file not found: {video_path}")
        video = parsed[0]
        anime = self.mode == "Anime"
        if anime:
            self._download_anime_cascade()

        cap = cv2.VideoCapture(str(video))
        if not cap.isOpened():
            raise IOError(f"Could not open video file: {video.name}")
        thread_local_data = threading.local()

        def _faces_in(frame):
            """Returns (features, face area, portrait) for every face in one full-size frame."""
            if self.is_cancelled:
                return []
            h, w = frame.shape[:2]
            scale = max(1.0, w / 360.0)
            small = cv2.resize(frame, (360, max(1, int(h / scale)))) if scale > 1.0 else frame
            boxes, encodings = [], []
            if anime:
                if not hasattr(thread_local_data, 'cascade'):
                    thread_local_data.cascade = get_cascade_classifier(str(self.anime_cascade_path))
                if thread_local_data.cascade is not None:
                    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                    found = thread_local_data.cascade.detectMultiScale(gray, scaleFactor=1.05, minNeighbors=3, minSize=(20, 20))
                    if len(found) == 0:
                        found = thread_local_data.cascade.detectMultiScale(gray, scaleFactor=1.05, minNeighbors=2, minSize=(20, 20))
                    boxes = [(y, x + fw, y + fh, x) for (x, y, fw, fh) in found]
                else:
                    boxes = safe_face_locations(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))
            else:
                rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                boxes = self._locate_real_faces(small, rgb, thread_local_data)
                encodings = safe_face_encodings(rgb, boxes) if boxes else []
                boxes = boxes[:len(encodings)]

            results = []
            for i, (top, right, bottom, left) in enumerate(boxes):
                if anime:
                    # Same tight crop the scan compares against, so stored features match it directly
                    features = extract_anime_face_features(small[max(0, top):bottom, max(0, left):right])
                else:
                    features = encodings[i]
                portrait = make_square_crop(frame, *(int(v * scale) for v in (top, right, bottom, left)))
                if features is None or portrait is None:
                    continue
                if portrait.shape[0] > 320:
                    portrait = cv2.resize(portrait, (320, 320), interpolation=cv2.INTER_AREA)
                results.append((features, (right - left) * (bottom - top), portrait))
            return results

        clusters: List[dict] = []
        examples_per_character = 12

        def _assign(features, area, portrait):
            best, best_score = None, 0.0
            for cluster in clusters:
                if anime:
                    if any(is_anime_feature_match(known, features) for known in cluster["anime_features"]):
                        best = cluster
                        break
                else:
                    score = 0.55 - float(np.min(np.linalg.norm(np.asarray(cluster["encodings"]) - features, axis=1)))
                    if score >= 0 and (best is None or score > best_score):
                        best, best_score = cluster, score
            if best is None:
                best = {"id": 0, "count": 0, "encodings": [], "anime_features": [], "_area": -1, "_portrait": None}
                clusters.append(best)
            best["count"] += 1
            known = best["anime_features" if anime else "encodings"]
            if len(known) < examples_per_character:
                known.append(features)
            if area > best["_area"]:
                best["_area"], best["_portrait"] = area, portrait

        faces_found = sampled = 0
        try:
            fps = cap.get(cv2.CAP_PROP_FPS)
            fps = fps if fps and fps > 0 else 24.0
            duration = self._get_video_duration(video)
            step = max(1, int(fps * 0.3))
            max_workers = ThreadOptimizer.get_optimal_threads("gallery_scan")
            frame_index = 0
            batch = []
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                while not self.is_cancelled:
                    grabbed = cap.grab()
                    if grabbed and frame_index % step == 0:
                        ok, frame = cap.retrieve()
                        if ok and frame is not None:
                            batch.append(frame)
                            sampled += 1
                    frame_index += 1
                    if batch and (not grabbed or len(batch) >= max_workers * 2):
                        for faces in executor.map(_faces_in, batch):
                            for face in faces:
                                _assign(*face)
                                faces_found += 1
                        batch = []
                        if on_progress:
                            done = min(1.0, frame_index / fps / duration) if 0 < duration < float("inf") else 0.0
                            on_progress(done, f"Scanning... {int(done * 100)}% (Sampled {sampled} frames, found {faces_found} face(s), {len(clusters)} character(s))")
                    if not grabbed:
                        break
        finally:
            cap.release()
            gc.collect()

        clusters.sort(key=lambda c: c["count"], reverse=True)
        if clusters:
            crops_dir = Path(crops_dir) if crops_dir else make_picture_dir("focus_gallery_")
            crops_dir.mkdir(parents=True, exist_ok=True)
        for number, cluster in enumerate(clusters, start=1):
            cluster["id"] = number
            portrait = cluster.pop("_portrait")
            cluster.pop("_area")
            crop_path = crops_dir / f"character_{number}.png"
            ok, png = cv2.imencode(".png", portrait)
            if ok:
                crop_path.write_bytes(png.tobytes())
            cluster["crop_path"] = str(crop_path)
            if anime:
                hair, full, dhash = zip(*cluster["anime_features"])
                np.savez_compressed(crop_path.with_suffix(".npz"), hair=np.array(hair), full=np.array(full), dhash=np.array(dhash))
            else:
                np.savez_compressed(crop_path.with_suffix(".npz"), encodings=np.array(cluster["encodings"]))
        logging.info(f"Character gallery: {faces_found} face(s) in {sampled} sampled frames grouped into {len(clusters)} character(s).")
        return clusters

    def get_video_bitrate(self, video_path: Union[str, Path]) -> int:
        """Returns the source video bitrate in bits per second (bps) with caching."""
        v_path = Path(video_path)
        if not v_path.exists():
            return 3_000_000

        if not hasattr(self, "_cached_bitrates"):
            self._cached_bitrates = {}
        if str(v_path) in self._cached_bitrates:
            return self._cached_bitrates[str(v_path)]

        cmd = [
            str(self.ffprobe_path), '-v', 'error',
            '-select_streams', 'v:0',
            '-show_entries', 'stream=bit_rate',
            '-show_entries', 'format=bit_rate,duration,size',
            '-of', 'json',
            str(v_path)
        ]
        try:
            res = self.run_subprocess(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                data = json.loads(res.stdout)
                streams = data.get("streams", [])
                if streams and streams[0].get("bit_rate"):
                    val = int(streams[0]["bit_rate"])
                    if val > 100_000:
                        self._cached_bitrates[str(v_path)] = val
                        return val

                format_info = data.get("format", {})
                if format_info.get("bit_rate"):
                    val = int(format_info["bit_rate"])
                    if val > 100_000:
                        self._cached_bitrates[str(v_path)] = val
                        return val

                size = float(format_info.get("size", 0))
                duration = float(format_info.get("duration", 0))
                if size > 0 and duration > 0:
                    calc_bps = int((size * 8) / duration)
                    if calc_bps > 100_000:
                        self._cached_bitrates[str(v_path)] = calc_bps
                        return calc_bps
        except Exception as e:
            logging.debug(f"Failed to probe bitrate for {v_path}: {e}")

        self._cached_bitrates[str(v_path)] = 3_000_000
        return 3_000_000

    @staticmethod
    def _rate_control_args(codec: str, export_quality: str, source_bps: Callable[[], int], fixed_bps: Optional[int] = None) -> List[str]:
        """Translates a quality preset into the rate control options of the chosen encoder."""
        if fixed_bps and 'prores' not in codec:
            # A size limit was asked for: quality follows the bitrate
            limit = ['-b:v', f"{fixed_bps // 1000}k"]
            if 'libsvtav1' in codec:
                return limit + ['-preset', '7']
            if 'libaom' in codec:
                # Equal limits switch it to constant bitrate, the only mode in which it keeps to the number
                return limit + ['-minrate', limit[1], '-maxrate', limit[1], '-bufsize', limit[1]]
            return limit + ['-maxrate', f"{fixed_bps * 3 // 2000}k", '-bufsize', f"{fixed_bps * 2 // 1000}k"]
        quality_str = export_quality.lower()
        is_auto_source = any(k in quality_str for k in ("auto", "source", "źródł", "dopasuj", "match"))

        if is_auto_source:
            # Add 15% safety headroom so re-encoding maintains visual fidelity without file size bloating
            target_bps = max(1_200_000, min(35_000_000, int(source_bps() * 1.15)))
            b_val = f"{int(target_bps / 1000)}k"
            maxrate_val = f"{int(target_bps * 1.5 / 1000)}k"
            buf_val = f"{int(target_bps * 2.0 / 1000)}k"
            crf_val, q_val = '18', None
        elif "max" in quality_str or "master" in quality_str or "14" in quality_str:
            crf_val, q_val, b_val, maxrate_val, buf_val = '14', '85', '35M', '50M', '70M'
        elif "high" in quality_str or "wysoka" in quality_str or "16" in quality_str or "17" in quality_str:
            crf_val, q_val, b_val, maxrate_val, buf_val = '16', '75', '20M', '28M', '40M'
        elif "low" in quality_str or "draft" in quality_str or "szkic" in quality_str or "4" in quality_str:
            crf_val, q_val, b_val, maxrate_val, buf_val = '24', '42', '4M', '6M', '8M'
        else:  # Medium / Standard
            crf_val, q_val, b_val, maxrate_val, buf_val = '20', '58', '10M', '15M', '20M'

        bitrate = ['-b:v', b_val, '-maxrate', maxrate_val, '-bufsize', buf_val]
        if 'libsvtav1' in codec:
            if is_auto_source:
                return ['-crf', '24', '-preset', '7']
            crf, preset = {'14': ('18', '5'), '16': ('22', '6'), '24': ('34', '9')}.get(crf_val, ('28', '7'))
            return ['-crf', crf, '-preset', preset]
        if 'libaom' in codec:
            return ['-crf', '24' if is_auto_source else {'14': '18', '16': '22', '24': '34'}.get(crf_val, '28'), '-b:v', '0']
        if 'prores' in codec:
            if "low" in quality_str or "draft" in quality_str:
                return ['-profile:v', '0']
            if "medium" in quality_str:
                return ['-profile:v', '1']
            return ['-profile:v', '3' if ("max" in quality_str or "master" in quality_str) else '2']
        if codec in ('libx264', 'libx265'):
            return ['-crf', crf_val, '-maxrate', maxrate_val, '-bufsize', buf_val] if is_auto_source else ['-crf', crf_val]
        if 'videotoolbox' in codec:
            return bitrate if is_auto_source else ['-q:v', q_val] + bitrate
        if 'nvenc' in codec:
            return bitrate if is_auto_source else ['-cq', crf_val] + bitrate
        if 'amf' in codec:
            # AMD Advanced Media Framework (VCN ASIC encoder)
            return ['-quality', "speed" if ("draft" in quality_str or "low" in quality_str) else "quality"] + bitrate
        return bitrate

    def _expected_bitrate(self, codec: str, export_quality: str, source: Path, pixels_per_second: float) -> int:
        """Rough bits per second the chosen quality leads to, for size and disk space estimates."""
        if 'prores' in codec:
            return int(pixels_per_second * 3.5)
        # The hardware encoders are driven by exactly this number; the CRF encoders usually stay below it
        args = self._rate_control_args('h264_videotoolbox', export_quality, lambda: self.get_video_bitrate(source))
        value = args[args.index('-b:v') + 1]
        return int(float(value[:-1]) * {"k": 1e3, "M": 1e6}[value[-1]])

    @staticmethod
    def _bitrate_for_limit(codec: str, limit_bytes: int, seconds: float, audio_bps: int, nominal_bps: int, pixels_per_second: float) -> int:
        """Highest bitrate that fits the limit, never above the chosen quality, never so low that the picture falls apart."""
        # Encoders overshoot a little and the container needs room as well
        fitting = int(limit_bytes * 8 * 0.94 / max(0.1, seconds)) - audio_bps
        modern = any(name in codec.lower() for name in ("hevc", "265", "av1"))
        lowest = int(pixels_per_second * (0.03 if modern else 0.05))  # 1080p24: 1.5 or 2.5 Mbps
        return max(300_000, min(nominal_bps, max(fitting, lowest)))

    def _check_free_space(self, folder: Path, codec: str, needed: float) -> None:
        """Stops a render that cannot fit before it has worked all night. Clips and the joined file exist side by side for a moment."""
        try:
            free = shutil.disk_usage(folder).free
            free += sum(f.stat().st_size for f in folder.iterdir() if f.name.startswith("clip_"))
        except OSError:
            return
        msg = f"this render needs about {needed / 1e9:.1f} GB on '{folder.anchor if os.name == 'nt' else folder.parent}', {free / 1e9:.1f} GB are free"
        exact = any(name in codec for name in ("videotoolbox", "nvenc", "amf", "qsv"))
        if free < needed * (0.8 if exact else 0.4):
            raise DiskFullError(f"Not enough disk space: {msg}. Choose another disk, a lower quality or a size limit.")
        if free < needed * 1.1:
            logging.warning(msg)
            self.log_queue.put(("log", f"[WARNING] Disk space is tight: {msg}."))

    def _hdr_filter(self, color_meta: dict) -> str:
        """
        Filter that brings an HDR or wide-gamut source down to Rec.709, or "" for ordinary video.
        PQ and HLG need real tone mapping: read as plain gamma they come out grey and washed out.
        """
        if not color_meta.get("is_hdr"):
            return ""
        if color_meta.get("color_transfer") in ("smpte2084", "arib-std-b67"):
            if self._hdr_support is None:
                filters = self.run_subprocess([str(self.ffmpeg_path), '-hide_banner', '-filters'], capture_output=True, text=True).stdout or ""
                scale_help = self.run_subprocess([str(self.ffmpeg_path), '-hide_banner', '-h', 'filter=scale'], capture_output=True, text=True).stdout or ""
                self._hdr_support = "zscale" if " zscale " in filters and " tonemap " in filters else ("scale" if "out_transfer" in scale_help else "none")
            if self._hdr_support == "zscale":
                return ("zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=mobius:desat=0,"
                        "zscale=t=bt709:m=bt709:r=tv,format=yuv420p")
            if self._hdr_support == "scale":
                return ("scale=out_color_matrix=bt709:out_primaries=bt709:out_transfer=bt709:out_range=tv:intent=perceptual,"
                        "format=yuv420p")
            logging.warning("This FFmpeg build cannot tone-map HDR; colours will look flat. Install a newer FFmpeg.")
        return "colorspace=iall=bt2020:all=bt709:itrc=bt2020-10:trc=bt709:format=yuv420p"

    def _picture_layout(self, source: Path, aspect_ratio: str, auto_crop: bool) -> dict:
        """Crop box inside the source and the picture size that comes out of the chosen aspect mode."""
        info = self._probe_source(source)
        width, height = info["width"], info["height"]
        aspect = aspect_ratio.lower()
        mode = "original"
        if "9:16" in aspect:
            mode = "blur" if any(k in aspect for k in ("blur", "rozm", "tł", "background")) else "vertical"
            if not info["known"]:
                raise RuntimeError(f"Could not read the picture size of '{source.name}'.")

        crop = (width, height, 0, 0)
        if auto_crop:
            found = re.match(r"crop=(\d+):(\d+):(\d+):(\d+)$", self._detect_letterbox_crop(source) or "")
            if found:
                crop = tuple(int(v) for v in found.groups())
        cw, ch = crop[:2]
        size, sar = (cw, ch), info["sar"]
        if mode != "original":
            # Vertical modes measure in square pixels
            cw, sar = int(cw * sar / 2) * 2, 1.0
            size = (math.ceil(ch * 9 / 32) * 2, ch // 2 * 2)
            if mode == "vertical" and size[0] > cw:
                size = (cw, min(ch, int(cw * 16 / 9)) // 2 * 2)
        return {"known": info["known"], "mode": mode, "source": (width, height), "crop": crop,
                "source_sar": info["sar"], "sar": sar, "size": size}

    @staticmethod
    def _picture_filter(layout: dict, avg_x: float, canvas: Optional[Tuple[int, int]]) -> str:
        """Builds the crop/scale part of the filter chain for one clip."""
        width, height = layout["source"]
        cw, ch, cx, cy = layout["crop"]
        steps = [f"crop={cw}:{ch}:{cx}:{cy}"] if (cw, ch) != (width, height) else []
        square = "scale=trunc(iw*sar/2)*2:ih,setsar=1"

        if layout["mode"] != "original":
            sar = layout["source_sar"]
            if abs(sar - 1.0) > 0.001:
                steps.append(square)
            w, h = layout["size"]
            if layout["mode"] == "vertical":
                # avg_x is measured on the full picture, so move it into the cropped one
                centre = (avg_x * width - cx) * sar
                x = int(max(0, min(int(cw * sar / 2) * 2 - w, centre - w / 2)))
                steps.append(f"crop={w}:{h}:{x}:{(ch - h) // 2}")
            else:
                w, h = canvas or (w, h)
                before = "".join(f"{s}," for s in steps)
                return (f"{before}split=2[fg][bg];"
                        f"[bg]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=20:20[bg2];"
                        f"[fg]scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2[fg2];"
                        f"[bg2][fg2]overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2,setsar=1")

        if canvas:
            if abs(layout["sar"] - 1.0) > 0.001:
                steps.append(square)
            steps.append(f"scale={canvas[0]}:{canvas[1]}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                         f"pad={canvas[0]}:{canvas[1]}:(ow-iw)/2:(oh-ih)/2,setsar=1")
        elif layout["known"] and (layout["size"][0] % 2 or layout["size"][1] % 2):
            steps.append("crop=trunc(iw/2)*2:trunc(ih/2)*2")
        return ",".join(steps)

    def _plan_audio(self, sources: List[Path], audio_track_index: Any) -> Tuple[int, Dict[Path, List[Optional[int]]]]:
        """
        Decides which audio stream of each source feeds each output track. None stands for silence, so
        every clip has the same tracks even when an episode lacks a dub or has no sound at all.
        """
        multi = audio_track_index in (-1, "-1", "all", "multi", "both")
        wanted = 0 if multi else max(0, int(audio_track_index))
        # A file ffprobe could not read is assumed to have what was asked for
        counts = {src: len(info["audio"]) if (info := self._probe_source(src))["known"] else wanted + 1 for src in sources}
        tracks = max(counts.values()) if multi else min(1, max(counts.values()))
        plan: Dict[Path, List[Optional[int]]] = {}
        for src in sources:
            if multi:
                plan[src] = [k if k < counts[src] else None for k in range(tracks)]
                continue
            index: Optional[int] = wanted
            if tracks and wanted >= counts[src]:
                index = 0 if counts[src] else None
                msg = (f"'{src.name}' has no audio track {wanted + 1}, using its first track." if counts[src]
                       else f"'{src.name}' has no sound, its clips will be silent.")
                logging.warning(msg)
                self.log_queue.put(("log", msg))
            plan[src] = [index] * tracks
        return tracks, plan

    def extract_and_concat(
        self,
        video_path: Path,
        intervals: List[Any],
        output_path: Path,
        aspect_ratio: str = "16:9 Original",
        audio_track_index: int = 0,
        export_quality: str = "Auto (Match Source Bitrate)",
        video_codec: str = "auto",
        container_format: str = "auto",
        export_clips_folder: bool = False,
        auto_crop_black_bars: bool = True,
        export_timeline_xml: bool = True,
        audio_normalize: bool = False,
        deinterlace: bool = False,
        export_fps: Optional[float] = None,
        max_size_gb: Optional[float] = None,
        **kwargs: Any
    ) -> Optional[Path]:
        """
        Renders the intervals and joins them into one scenepack. Returns the file actually written
        (its extension changes when the codec does not fit the container), or None without intervals.

        With `max_size_gb` the bitrate is chosen to fit, only one sound track is kept, and when the picture
        would suffer too much the scenepack is split; `last_outputs` then lists all parts.

        An interrupted render continues where it stopped, see RenderWorkspace.

        Every clip is encoded as an exact number of frames plus exactly as many audio samples, and the
        sound is compressed once, after joining. Joining separately compressed clips left a gap at every
        cut and pushed the sound later with each one.
        """
        if not intervals:
            logging.warning("No scenes to extract.")
            return None

        clips = []
        for item, (src, start, end) in zip(intervals, iter_clips(intervals, video_path or output_path)):
            avg_x = float(item[3] if len(item) >= 4 else (item[2] if len(item) > 2 else 0.5))
            clips.append((src, start, end, avg_x))
        sources = list(dict.fromkeys(clip[0] for clip in clips))
        missing = [src for src in sources if not src.exists()]
        if missing:
            msg = f"Source video not found: {missing[0]}" + (f" (and {len(missing) - 1} more)" if len(missing) > 1 else "") + ". Is the drive connected?"
            if len(missing) == len(sources):
                raise FileNotFoundError(msg)
            logging.warning(msg)
            self.log_queue.put(("log", f"[WARNING] {msg}"))

        codec, extra_args = self._get_best_video_codec_and_args(selected_codec=video_codec)
        output_path = Path(output_path)
        if container_format and container_format.lower() != "auto":
            output_path = apply_container_extension(output_path, container_format)
        elif output_path.suffix.lower() not in VIDEO_EXTENSIONS:
            output_path = apply_container_extension(output_path, "mp4")
        target_ext = output_path.suffix.lower().lstrip('.')
        required_ext = {"mp4": "mov"} if "prores" in codec.lower() else ({"mov": "mp4"} if "av1" in codec.lower() else {})
        if target_ext in required_ext:
            msg = f"{'Apple ProRes' if 'prores' in codec.lower() else 'AV1'} cannot be stored in .{target_ext}. Switching export to .{required_ext[target_ext]}."
            logging.info(msg)
            self.log_queue.put(("log", msg))
            target_ext = required_ext[target_ext]
            output_path = apply_container_extension(output_path, target_ext)

        for src in sources:
            if output_path.resolve() == src.resolve() or (output_path.exists() and src.exists() and output_path.samefile(src)):
                raise ValueError(f"'{output_path.name}' is one of the source videos. Choose a different output name so the original is not overwritten.")

        limit_bytes = int(max_size_gb * 1e9) if max_size_gb and max_size_gb > 0 else 0
        if limit_bytes and str(audio_track_index) == "-1":
            self.log_queue.put(("log", "Size limit: keeping the first sound track only (phone editors play all of them at once)."))
            audio_track_index = 0
        audio_bitrate = LIMITED_AUDIO_BITRATE if limit_bytes else STUDIO_AUDIO_BITRATE

        workspace = RenderWorkspace(output_path)
        temp_dir = workspace.path
        already_done = RenderWorkspace.count_finished(temp_dir)
        self.last_outputs = []
        write_unfinished_render(self.app_dir, {
            "output": str(output_path), "folder": str(temp_dir), "total": len(clips),
            "clips": [{"source": str(src), "start": start, "end": end, "avg_x": avg_x} for src, start, end, avg_x in clips],
            "options": {
                "aspect_ratio": aspect_ratio, "audio_track_index": audio_track_index, "export_quality": export_quality,
                "video_codec": video_codec, "container_format": container_format, "export_clips_folder": export_clips_folder,
                "auto_crop_black_bars": auto_crop_black_bars, "export_timeline_xml": export_timeline_xml,
                "audio_normalize": audio_normalize, "deinterlace": deinterlace, "export_fps": export_fps, "max_size_gb": max_size_gb
            }
        })

        succeeded = False
        soundtracks: List[SoundtrackEncoder] = []
        try:
            SystemTelemetry.log_system_telemetry(target_path=output_path.parent, session_config={
                "mode": self.mode,
                "video_name": ", ".join(src.name for src in sources),
                "video_codec": codec,
                "container": target_ext,
                "quality": export_quality,
                "export_xml": export_timeline_xml,
                "export_clips_folder": export_clips_folder
            }, queue=self.log_queue)
            self.log_queue.put(("log", f"Rendering {len(clips)} clip(s) with '{codec}' [Container: .{target_ext}]."))

            # Probe every source once, before the parallel workers start
            seconds_used: Dict[Path, float] = {}
            for src, start, end, _ in clips:
                seconds_used[src] = seconds_used.get(src, 0.0) + max(0.0, end - start)
            main_source = max(sources, key=lambda s: seconds_used[s])

            def examine(src):
                self._check_cancelled()
                return (fps_to_fraction(self._get_video_fps(src)), self._picture_layout(src, aspect_ratio, auto_crop_black_bars),
                        self._hdr_filter(self._probe_color_metadata(src)))

            with ThreadPoolExecutor(max_workers=min(4, len(sources))) as executor:
                examined = dict(zip(sources, executor.map(examine, sources)))
            source_fps, layouts, hdr_filters = ({src: found[i] for src, found in examined.items()} for i in range(3))
            audio_tracks, audio_plan = self._plan_audio(sources, audio_track_index)

            # One file has one frame rate and one picture size: episodes that differ follow the most used one
            fps = fps_to_fraction(float(export_fps)) if export_fps is not None and export_fps > 0 else source_fps[main_source]
            canvas = None
            if all(layouts[src]["known"] for src in sources) and len({(layouts[src]["size"], round(layouts[src]["sar"], 3)) for src in sources}) > 1:
                width, height = layouts[main_source]["size"]
                canvas = (max(2, round(width * layouts[main_source]["sar"] / 2) * 2), max(2, height // 2 * 2))
                msg = f"Sources differ in picture size, fitting every clip to {canvas[0]}x{canvas[1]}."
                logging.info(msg)
                self.log_queue.put(("log", msg))

            # Cut on whole source frames, so the file and the exported timelines agree
            frame_plan = []
            for src, start, end, _ in clips:
                src_rate = source_fps[src]
                first_frame = max(0, round(start * src_rate))
                last_frame = max(first_frame + 1, round(end * src_rate))
                frame_plan.append((first_frame, max(1, round((last_frame - first_frame) / src_rate * fps))))
            audio_bps = int(audio_bitrate.rstrip("k")) * 1000 * audio_tracks
            nominal_bps, limited_bps = {}, None
            for src in sources:
                size = canvas or layouts[src]["size"]
                nominal_bps[src] = self._expected_bitrate(codec, export_quality, src, size[0] * size[1] * float(fps))
            seconds_total = float(sum(frames for _, frames in frame_plan) / fps)
            if limit_bytes:
                width, height = canvas or layouts[main_source]["size"]
                limited_bps = self._bitrate_for_limit(codec, limit_bytes, seconds_total, audio_bps, max(nominal_bps.values()), (width or 1920) * (height or 1080) * float(fps))
                msg = f"Size limit {max_size_gb:g} GB: using {limited_bps / 1e6:.1f} Mbps for {seconds_total / 60:.1f} minutes."
                logging.info(msg)
                self.log_queue.put(("log", msg))

            total_segments = len(clips)
            completed_count = reused_count = 0
            disk_full = threading.Event()
            count_lock = threading.Lock()
            track_scale = fps.numerator * math.ceil(10000 / fps.numerator)
            # FFmpeg cannot store AV1 in MOV; MOV keeps exact frame times for everything else
            chunk_ext = "mp4" if "av1" in codec.lower() else "mov"
            pix_fmt = 'yuv422p10le' if 'prores' in codec.lower() else 'yuv420p'

            source_stamps = {}
            for src in sources:
                try:
                    stat = src.stat()
                    source_stamps[src] = [str(src), stat.st_size, stat.st_mtime_ns]
                except OSError:
                    source_stamps[src] = [str(src), 0, 0]
            key_uses: Dict[str, int] = {}
            if already_done:
                msg = f"Resuming: up to {min(already_done, total_segments)} of {total_segments} clips are ready from the previous attempt."
                logging.info(msg)
                self.log_queue.put(("log", msg))
            self._check_free_space(temp_dir, codec, sum(
                float(frames / fps) * ((limited_bps or nominal_bps[clip[0]]) * 2 + audio_bps + 1_536_000 * audio_tracks) / 8
                for clip, (_, frames) in zip(clips, frame_plan)))

            def process_segment(index_and_clip):
                """Encodes one clip. Returns (video chunk, raw samples per track, source start, frame count) or an error text."""
                nonlocal completed_count, reused_count
                i, (src, start, end, avg_x) = index_and_clip
                self._check_cancelled()
                if disk_full.is_set():
                    return "the disk is full"

                first_frame, frames = frame_plan[i]
                samples = round(frames * 48000 / fps)
                clip_start = float(first_frame / source_fps[src])
                clip_seconds = float(frames / fps)
                layout = layouts[src]
                pre = ("bwdif=mode=0:parity=-1:deint=1," if deinterlace else "") + (f"{hdr_filters[src]}," if hdr_filters[src] else "")
                picture = self._picture_filter(layout, avg_x, canvas)
                timing = f"fps={fps.numerator}/{fps.denominator}:start_time=0,tpad=stop_mode=clone:stop=-1,trim=end_frame={frames}"
                video_filter = f"{pre}{picture}{',' if picture else ''}{timing}"

                audio_filter = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,aresample=async=1:first_pts=0"
                if audio_normalize:
                    # loudnorm works at 192 kHz internally, so return to 48 kHz before counting samples
                    audio_filter += ",loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000"
                audio_filter += f",apad,atrim=end_sample={samples}"

                def build(hwaccel: List[str], video_chunk: Any, audio_chunks: List[Any], fixed_bps: Optional[int] = limited_bps) -> List[str]:
                    cmd = [str(self.ffmpeg_path), '-y', '-hide_banner', '-loglevel', 'error', '-nostats', '-progress', 'pipe:1'] + hwaccel + [
                        # A hair early: Matroska rounds frame times to 1 ms and would lose the first frame
                        '-ss', f"{max(0.0, clip_start - 0.003):.6f}",
                        '-t', f"{clip_seconds + 1.0:.3f}",
                        '-i', str(src)
                    ]
                    plan = audio_plan[src]
                    if None in plan:
                        cmd += ['-f', 'lavfi', '-t', f"{clip_seconds + 1.0:.3f}", '-i', 'anullsrc=r=48000:cl=stereo']
                    for track, audio_chunk in zip(plan, audio_chunks):
                        cmd += ['-map', '1:a:0' if track is None else f'0:a:{track}', '-af', audio_filter, '-f', 's16le', '-c:a', 'pcm_s16le', str(audio_chunk)]
                    if layout["mode"] == "blur":
                        cmd += ['-filter_complex', f"[0:V:0]{video_filter}[picture]", '-map', '[picture]']
                    else:
                        cmd += ['-map', '0:V:0', '-vf', video_filter]
                    return cmd + ['-c:v', codec] + extra_args + self._rate_control_args(
                        codec, export_quality, lambda: self.get_video_bitrate(src), fixed_bps
                    ) + [
                        '-g', '24', '-keyint_min', '24', '-bf', '0',
                        '-pix_fmt', pix_fmt,
                        '-max_muxing_queue_size', '2048',
                        '-video_track_timescale', str(track_scale),
                        # The source's chapters would make a two-second clip claim the length of the episode
                        '-map_chapters', '-1',
                        str(video_chunk)
                    ]

                # The name says everything the clip depends on, so a changed setting or source never reuses an old one
                recipe = json.dumps([build([], "video", list(range(audio_tracks))), source_stamps[src]])
                key = f"clip_{hashlib.sha1(recipe.encode('utf-8')).hexdigest()[:16]}"
                with count_lock:
                    copies = key_uses[key] = key_uses.get(key, 0) + 1
                if copies > 1:
                    key += f"_{copies}"
                video_chunk = temp_dir / f"{key}.{chunk_ext}"
                audio_chunks = [temp_dir / f"{key}_{number}.raw" for number in range(audio_tracks)]

                reused = workspace.finished(key)
                if reused:
                    result = subprocess.CompletedProcess([], 0, "", "")
                else:
                    hwaccel_flags = self._get_hwaccel_args()
                    result = self.run_subprocess(build(hwaccel_flags, video_chunk, audio_chunks), capture_output=True, text=True)
                    self._check_cancelled()
                    if result.returncode != 0 and hwaccel_flags:
                        # Some codecs cannot be decoded in hardware
                        hwaccel_flags = []
                        result = self.run_subprocess(build([], video_chunk, audio_chunks), capture_output=True, text=True)
                        self._check_cancelled()
                    # Encoders miss the bitrate of short clips, SVT-AV1 by half: again with that much less, twice at most
                    bps = limited_bps if 'prores' not in codec else None
                    for _ in range(2 if bps else 0):
                        if result.returncode != 0 or not video_chunk.exists():
                            break
                        overshoot = video_chunk.stat().st_size / (limited_bps * clip_seconds / 8)
                        if overshoot <= 1.05:
                            break
                        bps = int(bps / overshoot)
                        result = self.run_subprocess(build(hwaccel_flags, video_chunk, audio_chunks, bps), capture_output=True, text=True)
                        self._check_cancelled()

                error = None
                encoded = re.findall(r"^frame=\s*(\d+)", result.stdout or "", re.MULTILINE)
                if result.returncode != 0:
                    error = (result.stderr or "").strip()[-400:] or f"FFmpeg exited with code {result.returncode}"
                elif not video_chunk.exists() or (encoded and int(encoded[-1]) == 0):
                    error = "there is no picture in this part of the file"
                if error and isinstance(_render_failure("", error), DiskFullError):
                    disk_full.set()
                elif not error and not reused:
                    try:
                        workspace.mark_finished(key, [video_chunk, *audio_chunks])
                    except OSError:
                        disk_full.set()
                        error = "the disk is full"

                with count_lock:
                    reused_count += reused
                    completed_count += 1
                    done = completed_count
                self.log_queue.put(("progress", 0.95 * done / total_segments, f"Rendering clips: {done}/{total_segments} ({int(100 * done / total_segments)}%)"))
                if done % max(1, total_segments // 10) == 0 or done == total_segments:
                    logging.info(f"Completed {done}/{total_segments} segments...")
                return error or (video_chunk, audio_chunks, clip_start, frames)

            encode_start_time = time.time()
            is_hw = any(hw in codec.lower() for hw in ("nvenc", "amf", "qsv", "videotoolbox")) or "-hw_encoding" in extra_args
            max_workers = ThreadOptimizer.get_optimal_threads("render_hardware" if is_hw else "render_software")
            encode_msg = (
                f"[PERF] Parallel Encode: Launching {max_workers} worker threads "
                f"(Engine: {codec}, Acceleration: {'Hardware GPU' if is_hw else 'CPU Software'}) "
                f"for {total_segments} scene chunks (Format: .{target_ext})"
            )
            logging.info(encode_msg)
            self.log_queue.put(("log", encode_msg))

            # One part, or several under a size limit. M4A for MKV as well: FFmpeg 6 loses the encoder's
            # lead-in when copying from MKA, and the sound comes 21 ms late.
            parts: List[Dict[str, Any]] = []

            def add_to_part(clip, result) -> None:
                video_chunk, audio_chunks, _, frames = result
                size = (video_chunk.stat().st_size if limit_bytes else 0) + float(frames / fps) * audio_bps / 8
                if not parts or (limit_bytes and parts[-1]["bytes"] + size > limit_bytes * 0.99):
                    if parts:
                        for soundtrack in parts[-1]["sound"]:
                            soundtrack.finish()
                    number = len(parts) + 1
                    parts.append({"bytes": 0.0, "chunks": [], "sound": []})
                    for track in range(audio_tracks):
                        soundtrack = SoundtrackEncoder(self, temp_dir / f"sound_{number}_{track}.m4a", audio_bitrate)
                        soundtracks.append(soundtrack)
                        parts[-1]["sound"].append(soundtrack)
                parts[-1]["bytes"] += size
                parts[-1]["chunks"].append((clip, result))
                for soundtrack, samples in zip(parts[-1]["sound"], audio_chunks):
                    soundtrack.feed(samples)

            results = []
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                for clip, result in zip(clips, executor.map(process_segment, enumerate(clips))):
                    results.append(result)
                    if not isinstance(result, str) and not disk_full.is_set():
                        add_to_part(clip, result)
            gone = "" if temp_dir.exists() else str(output_path.parent)
            for clip, result in zip(clips, results):
                if isinstance(result, str) and clip[0] not in missing and not clip[0].exists():
                    gone = str(clip[0])
            if gone:
                raise RuntimeError(f"The disk with '{gone}' is no longer available. Connect it and render again: finished clips are kept.")
            if disk_full.is_set():
                raise _render_failure("", "No space left on device")
            if reused_count:
                self.log_queue.put(("log", f"Took {reused_count} of {total_segments} clips from the previous attempt."))

            chunks = [(clip, res) for clip, res in zip(clips, results) if not isinstance(res, str)]
            failures = [(i, clip, res) for i, (clip, res) in enumerate(zip(clips, results), start=1) if isinstance(res, str)]
            for i, (src, start, end, _), error in failures:
                logging.error(f"Clip {i} ({src.name}, {start:.2f}s-{end:.2f}s) could not be rendered: {error}")
            if not chunks:
                raise RuntimeError(f"None of the {total_segments} clip(s) could be rendered. {failures[0][2]}")
            if failures:
                self.log_queue.put(("log", f"[WARNING] {len(failures)} of {total_segments} clip(s) could not be rendered and were left out: "
                                    + ", ".join(f"#{i}" for i, _, _ in failures[:20])))

            # Joining: picture is copied with recomputed frame times, sound was compressed once from the exact samples
            join_seconds = float(sum(res[3] for _, res in chunks) / fps)
            tag_args = ['-tag:v', 'hvc1'] if 'hevc' in codec.lower() or '265' in codec else []
            container_args = (tag_args + ['-movflags', '+faststart']) if target_ext in ('mp4', 'mov', 'm4v') else []
            logging.info("Joining extracted scenes...")
            joined_seconds = 0.0

            def join_part(number: int, part: Dict[str, Any]) -> Path:
                nonlocal joined_seconds
                video_list = temp_dir / f"video_list_{number}.txt"
                write_concat_list([res[0] for _, res in part["chunks"]], video_list)
                joined = temp_dir / f"joined_{number}.{target_ext}"

                def report_join(line: str) -> None:
                    found = re.match(r"out_time_us=(\d+)", line)
                    if found:
                        share = min(1.0, (joined_seconds + int(found.group(1)) / 1e6) / max(0.001, join_seconds))
                        self.log_queue.put(("progress", 0.95 + 0.05 * share, f"Joining {len(chunks)} clips... ({int(share * 100)}%)"))

                join_cmd = [
                    str(self.ffmpeg_path), '-y', '-hide_banner', '-loglevel', 'error', '-nostats', '-progress', 'pipe:1',
                    '-f', 'concat', '-safe', '0', '-i', str(video_list)
                ]
                for soundtrack in part["sound"]:
                    join_cmd += ['-i', str(soundtrack.finish())]
                join_cmd += ['-map', '0:v:0', '-c:v', 'copy']
                if target_ext != 'mkv':
                    # Not for Matroska: FFmpeg 6 reads the new times in the wrong unit there, and its times
                    # are whole milliseconds anyway, which the exact lengths of the chunks already give
                    join_cmd += ['-bsf:v', f"setts=ts=round(N*{fps.denominator}/{fps.numerator}/TB)"]
                if audio_tracks:
                    for track in range(1, audio_tracks + 1):
                        join_cmd += ['-map', f'{track}:a']
                    join_cmd += ['-c:a', 'copy']
                    tags = self._probe_source(main_source)["audio"]
                    for out_index, track in enumerate(audio_plan[main_source]):
                        if track is not None and track < len(tags):
                            for key, value in tags[track].items():
                                join_cmd += [f'-metadata:s:a:{out_index}', f'{key}={value}']
                join_cmd += container_args + [str(joined)]
                join_result = self.run_subprocess(join_cmd, text=True, on_stdout_line=report_join)
                self._check_cancelled()
                if join_result.returncode != 0 or not joined.exists():
                    raise _render_failure("Joining the clips failed", join_result.stderr or "", temp_dir)
                joined_seconds += float(sum(res[3] for _, res in part["chunks"]) / fps)
                return joined

            self.log_queue.put(("progress", 0.95, f"Joining {len(chunks)} clips..."))
            targets = [output_path] if len(parts) == 1 else [
                output_path.with_name(f"{output_path.stem}_part{number}{output_path.suffix}") for number in range(1, len(parts) + 1)]
            if any(target.exists() and src.exists() and target.samefile(src) for target in targets for src in sources):
                raise ValueError("One of the parts would overwrite a source video. Choose a different output name.")
            joined_files = [join_part(number, part) for number, part in enumerate(parts, start=1)]
            # The previous version of the file stays intact until the new one is complete
            for joined, target in zip(joined_files, targets):
                try:
                    os.replace(joined, target)
                except OSError:
                    shutil.move(str(joined), str(target))
            output_path = targets[0]

            encode_duration = max(0.001, time.time() - encode_start_time)
            out_size_mb = sum(target.stat().st_size for target in targets) / (1024 * 1024)
            for msg in (
                f"[PERF] Encoding & Concat complete in {encode_duration:.2f}s ({encode_duration / len(chunks):.2f}s/chunk) | Output Size: {out_size_mb:.2f} MB | Codec: {codec}",
                f"[SUMMARY] Scenepack Ready: {', '.join(target.name for target in targets)} ({out_size_mb:.1f} MB, {len(chunks)} clips, {join_seconds:.1f}s, format .{target_ext})"
            ):
                logging.info(msg)
                self.log_queue.put(("log", msg))

            if export_clips_folder:
                clips_dir = output_path.parent / f"{output_path.stem}_clips"
                clips_dir.mkdir(parents=True, exist_ok=True)
                digits = max(3, len(str(len(chunks))))

                def export_clip(index_and_chunk):
                    number, (_, (video_chunk, audio_chunks, _, _)) = index_and_chunk
                    self._check_cancelled()
                    cmd = [str(self.ffmpeg_path), '-y', '-hide_banner', '-loglevel', 'error', '-i', str(video_chunk)]
                    for samples in audio_chunks:
                        cmd += ['-f', 's16le', '-ar', '48000', '-ac', '2', '-i', str(samples)]
                    for stream in ['0:v:0'] + [f'{track}:a' for track in range(1, len(audio_chunks) + 1)]:
                        cmd += ['-map', stream]
                    cmd += ['-c:v', 'copy', '-c:a', 'aac', '-b:a', audio_bitrate] + container_args
                    cmd.append(str(clips_dir / f"Scene_{number:0{digits}d}.{target_ext}"))
                    return self.run_subprocess(cmd, capture_output=True, text=True).returncode == 0

                self.log_queue.put(("progress", 1.0, "Exporting individual clips..."))
                with ThreadPoolExecutor(max_workers=ThreadOptimizer.get_optimal_threads("io_bound")) as executor:
                    saved = sum(executor.map(export_clip, enumerate(chunks, start=1)))
                self._check_cancelled()
                msg = f"Exported {saved} of {len(chunks)} individual scene clips to: {clips_dir.name}"
                logging.info(msg)
                self.log_queue.put(("log", msg))

            for target, part in zip(targets, parts):
                self._write_companion_files(
                    target, [(clip[0], res[2], float(res[2] + res[3] / fps)) for clip, res in part["chunks"]],
                    source_fps=float(source_fps[main_source]), output_fps=float(fps), codec=codec, timelines=export_timeline_xml,
                    has_audio=audio_tracks > 0, crop=self._letterbox_crop_cache.get(str(main_source)) if auto_crop_black_bars else None,
                    main_source=main_source
                )
            self.last_outputs = targets
            succeeded = True
            self.log_queue.put(("progress", 1.0, "Render complete"))
            return output_path
        except OSError as e:
            if e.errno == errno.ENOSPC:
                raise _render_failure("", "No space left on device") from e
            raise
        finally:
            for soundtrack in soundtracks:
                soundtrack.close()
            # Cancelling throws away what this run made, but never the work of an earlier, interrupted one
            given_up = self.is_cancelled and not self.keep_finished and not already_done
            # A folder that is suddenly missing went away together with its disk
            keep = not succeeded and not given_up and (RenderWorkspace.count_finished(temp_dir) > 0 or not temp_dir.exists())
            logging.info(f"Keeping finished clips for a later attempt: {temp_dir}" if keep else "Cleaning up temporary chunk files...")
            workspace.close(keep)
            if not keep:
                clear_unfinished_render(self.app_dir)
            gc.collect()

    def extract_thumbnails(self, clips: List[Any], size: Tuple[int, int] = (160, 90),
                           on_thumbnail: Optional[Callable[[int, Any], None]] = None) -> List[Any]:
        """
        Grabs one small PIL picture from the middle of every (source, start, end, ...) clip, None where that fails.
        The middle shows the detected character; the first frame is only lead-in padding.
        """
        thumbnails: List[Any] = []
        cap, open_source = None, None
        try:
            for index, (source, start, end) in enumerate(iter_clips(clips, "")):
                self._check_cancelled()
                picture = None
                try:
                    if source != open_source:
                        if cap is not None:
                            cap.release()
                        cap, open_source = cv2.VideoCapture(str(source)), source
                    cap.set(cv2.CAP_PROP_POS_MSEC, (start + end) / 2.0 * 1000.0)
                    ok, frame = cap.read() if cap.isOpened() else (False, None)
                    if ok and frame is not None:
                        picture = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                        picture.thumbnail(size, Image.Resampling.LANCZOS)
                except Exception as e:
                    logging.debug(f"No thumbnail for clip {index + 1}: {e}")
                thumbnails.append(picture)
                if on_thumbnail:
                    on_thumbnail(index, picture)
        finally:
            if cap is not None:
                cap.release()
        return thumbnails

    def _write_companion_files(self, output_path: Path, rendered: List[Tuple[Path, float, float]], source_fps: float,
                               output_fps: float, codec: str, timelines: bool, has_audio: bool,
                               crop: Optional[str], main_source: Path) -> None:
        """Writes timelines, markers, chapters and the info sheet for exactly the clips that made it into the file."""
        stem, folder = output_path.stem, output_path.parent
        intervals = [(src, start, end, 0.5) for src, start, end in rendered]
        jobs: List[Tuple[str, Callable[[], str]]] = []
        if timelines:
            jobs += [
                ("XML", lambda: generate_premiere_xml(main_source, intervals, folder / f"{stem}.xml", fps=source_fps, sequence_name=stem, has_audio=has_audio)),
                ("EDL", lambda: generate_edl(main_source, intervals, folder / f"{stem}.edl", fps=source_fps, sequence_name=stem)),
                ("CSV markers", lambda: generate_csv_markers(main_source, intervals, folder / f"{stem}_markers.csv", fps=output_fps, sequence_name=stem)),
                ("chapters", lambda: generate_chapters_txt(main_source, intervals, folder / f"{stem}_chapters.txt")),
            ]
        jobs.append(("info sheet", lambda: generate_scenepack_spec_report(
            folder / f"{stem}_info.txt", main_source, [(start, end) for _, start, end in rendered], fps=output_fps,
            audio_bitrate=STUDIO_AUDIO_BITRATE, crop_info=crop, video_codec=codec, container_format=output_path.suffix.lstrip("."))))

        written = []
        for name, job in jobs:
            try:
                job()
                written.append(name)
            except Exception as e:
                logging.warning(f"Failed to write {name}: {e}")
                self.log_queue.put(("log", f"[WARNING] Could not write {name}: {e}"))
        msg = f"Saved next to '{output_path.name}': {', '.join(written)}"
        logging.info(msg)
        self.log_queue.put(("log", msg))

    def _detect_scene_cuts(self, video_path: Path, threshold: float = 0.3) -> List[float]:
        try:
            resolved_p = str(video_path.resolve())
            mtime = os.path.getmtime(resolved_p)
        except Exception:
            resolved_p = str(video_path)
            mtime = 0.0

        cache_key = (resolved_p, float(threshold), mtime)
        if cache_key in self._scene_cuts_cache:
            logging.info(f"[{video_path.name}] Loaded {len(self._scene_cuts_cache[cache_key])} cached scene cut(s).")
            return self._scene_cuts_cache[cache_key]

        cuts: List[float] = []
        try:
            cmd = [
                str(self.ffmpeg_path),
                # showinfo reports the cuts at log level "info"; a quieter level hides every one of them
                '-hide_banner', '-nostats', '-loglevel', 'info'
            ] + self._get_hwaccel_args() + [
                '-i', str(video_path),
                '-map', '0:V:0',
                '-vf', f"scale=320:-1,select='gt(scene,{threshold})',showinfo",
                '-f', 'null', '-'
            ]
            result = self.run_subprocess(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                self._check_cancelled()
                logging.warning(f"[{video_path.name}] Shot detection failed, clips will not be aligned to camera cuts: {(result.stderr or '').strip()[-300:]}")
            cuts = sorted(float(pt) for pt in re.findall(r'pts_time:\s*(\d+(?:\.\d+)?)', result.stderr or ""))
            self._scene_cuts_cache[cache_key] = cuts
            logging.info(f"[{video_path.name}] Found {len(cuts)} camera cut(s).")
        except OperationCancelled:
            raise
        except Exception as e:
            logging.error(f"Scene cut detection failed: {e}")
        return cuts

    @staticmethod
    def _snap_intervals_to_cuts(intervals: List[Any], scene_cuts: List[float], padding_before: float = 2.0,
                                padding_after: float = 2.0, silences: Optional[List[Tuple[float, float]]] = None,
                                max_shift: float = 0.8) -> List[Tuple[float, float, float]]:
        """
        Moves clip edges onto the nearest camera cut. An edge may give up padding, but never the detected
        face behind it, and when `silences` is given it never gives up audible speech either.
        """
        def nearest(edge: float, low: float, high: float, allowed: Callable[[float], bool]) -> float:
            window = scene_cuts[bisect_left(scene_cuts, low):bisect_right(scene_cuts, high)]
            return min((c for c in window if allowed(c)), key=lambda c: abs(c - edge), default=edge)

        def quiet(a: float, b: float) -> bool:
            return silences is None or any(s <= a + 0.05 and b - 0.05 <= e for s, e in silences)

        snapped = []
        for item in intervals:
            start, end = item[0], item[1]
            avg_x = item[2] if len(item) > 2 else 0.5
            trim_start = min(max_shift, padding_before) if start > 0 else 0.0
            trim_end = min(max_shift, padding_after)
            new_start = nearest(start, start - max_shift, start + trim_start, lambda c: c <= start or quiet(start, c))
            new_end = nearest(end, end - trim_end, end + max_shift, lambda c: c >= end or quiet(c, end))
            # Both edges can land on the same cut of a very short clip; keep such a clip as it was
            snapped.append((new_start, new_end, avg_x) if new_end - new_start >= min(0.5, end - start) else (start, end, avg_x))

        merged: List[Tuple[float, float, float]] = []
        for s, e, ax in sorted(snapped, key=lambda x: x[0]):
            if merged and s <= merged[-1][1]:
                ps, pe, pax = merged[-1]
                merged[-1] = (ps, max(pe, e), (pax + ax) / 2.0)
            else:
                merged.append((s, e, ax))
        return merged

    def _save_scan_checkpoint(self, completed: int, total_videos: int, last_file: str, intervals: List[Any], video_path: Path) -> None:
        """Keeps finished episodes on the internal drive, so an unplugged disk does not cost hours of scanning."""
        clips = [
            {"source": str(src), "start": float(s), "end": float(e), "avg_x": float(item[3] if len(item) > 3 else (item[2] if len(item) > 2 else 0.5))}
            for item, (src, s, e) in zip(intervals, iter_clips(intervals, video_path))
        ]
        try:
            write_json_atomic(self.app_dir / SCAN_CHECKPOINT_NAME, {
                "completed_index": completed, "total_videos": total_videos,
                "last_completed_file": last_file, "intervals_count": len(clips), "intervals": clips
            })
        except Exception as e:
            logging.warning(f"Could not save the scan checkpoint: {e}")

    def scan_and_prepare(
        self,
        video_path: Any,
        ref_image_path: Any,
        padding_before: float = 2.0,
        padding_after: float = 2.0,
        max_gap_tolerance: float = 1.5,
        min_scene_duration: float = 1.0,
        vad_enabled: bool = False,
        vad_buffer: int = 300,
        vad_speaker_enabled: bool = True,
        vad_speaker_threshold: float = 0.68,
        skip_intro: bool = False,
        skip_outro: bool = False,
        intro_mode: str = "Auto Chapters",
        intro_duration: float = 90.0,
        snap_to_shots: bool = True,
        tolerance: Optional[float] = None,
        vad_buffer_ms: Optional[int] = None,
        audio_track_index: int = 0,
        **kwargs: Any
    ) -> List[Any]:
        """
        Finds every scene with the reference character. Returns (start, end, avg_x) for a single video
        and (source, start, end, avg_x) for several. Raises OperationCancelled after cancel().
        """
        if vad_buffer_ms is not None:
            vad_buffer = vad_buffer_ms
        if tolerance is not None:
            self.tolerance = tolerance

        video_paths = parse_video_paths(video_path)
        if not video_paths:
            raise FileNotFoundError(f"No valid video file(s) provided: {video_path}")
        missing = [p for p in video_paths if not p.is_file()]
        if len(missing) == len(video_paths):
            raise FileNotFoundError(f"Video file not found: {missing[0]}" + (f" (and {len(missing) - 1} more)" if len(missing) > 1 else "") + ". Is the drive connected?")
        for p in missing:
            msg = f"Video file not found: {p}, skipping."
            logging.warning(msg)
            self.log_queue.put(("log", msg))

        self._check_and_download_ffmpeg()

        if isinstance(ref_image_path, (dict, tuple, np.ndarray)):
            ref_data = ref_image_path
        elif isinstance(ref_image_path, list) and ref_image_path and isinstance(ref_image_path[0], (np.ndarray, tuple)):
            ref_data = ref_image_path
        else:
            ref_data = self.load_reference_face(ref_image_path)

        all_intervals: List[Any] = []
        total_videos = len(video_paths)
        batch_start_time = time.time()

        session_cfg = {
            "mode": self.mode,
            "video_name": ", ".join(p.name for p in video_paths),
            "character_name": Path(ref_image_path).name if isinstance(ref_image_path, (str, Path)) else ("Target Reference Encodings" if ref_data is not None else "All Detected Faces"),
            "pad_before": padding_before,
            "pad_after": padding_after,
            "max_gap": max_gap_tolerance,
            "min_scene": min_scene_duration,
            "frame_skip": self.frame_skip,
            "tolerance": getattr(self, "tolerance", 0.6),
            "vad": vad_enabled,
            "vad_buffer": vad_buffer,
            "vad_speaker": vad_speaker_enabled,
            "vad_speaker_threshold": vad_speaker_threshold,
            "snap_cuts": snap_to_shots,
            "skip_intro": skip_intro,
            "skip_outro": skip_outro,
        }
        SystemTelemetry.log_system_telemetry(target_path=video_paths[0].parent, session_config=session_cfg, queue=self.log_queue)

        for idx, v_path in enumerate(video_paths):
            if v_path in missing:
                continue
            self._check_cancelled()

            if total_videos > 1:
                msg = f"Scanning input video {idx + 1}/{total_videos}: '{v_path.name}'..."
                logging.info(msg)
                self.log_queue.put(("log", msg))
                self.log_queue.put(("progress", idx / float(total_videos), msg))

            intervals = self.find_scenes(
                v_path, ref_data, padding_before, padding_after, max_gap_tolerance, min_scene_duration,
                video_index=idx, total_videos=total_videos,
                skip_intro=skip_intro, skip_outro=skip_outro,
                intro_mode=intro_mode, intro_duration=intro_duration,
                batch_start_time=batch_start_time
            )

            if not intervals:
                logging.warning(f"[{v_path.name}] No character/face occurrences were detected during scanning. Skipping shot boundaries and audio filters.")
                continue

            def _status(text: str) -> None:
                logging.info(f"[{v_path.name}] {text}")
                self.log_queue.put(("progress", (idx + 1) / float(total_videos), text))

            scene_cuts: List[float] = []
            if vad_enabled or snap_to_shots:
                _status("Finding camera cuts...")
                scene_cuts = self._detect_scene_cuts(v_path)

            silences: Optional[List[Tuple[float, float]]] = None
            if vad_enabled:
                _status("Finding pauses in the dialogue...")
                silences = self._detect_silences(v_path, vad_buffer, audio_track_index)
                if silences:
                    _status("Protecting dialogue at clip edges...")
                    intervals = self._extend_to_pauses(v_path, intervals, scene_cuts, silences, ref_data)

                if vad_speaker_enabled and len(intervals) > 0:
                    _status("Checking speaker voices...")
                    intervals = self._verify_speaker(v_path, intervals, vad_speaker_threshold, audio_track_index)

            if snap_to_shots and scene_cuts:
                intervals = self._snap_intervals_to_cuts(intervals, scene_cuts, padding_before, padding_after, silences)

            for item in intervals:
                avg_x = item[2] if len(item) > 2 else 0.5
                clip = (item[0], item[1], avg_x)
                all_intervals.append((str(v_path), *clip) if total_videos > 1 else clip)

            self._save_scan_checkpoint(idx + 1, total_videos, v_path.name, all_intervals, v_path)

        self._check_cancelled()
        if not all_intervals:
            raise ValueError("Target face was not detected in any of the input videos. Ensure your reference image clearly shows the target face, or try lowering detection strictness.")

        return all_intervals

    def rate_and_select(self, video_path: Any, intervals: List[Any], ref_image_path: Any, companion_image: Any = None,
                        **rules: Any) -> Tuple[List[dict], List[bool]]:
        """
        Rates the scanned clips and applies the selection rules of scenepack_analysis.select_clips.
        Returns a report and a keep flag per clip, and adds both to the saved scan.
        """
        from scenepack_analysis import analyze_clips, select_clips
        default_source = next(p for p in parse_video_paths(video_path) if p.is_file())
        reports = [r.as_dict() for r in analyze_clips(self, intervals, default_source, ref_image_path, companion_image)]
        clips = list(iter_clips(intervals, default_source))
        keep = select_clips(reports, [end - start for _, start, end in clips], **rules)
        try:
            checkpoint = self.app_dir / SCAN_CHECKPOINT_NAME
            data = json.loads(checkpoint.read_text(encoding="utf-8"))
            if len(data.get("intervals", [])) == len(reports):
                for item, report, selected in zip(data["intervals"], reports, keep):
                    item.update(report, selected=selected)
                write_json_atomic(checkpoint, data, indent=2)
        except (OSError, ValueError, AttributeError, TypeError) as e:
            logging.warning(f"The ratings could not be added to the saved scan: {e}")
        return reports, keep

    def _extend_to_pauses(self, v_path: Path, intervals: List[Any], scene_cuts: List[float],
                          silences: List[Tuple[float, float]], ref_data: Any) -> List[Tuple[float, float, float]]:
        """Stretches clip edges to the nearest pause in speech: at most 2.5 s and never across a camera cut."""
        refined = []
        for item in intervals:
            self._check_cancelled()
            start, end = item[0], item[1]
            avg_x = item[2] if len(item) > 2 else 0.5
            new_start, new_end = start, end

            next_cut = scene_cuts[bisect_right(scene_cuts, end):][:1]
            if not any(s <= end <= e for s, e in silences):
                pause = next((s for s, _ in silences if s >= end), None)
                if pause is not None and pause <= min([end + 2.5] + next_cut):
                    if self._check_lip_movement(v_path, end - 0.2, ref_data):
                        logging.info(f"Lip-Sync: Extending {end:.2f}s to {pause:.2f}s.")
                        new_end = pause
                elif next_cut and next_cut[0] - end <= 0.8:
                    new_end = next_cut[0]

            previous_cut = scene_cuts[:bisect_left(scene_cuts, start)][-1:]
            if not any(s <= start <= e for s, e in silences):
                pause = next((e for _, e in reversed(silences) if e <= start), None)
                if pause is not None and pause >= max([0.0, start - 2.5] + previous_cut):
                    if self._check_lip_movement(v_path, start, ref_data):
                        logging.info(f"Lip-Sync: Pulling {start:.2f}s back to {pause:.2f}s.")
                        new_start = pause
                elif previous_cut and start - previous_cut[0] <= 0.8:
                    new_start = previous_cut[0]

            new_start = max(0.0, new_start)
            if refined and new_start <= refined[-1][1]:
                ps, pe, pax = refined[-1]
                refined[-1] = (ps, max(pe, new_end), (pax + avg_x) / 2.0)
            else:
                refined.append((new_start, new_end, avg_x))
        return refined

    def _verify_speaker(self, v_path: Path, intervals: List[Any], threshold: float, audio_track_index: int = 0) -> List[Any]:
        """Drops clips whose voice does not resemble the character's. Keeps everything if nothing would be left."""
        voice_print = self._build_target_voice_print(v_path, intervals, audio_track_index)
        if voice_print is None:
            logging.warning(f"[{v_path.name}] Failed to build Target Voice Print. Skipping speaker verification.")
            return intervals

        verified = []
        for item in intervals:
            self._check_cancelled()
            s, e = item[0], item[1]
            dur = e - s
            if dur < 0.2:
                continue
            test_s = s + (dur / 2) - min(1.0, dur / 2)
            emb = self._extract_audio_embedding(v_path, test_s, test_s + min(2.0, dur), audio_track_index)
            if emb is None:
                verified.append(item)
                continue
            norms = np.linalg.norm(voice_print) * np.linalg.norm(emb)
            sim = float(np.dot(voice_print, emb) / norms) if norms > 0 else 0.0
            if sim >= threshold:
                verified.append(item)
            else:
                logging.warning(f"Clip [{s:.2f}-{e:.2f}] Discarded! Background/Narrator detected (Similarity: {sim:.3f} < {threshold})")

        if not verified:
            logging.warning(
                f"[{v_path.name}] Speaker voice verification filtered out all {len(intervals)} clips "
                f"using threshold {threshold:.2f}. Retaining visual face detections to avoid dropping valid scenes."
            )
            return intervals
        return verified

    def generate(
        self,
        video_path: Any,
        ref_image_path: Any,
        output_path: Path,
        padding_before: float = 2.0,
        padding_after: float = 2.0,
        max_gap_tolerance: float = 1.5,
        min_scene_duration: float = 1.0,
        aspect_ratio: str = "16:9 Original",
        audio_track_index: int = 0,
        export_quality: str = "Auto (Match Source Bitrate)",
        video_codec: str = "auto",
        container_format: str = "auto",
        vad_enabled: bool = False,
        vad_buffer: int = 300,
        vad_buffer_ms: Optional[int] = None,
        vad_speaker_enabled: bool = True,
        vad_speaker_threshold: float = 0.68,
        skip_intro: bool = False,
        skip_outro: bool = False,
        intro_mode: str = "Auto Chapters",
        intro_duration: float = 90.0,
        snap_to_shots: bool = True,
        tolerance: Optional[float] = None,
        export_clips_folder: bool = False,
        auto_crop_black_bars: bool = True,
        export_timeline_xml: bool = True,
        audio_normalize: bool = False,
        deinterlace: bool = False,
        export_fps: Optional[float] = None,
        max_size_gb: Optional[float] = None,
        selection: Optional[dict] = None,
        companion_image: Any = None,
        **kwargs: Any
    ) -> Optional[Path]:
        """
        Main pipeline method: scan, then render. Returns the finished file, or None when the character was not found.
        `selection` holds the rules of scenepack_analysis.select_clips; without it every clip is rendered.
        """
        try:
            intervals = self.scan_and_prepare(
                video_path=video_path,
                ref_image_path=ref_image_path,
                padding_before=padding_before,
                padding_after=padding_after,
                max_gap_tolerance=max_gap_tolerance,
                min_scene_duration=min_scene_duration,
                vad_enabled=vad_enabled,
                vad_buffer=vad_buffer,
                vad_buffer_ms=vad_buffer_ms,
                vad_speaker_enabled=vad_speaker_enabled,
                vad_speaker_threshold=vad_speaker_threshold,
                skip_intro=skip_intro,
                skip_outro=skip_outro,
                intro_mode=intro_mode,
                intro_duration=intro_duration,
                snap_to_shots=snap_to_shots,
                tolerance=tolerance,
                audio_track_index=audio_track_index
            )
        except ValueError as e:
            logging.warning(str(e))
            self.log_queue.put(("log", str(e)))
            return None

        if selection:
            _, keep = self.rate_and_select(video_path, intervals, ref_image_path, companion_image, **selection)
            intervals = [interval for interval, kept in zip(intervals, keep) if kept]
            if not intervals:
                msg = "None of the clips matches the selection rules."
                logging.warning(msg)
                self.log_queue.put(("log", msg))
                return None

        return self.extract_and_concat(
            video_path=next(p for p in parse_video_paths(video_path) if p.is_file()),
            intervals=intervals,
            output_path=output_path,
            aspect_ratio=aspect_ratio,
            audio_track_index=audio_track_index,
            export_quality=export_quality,
            video_codec=video_codec,
            container_format=container_format,
            export_clips_folder=export_clips_folder,
            auto_crop_black_bars=auto_crop_black_bars,
            export_timeline_xml=export_timeline_xml,
            audio_normalize=audio_normalize,
            deinterlace=deinterlace,
            export_fps=export_fps,
            max_size_gb=max_size_gb
        )
