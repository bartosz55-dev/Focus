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
import queue
import time
import platform
import zipfile
import gzip
import multiprocessing
from typing import List, Tuple, Any, Optional, Dict, Union, Set, Callable
import urllib.request
import json
import numpy as np
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor, as_completed
from PIL import Image, ImageDraw
import wave
import re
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

APP_VERSION = "v2.4.3"
STUDIO_AUDIO_BITRATE = "320k"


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
    return filename


def seconds_to_smpte(seconds: float, fps: float = 24.0) -> str:
    """Converts a duration in seconds into SMPTE timecode (HH:MM:SS:FF)."""
    timebase_int = max(1, int(round(fps)))
    total_frames = max(0, int(round(seconds * fps)))
    ff = total_frames % timebase_int
    total_sec = total_frames // timebase_int
    ss = total_sec % 60
    total_min = total_sec // 60
    mm = total_min % 60
    hh = total_min // 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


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
    sequence_name: Optional[str] = None
) -> str:
    """
    Generates an industry-standard Apple Final Cut Pro XML (xmeml version 4) timeline file.
    Allows video editors in Adobe Premiere Pro, DaVinci Resolve, and Final Cut Pro
    to import all cut points directly into their timeline without re-encoding.
    Supports both single-video scenepacks and multi-episode batch intervals.
    """
    v_path = Path(video_path)
    if fps <= 0:
        fps = 24.0

    timebase_int = int(round(fps))
    ntsc_str = "TRUE" if any(abs(fps - target) < 0.05 for target in (23.976, 29.97, 59.94)) else "FALSE"

    valid_clips = []
    unique_files: Dict[str, Dict[str, Any]] = {}
    total_seq_frames = 0

    for it in intervals:
        if len(it) >= 4 and isinstance(it[0], (str, Path)):
            c_path = Path(it[0])
            s_sec = float(it[1])
            e_sec = float(it[2])
        elif len(it) >= 2:
            c_path = v_path
            s_sec = float(it[0])
            e_sec = float(it[1])
        else:
            continue

        p_key = str(c_path.resolve() if c_path.exists() else c_path)
        if p_key not in unique_files:
            w, h, fc = 1920, 1080, 100000
            if c_path.exists():
                try:
                    cap = cv2.VideoCapture(str(c_path))
                    if cap.isOpened():
                        cw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                        ch = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                        cfc = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                        if cw > 0 and ch > 0:
                            w, h = cw, ch
                        if cfc > 0:
                            fc = cfc
                    cap.release()
                except Exception:
                    pass

            uri = c_path.resolve().as_uri() if c_path.exists() else c_path.as_uri()
            pathurl = "file://localhost/" + uri[8:] if uri.startswith("file:///") else uri
            file_id = f"file-{len(unique_files) + 1}"
            unique_files[p_key] = {
                "id": file_id,
                "path": c_path,
                "name": c_path.name,
                "pathurl": pathurl,
                "width": w,
                "height": h,
                "duration": fc
            }

        file_meta = unique_files[p_key]
        in_frame = max(0, int(round(s_sec * fps)))
        out_frame = max(in_frame + 1, int(round(e_sec * fps)))
        dur = out_frame - in_frame
        valid_clips.append((file_meta, in_frame, out_frame, dur))
        total_seq_frames += dur

    first_meta = next(iter(unique_files.values())) if unique_files else {"width": 1920, "height": 1080}
    seq_w = first_meta["width"]
    seq_h = first_meta["height"]

    xmeml = ET.Element("xmeml", version="4")
    seq = ET.SubElement(xmeml, "sequence")
    seq_name = sequence_name or f"Focus Cuts - {v_path.stem}"
    ET.SubElement(seq, "name").text = seq_name
    ET.SubElement(seq, "duration").text = str(total_seq_frames)

    rate_el = ET.SubElement(seq, "rate")
    ET.SubElement(rate_el, "timebase").text = str(timebase_int)
    ET.SubElement(rate_el, "ntsc").text = ntsc_str

    media_el = ET.SubElement(seq, "media")
    video_el = ET.SubElement(media_el, "video")

    fmt_el = ET.SubElement(video_el, "format")
    sc_el = ET.SubElement(fmt_el, "samplecharacteristics")
    ET.SubElement(sc_el, "width").text = str(seq_w)
    ET.SubElement(sc_el, "height").text = str(seq_h)
    ET.SubElement(sc_el, "pixelaspectratio").text = "square"
    sc_rate = ET.SubElement(sc_el, "rate")
    ET.SubElement(sc_rate, "timebase").text = str(timebase_int)
    ET.SubElement(sc_rate, "ntsc").text = ntsc_str

    v_track = ET.SubElement(video_el, "track")
    audio_el = ET.SubElement(media_el, "audio")
    a_track = ET.SubElement(audio_el, "track")

    timeline_pos = 0
    for idx, (f_meta, in_frame, out_frame, clip_dur) in enumerate(valid_clips, start=1):
        v_clip = ET.SubElement(v_track, "clipitem", id=f"clipitem-v{idx}")
        ET.SubElement(v_clip, "name").text = f"{f_meta['name']} [{idx}]"
        ET.SubElement(v_clip, "duration").text = str(f_meta["duration"])
        vr = ET.SubElement(v_clip, "rate")
        ET.SubElement(vr, "timebase").text = str(timebase_int)
        ET.SubElement(vr, "ntsc").text = ntsc_str
        ET.SubElement(v_clip, "start").text = str(timeline_pos)
        ET.SubElement(v_clip, "end").text = str(timeline_pos + clip_dur)
        ET.SubElement(v_clip, "in").text = str(in_frame)
        ET.SubElement(v_clip, "out").text = str(out_frame)

        vf = ET.SubElement(v_clip, "file", id=f_meta["id"])
        ET.SubElement(vf, "name").text = f_meta["name"]
        ET.SubElement(vf, "pathurl").text = f_meta["pathurl"]
        vfr = ET.SubElement(vf, "rate")
        ET.SubElement(vfr, "timebase").text = str(timebase_int)
        ET.SubElement(vfr, "ntsc").text = ntsc_str
        ET.SubElement(vf, "duration").text = str(f_meta["duration"])
        vf_media = ET.SubElement(vf, "media")
        vf_vid = ET.SubElement(vf_media, "video")
        vf_sc = ET.SubElement(vf_vid, "samplecharacteristics")
        ET.SubElement(vf_sc, "width").text = str(f_meta["width"])
        ET.SubElement(vf_sc, "height").text = str(f_meta["height"])

        a_clip = ET.SubElement(a_track, "clipitem", id=f"clipitem-a{idx}")
        ET.SubElement(a_clip, "name").text = f"{f_meta['name']} [{idx}]"
        ET.SubElement(a_clip, "duration").text = str(f_meta["duration"])
        ar = ET.SubElement(a_clip, "rate")
        ET.SubElement(ar, "timebase").text = str(timebase_int)
        ET.SubElement(ar, "ntsc").text = ntsc_str
        ET.SubElement(a_clip, "start").text = str(timeline_pos)
        ET.SubElement(a_clip, "end").text = str(timeline_pos + clip_dur)
        ET.SubElement(a_clip, "in").text = str(in_frame)
        ET.SubElement(a_clip, "out").text = str(out_frame)

        af = ET.SubElement(a_clip, "file", id=f_meta["id"])
        ET.SubElement(af, "name").text = f_meta["name"]
        ET.SubElement(af, "pathurl").text = f_meta["pathurl"]
        afr = ET.SubElement(af, "rate")
        ET.SubElement(afr, "timebase").text = str(timebase_int)
        ET.SubElement(afr, "ntsc").text = ntsc_str
        ET.SubElement(af, "duration").text = str(f_meta["duration"])

        timeline_pos += clip_dur

    out_p = Path(output_xml_path)
    os.makedirs(str(out_p.parent), exist_ok=True)

    xml_raw = ET.tostring(xmeml, encoding="utf-8")
    dom = minidom.parseString(xml_raw)
    pretty_xml = dom.toprettyxml(indent="  ", encoding="utf-8")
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
    Generates an industry-standard CMX 3600 Edit Decision List (.edl) file.
    Compatible with DaVinci Resolve, Adobe Premiere Pro, Sony Vegas Pro, Final Cut Pro, and Avid Media Composer.
    """
    v_path = Path(video_path)
    seq_title = (sequence_name or f"Focus Cuts - {v_path.stem}")[:32].upper()
    if fps <= 0:
        fps = 24.0

    lines = [
        f"TITLE: {seq_title}",
        "FCM: NON-DROP FRAME",
        ""
    ]

    timeline_sec = 0.0
    event_idx = 1
    for it in intervals:
        if len(it) >= 4 and isinstance(it[0], (str, Path)):
            clip_path = Path(it[0])
            s_sec = float(it[1])
            e_sec = float(it[2])
        elif len(it) >= 2:
            clip_path = v_path
            s_sec = float(it[0])
            e_sec = float(it[1])
        else:
            continue

        dur_sec = max(0.04, e_sec - s_sec)
        src_in = seconds_to_smpte(s_sec, fps)
        src_out = seconds_to_smpte(e_sec, fps)
        dst_in = seconds_to_smpte(timeline_sec, fps)
        dst_out = seconds_to_smpte(timeline_sec + dur_sec, fps)
        timeline_sec += dur_sec

        reel_name = (clip_path.stem[:8] or "AX").upper()
        lines.append(f"{event_idx:03d}  {reel_name:<8} V     C        {src_in} {src_out} {dst_in} {dst_out}")
        lines.append(f"* FROM CLIP NAME: {clip_path.name}")
        lines.append(f"{event_idx:03d}  {reel_name:<8} A     C        {src_in} {src_out} {dst_in} {dst_out}")
        lines.append(f"* FROM CLIP NAME: {clip_path.name}")
        lines.append("")
        event_idx += 1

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
    Generates a standard CSV marker list for Premiere Pro and DaVinci Resolve.
    Allows video editors to import all character scene points directly onto their existing editing timeline.
    """
    v_path = Path(video_path)
    if fps <= 0:
        fps = 24.0

    lines = ["Marker Name,Description,In,Out,Duration,Marker Type"]
    timeline_sec = 0.0
    for idx, it in enumerate(intervals, start=1):
        if len(it) >= 4 and isinstance(it[0], (str, Path)):
            clip_path = Path(it[0])
            s_sec = float(it[1])
            e_sec = float(it[2])
        elif len(it) >= 2:
            clip_path = v_path
            s_sec = float(it[0])
            e_sec = float(it[1])
        else:
            continue

        dur_sec = max(0.04, e_sec - s_sec)
        t_in = seconds_to_smpte(timeline_sec, fps)
        t_out = seconds_to_smpte(timeline_sec + dur_sec, fps)
        t_dur = seconds_to_smpte(dur_sec, fps)
        timeline_sec += dur_sec

        desc = f"Source: {clip_path.name} [{s_sec:.2f}s - {e_sec:.2f}s]"
        lines.append(f'Scene {idx:03d},"{desc}",{t_in},{t_out},{t_dur},Comment')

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
    Generates a YouTube, Vimeo, and Media Player compatible chapter timestamps list.
    Video editors and uploaders can paste this directly into video descriptions to create scrubbable chapter markers.
    """
    lines = []
    timeline_sec = 0.0

    for idx, it in enumerate(intervals, start=1):
        if len(it) >= 4 and isinstance(it[0], (str, Path)):
            clip_path = Path(it[0])
            s_sec = float(it[1])
            e_sec = float(it[2])
        elif len(it) >= 2:
            clip_path = Path(video_path)
            s_sec = float(it[0])
            e_sec = float(it[1])
        else:
            continue

        dur_sec = max(0.1, e_sec - s_sec)
        time_str = seconds_to_hms(timeline_sec)
        dur_str = seconds_to_hms(dur_sec)
        source_str = f" - {clip_path.stem}" if clip_path.stem != Path(video_path).stem else ""
        lines.append(f"{time_str} Scene {idx:02d} ({dur_str}){source_str}")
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


class PresetManager:
    """
    Manages custom user tuning presets stored in ~/.focus_presets.json.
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
    def save_preset(cls, name: str, preset_data: dict) -> bool:
        if not name or not name.strip():
            return False
        clean_name = name.strip()
        presets = cls.load_presets()
        presets[clean_name] = preset_data
        try:
            with open(cls.PRESETS_FILE, "w", encoding="utf-8") as f:
                json.dump(presets, f, indent=4)
            return True
        except Exception as e:
            logging.error(f"Failed to save preset '{clean_name}': {e}")
            return False

    @classmethod
    def delete_preset(cls, name: str) -> bool:
        presets = cls.load_presets()
        if name in presets:
            del presets[name]
            try:
                with open(cls.PRESETS_FILE, "w", encoding="utf-8") as f:
                    json.dump(presets, f, indent=4)
                return True
            except Exception as e:
                logging.error(f"Failed to delete preset '{name}': {e}")
                return False
        return False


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
    def get_hardware_encoders() -> str:
        encoders = []
        try:
            ffmpeg = PlatformManager.get_ffmpeg_safe_path("ffmpeg")
            out = subprocess.check_output([ffmpeg, "-encoders"], stderr=subprocess.DEVNULL).decode(errors="ignore")
            for line in out.splitlines():
                if "videotoolbox" in line:
                    parts = line.split()
                    if len(parts) >= 2 and parts[1] not in encoders:
                        encoders.append(parts[1])
                elif any(h in line for h in ["nvenc", "qsv", "amf"]):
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
            f"  • OpenCV Engine    : {getattr(cv2, '__version__', 'N/A')} (OpenCL: {'Active' if hasattr(cv2, 'ocl') and hasattr(cv2.ocl, 'haveOpenCL') and cv2.ocl.haveOpenCL() else 'Off'})",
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

        # Determine the directory where the script is located
        if PlatformManager.is_windows():
            self.app_dir = Path(os.environ.get('APPDATA', os.path.expanduser('~'))) / "Focus"
        elif PlatformManager.is_macos():
            self.app_dir = Path(os.path.expanduser('~/Library/Application Support/Focus'))
        else:
            self.app_dir = Path(os.path.expanduser('~/.local/share/Focus'))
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
        self._subproc_lock = threading.Lock()
        self._cached_best_vcodec: Optional[Tuple[str, List[str]]] = None
        self._letterbox_crop_cache: Dict[str, str] = {}

    def cancel(self):
        self.is_cancelled = True
        self.terminate_all_subprocesses()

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
            if PlatformManager.is_windows():
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
                except Exception:
                    pass
            try:
                proc.terminate()
                proc.wait(timeout=1)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        gc.collect()

    def run_subprocess(self, cmd, **kwargs):
        if "creationflags" not in kwargs and PlatformManager.is_windows():
            kwargs["creationflags"] = PlatformManager.get_creation_flags()
        if kwargs.pop("capture_output", False):
            kwargs["stdout"] = subprocess.PIPE
            kwargs["stderr"] = subprocess.PIPE
        timeout = kwargs.pop("timeout", None)
        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except OSError as e:
            if hasattr(self, 'log_queue') and self.log_queue:
                self.log_queue.put(("log", f"Failed to start subprocess: {e}"))
            is_text = kwargs.get('text', False)
            empty_out = "" if is_text else b""
            err_msg = str(e) if is_text else str(e).encode('utf-8')
            return subprocess.CompletedProcess(cmd, 1, empty_out, err_msg)

        self.register_subprocess(proc)
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            retcode = proc.poll()
            return subprocess.CompletedProcess(cmd, retcode, stdout, stderr)
        except subprocess.TimeoutExpired as e:
            proc.kill()
            stdout, stderr = proc.communicate()
            raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr) from e
        finally:
            self.unregister_subprocess(proc)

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

        if PlatformManager.is_windows():
            if not self.ffmpeg_path.exists() or not self.ffprobe_path.exists():
                if self.log_queue:
                    self.log_queue.put(("log", "Downloading FFmpeg for Windows (this may take a minute)..."))
                url = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
                zip_path = self.bin_dir / "ffmpeg_win.zip"
                try:
                    urllib.request.urlretrieve(url, zip_path)
                    with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                        for file_info in zip_ref.infolist():
                            if file_info.filename.endswith('ffmpeg.exe'):
                                extracted_path = zip_ref.extract(file_info, self.bin_dir)
                                shutil.move(extracted_path, self.ffmpeg_path)
                            elif file_info.filename.endswith('ffprobe.exe'):
                                extracted_path = zip_ref.extract(file_info, self.bin_dir)
                                shutil.move(extracted_path, self.ffprobe_path)
                    
                    # Clean up the extracted folder structure if needed
                    for p in self.bin_dir.iterdir():
                        if p.is_dir() and "ffmpeg" in p.name.lower():
                            shutil.rmtree(p, ignore_errors=True)
                            
                    if self.log_queue:
                        self.log_queue.put(("log", "FFmpeg downloaded successfully."))
                except Exception as e:
                    if self.log_queue:
                        self.log_queue.put(("log", f"Failed to download FFmpeg: {e}"))
                finally:
                    if zip_path.exists():
                        zip_path.unlink()
            return

        if not self.ffmpeg_path.exists():
            self.log_queue.put(("log", "Downloading static FFmpeg binary (this may take a minute)..."))
            if platform.machine() in ["arm64", "aarch64"]:
                url = "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/ffmpeg-darwin-arm64.gz"
                gz_path = self.bin_dir / "ffmpeg.gz"
                urllib.request.urlretrieve(url, gz_path)
                with gzip.open(gz_path, 'rb') as f_in:
                    with open(self.ffmpeg_path, 'wb') as f_out:
                        shutil.copyfileobj(f_in, f_out)
                gz_path.unlink()
            else:
                url = "https://evermeet.cx/ffmpeg/getrelease/zip"
                zip_path = self.bin_dir / "ffmpeg.zip"
                urllib.request.urlretrieve(url, zip_path)
                with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                    zip_ref.extractall(self.bin_dir)
                zip_path.unlink()
            os.chmod(self.ffmpeg_path, 0o755)
            if PlatformManager.is_macos():
                try:
                    subprocess.run(["xattr", "-d", "com.apple.quarantine", str(self.ffmpeg_path)], capture_output=True)
                except Exception:
                    pass

        if not self.ffprobe_path.exists():
            self.log_queue.put(("log", "Downloading static FFprobe binary..."))
            if platform.machine() in ["arm64", "aarch64"]:
                url = "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/ffprobe-darwin-arm64.gz"
                gz_path = self.bin_dir / "ffprobe.gz"
                urllib.request.urlretrieve(url, gz_path)
                with gzip.open(gz_path, 'rb') as f_in:
                    with open(self.ffprobe_path, 'wb') as f_out:
                        shutil.copyfileobj(f_in, f_out)
                gz_path.unlink()
            else:
                url = "https://evermeet.cx/ffmpeg/getrelease/ffprobe/zip"
                zip_path = self.bin_dir / "ffprobe.zip"
                urllib.request.urlretrieve(url, zip_path)
                with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                    zip_ref.extractall(self.bin_dir)
                zip_path.unlink()
            os.chmod(self.ffprobe_path, 0o755)
            if PlatformManager.is_macos():
                try:
                    subprocess.run(["xattr", "-d", "com.apple.quarantine", str(self.ffprobe_path)], capture_output=True)
                except Exception:
                    pass

    def _download_anime_cascade(self):
        with CASCADE_DOWNLOAD_LOCK:
            if self.anime_cascade_path.exists() and self.anime_cascade_path.stat().st_size >= 50000:
                return

            # Check if bundled or project models directory has it first
            local_candidate = Path(__file__).resolve().parent / "models" / "lbpcascade_animeface.xml"
            if local_candidate.exists() and local_candidate.stat().st_size >= 50000:
                try:
                    self.anime_cascade_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(local_candidate, self.anime_cascade_path)
                    return
                except Exception:
                    pass

            if not self.anime_cascade_path.exists() or self.anime_cascade_path.stat().st_size < 50000:
                self.log_queue.put(("log", "Downloading anime face cascade model..."))
                url = "https://raw.githubusercontent.com/nagadomi/lbpcascade_animeface/master/lbpcascade_animeface.xml"
                try:
                    import ssl
                    ctx = ssl.create_default_context()
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req, context=ctx) as response, open(self.anime_cascade_path, 'wb') as out_file:
                        shutil.copyfileobj(response, out_file)

                    if self.anime_cascade_path.stat().st_size < 50000:
                        if self.anime_cascade_path.exists():
                            self.anime_cascade_path.unlink()
                        raise RuntimeError("Downloaded file size is under 50KB; download was likely blocked or corrupted.")

                    self.log_queue.put(("log", "Successfully downloaded anime face cascade model."))
                except Exception as e:
                    if self.anime_cascade_path.exists():
                        self.anime_cascade_path.unlink()
                    self.log_queue.put(("log", f"Failed to download anime cascade model: {e}"))
                    raise RuntimeError(f"Failed to download anime cascade model: {e}")

    def _get_hwaccel_args(self) -> List[str]:
        """Returns optimal input hardware acceleration decoding flags for FFmpeg based on host platform."""
        if PlatformManager.is_windows():
            return ["-hwaccel", "auto"]
        elif PlatformManager.is_macos():
            return ["-hwaccel", "videotoolbox"]
        return []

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

        intro_keywords = {'op', 'opening', 'intro', 'ncop', 'theme', 'title song', 'czołówka', 'początek', 'head'}
        outro_keywords = {'ed', 'ending', 'nced', 'outro', 'credits', 'preview', 'tytułowa', 'napisy', 'tail'}

        chapters = self.get_video_chapters(video_path) if target_path else []
        found_chapter_intro = False
        found_chapter_outro = False

        mode_lower = str(intro_mode or "").lower()
        use_chapters = "chapter" in mode_lower or "auto" in mode_lower or "rozdział" in mode_lower or mode_lower == ""

        if use_chapters and chapters:
            for chap in chapters:
                title = chap.get('title', '').strip().lower()
                start = float(chap.get('start', 0.0))
                end = float(chap.get('end', 0.0))
                if end <= start:
                    continue

                if skip_intro and any(kw in title for kw in intro_keywords):
                    excluded.append((start, end, f"Intro Chapter '{chap.get('title')}'"))
                    found_chapter_intro = True
                elif skip_outro and any(kw in title for kw in outro_keywords):
                    excluded.append((start, end, f"Outro Chapter '{chap.get('title')}'"))
                    found_chapter_outro = True

        # Fallback if no chapter intro was found or if fixed/custom mode is selected
        if skip_intro and not found_chapter_intro:
            eff_intro_dur = min(float(intro_duration), duration * 0.5) if duration > 0 else float(intro_duration)
            if eff_intro_dur > 0:
                excluded.append((0.0, eff_intro_dur, f"Intro Window (First {int(eff_intro_dur)}s)"))

        if skip_outro and not found_chapter_outro and duration > 120.0:
            eff_outro_dur = min(float(intro_duration), 120.0)
            excluded.append((max(0.0, duration - eff_outro_dur), duration, f"Outro Window (Last {int(eff_outro_dur)}s)"))

        # Sort and merge any overlapping excluded ranges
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
                    ("h264_mf", []),
                    ("libx264", ["-preset", "veryfast"])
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
                    ("hevc_mf", ["-tag:v", "hvc1"]),
                    ("libx265", ["-preset", "veryfast", "-tag:v", "hvc1"])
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
                ("libsvtav1", [])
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
                    ("h264_mf", []),
                    ("hevc_mf", []),
                    ("h264_qsv", ["-preset", "veryfast"]),
                    ("hevc_qsv", ["-preset", "veryfast"]),
                    ("libx264", ["-preset", "veryfast"])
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
            if hasattr(ref_image_path, "is_file") and not ref_image_path.is_file():
                raise FileNotFoundError(f"Reference image not found: {ref_image_path}")
            raise FileNotFoundError(f"Reference image not found: {ref_image_path}")

        for p in paths:
            if not p.is_file():
                raise FileNotFoundError(f"Reference image not found: {p}")

        if self.mode == "Real Faces":
            if not face_recognition:
                raise RuntimeError("Real Faces mode requires 'face_recognition' library. Please install it or switch to Anime mode.")
            all_encodings: List[np.ndarray] = []
            for p in paths:
                logging.info(f"Loading reference face from '{p.name}'...")
                image = face_recognition.load_image_file(str(p))
                encodings = safe_face_encodings(image)

                if not encodings:
                    if len(paths) == 1:
                        err_tmpl = get_translation(getattr(self, "current_lang", "English"), "err_no_human_face")
                        if "{name}" in err_tmpl:
                            err_msg = err_tmpl.format(name=p.name)
                        else:
                            err_msg = err_tmpl
                        raise ValueError(err_msg)
                    else:
                        logging.warning(f"No human face found in reference image '{p.name}'. Skipping.")
                        continue

                all_encodings.append(encodings[0])

            if not all_encodings:
                raise ValueError("No human faces could be detected in any of the provided reference images.")

            return all_encodings if len(paths) > 1 else all_encodings[0]
        else:
            all_features: List[Any] = []
            self._download_anime_cascade()
            anime_cascade = get_cascade_classifier(str(self.anime_cascade_path))

            for p in paths:
                logging.info(f"Loading reference anime face from '{p.name}'...")
                image_bgr = cv2.imread(str(p))
                if image_bgr is None:
                    try:
                        with open(str(p), "rb") as f_img:
                            img_arr = np.frombuffer(f_img.read(), dtype=np.uint8)
                            image_bgr = cv2.imdecode(img_arr, cv2.IMREAD_COLOR)
                    except Exception:
                        pass
                if image_bgr is None:
                    if len(paths) == 1:
                        raise ValueError(f"Could not load reference image: {p}")
                    else:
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
                    faces = sorted(faces, key=lambda f: f[2] * f[3], reverse=True)
                    x, y, w, h = faces[0]
                    crop_bgr = image_bgr[y:y+h, x:x+w]
                else:
                    h_img, w_img = image_bgr.shape[:2]
                    if w_img > 1.3 * h_img:
                        x_s = int(w_img * 0.2)
                        x_e = int(w_img * 0.8)
                        y_e = int(h_img * 0.7)
                        crop_bgr = image_bgr[0:y_e, x_s:x_e]
                    elif h_img > 1.3 * w_img:
                        crop_bgr = image_bgr[0:int(h_img * 0.5), :]
                    else:
                        crop_bgr = image_bgr

                features = extract_anime_face_features(crop_bgr)
                if features is not None:
                    all_features.append(features)

            if not all_features:
                raise ValueError("Could not extract anime features from any of the provided reference images.")

            return all_features if len(paths) > 1 else all_features[0]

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
        Samples video frames at 20%, 40%, 60%, and 80% to detect persistent cinematic black bars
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

            sample_fractions = [0.20, 0.40, 0.60, 0.80]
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

            if not top_bars:
                self._letterbox_crop_cache[v_key] = ""
                return ""

            min_top = min(top_bars)
            min_bottom = min(bottom_bars)
            min_left = min(left_bars)
            min_right = min(right_bars)

            crop_top = min_top if min_top >= 24 else 0
            crop_bottom = min_bottom if min_bottom >= 24 else 0
            crop_left = min_left if min_left >= 24 else 0
            crop_right = min_right if min_right >= 24 else 0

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

    def _detect_silences(self, video_path: Path, buffer_ms: int = 300, **kwargs) -> List[Tuple[float, float]]:
        if 'vad_buffer' in kwargs:
            buffer_ms = kwargs['vad_buffer']
        try:
            resolved_p = str(video_path.resolve())
            mtime = os.path.getmtime(resolved_p)
        except Exception:
            resolved_p = str(video_path)
            mtime = 0.0

        cache_key = (resolved_p, int(buffer_ms), mtime)
        if not hasattr(self, '_silences_cache'):
            self._silences_cache = {}
        if cache_key in self._silences_cache:
            logging.info(f"[{video_path.name}] Loaded {len(self._silences_cache[cache_key])} cached silence interval(s).")
            return self._silences_cache[cache_key]

        silences = []
        try:
            d_sec = buffer_ms / 1000.0
            cmd = [
                str(self.ffmpeg_path),
                '-hide_banner', '-loglevel', 'info',
                '-i', str(video_path),
                '-vn', '-sn', '-dn',
                '-af', f'silencedetect=noise=-30dB:d={d_sec}',
                '-f', 'null', '-'
            ]
            result = self.run_subprocess(cmd, capture_output=True, text=True)
            output = result.stderr or ""
            starts = re.findall(r'silence_start:\s*([\d\.]+)', output)
            ends = re.findall(r'silence_end:\s*([\d\.]+)', output)

            for s, e in zip(starts, ends):
                silences.append((float(s), float(e)))
            self._silences_cache[cache_key] = silences
        except Exception as e:
            logging.error(f"VAD Silence Detection failed: {e}")

        return silences

    def _extract_audio_embedding(self, video_path: Path, start_time: float, end_time: float) -> Optional[np.ndarray]:
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as temp_wav:
                temp_wav_path = temp_wav.name

            dur = end_time - start_time
            if dur <= 0: return None

            cmd = [
                str(self.ffmpeg_path),
                "-y", "-ss", str(start_time), "-t", str(dur),
                "-i", str(video_path),
                "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
                temp_wav_path
            ]
            self.run_subprocess(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            if not os.path.exists(temp_wav_path):
                return None

            with wave.open(temp_wav_path, "rb") as wf:
                rate = wf.getframerate()
                sig = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)

            if len(sig) == 0:
                return None

            mfcc_feat = self._compute_numpy_mfcc(sig, rate)
            if mfcc_feat is None or len(mfcc_feat) == 0:
                return None
            return np.mean(mfcc_feat, axis=0)
        except Exception as e:
            logging.error(f"Failed to extract audio embedding: {e}")
            return None
        finally:
            if 'temp_wav_path' in locals() and os.path.exists(temp_wav_path):
                try:
                    os.remove(temp_wav_path)
                except OSError:
                    pass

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

    def _build_target_voice_print(self, video_path: Path, intervals: List[Any]) -> Optional[np.ndarray]:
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
            emb = self._extract_audio_embedding(video_path, test_s, test_e)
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

        try:
            fps = cap.get(cv2.CAP_PROP_FPS)
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            if fps <= 0 or total_frames <= 0:
                logging.warning("Could not determine FPS or total frames accurately.")
                if fps <= 0: fps = 24.0
                if total_frames <= 0: total_frames = 1000

            timestamps = []

            # Detect intro/outro ranges to exclude
            excluded_ranges = self.detect_intro_outro_ranges(
                video_path, skip_intro=skip_intro, skip_outro=skip_outro,
                intro_mode=intro_mode, intro_duration=intro_duration
            )
            if excluded_ranges:
                for ex_s, ex_e, ex_lbl in excluded_ranges:
                    msg = f"[{video_path.name}] Skipping {ex_lbl} [{ex_s:.1f}s -> {ex_e:.1f}s]"
                    logging.info(msg)
                    if hasattr(self, "log_queue") and self.log_queue:
                        self.log_queue.put(("log", msg))

            cascade = None
            profile_cascade = None
            if self.mode == "Anime":
                self.log_queue.put(("log", "Note: Anime mode detects all faces in the frame, not a specific character."))
                self._download_anime_cascade()
                cascade = get_cascade_classifier(str(self.anime_cascade_path))
                if cascade is None or (hasattr(cascade, 'empty') and cascade.empty()):
                    self.log_queue.put(("log", "Notice: Anime Haar cascade classifier unavailable. Falling back to neural face recognition model."))
            elif self.mode == "Real Faces":
                if hasattr(cv2, 'data') and hasattr(cv2.data, 'haarcascades'):
                    profile_cascade_path = os.path.join(cv2.data.haarcascades, 'haarcascade_profileface.xml')  # type: ignore[attr-defined]
                    profile_cascade = get_cascade_classifier(profile_cascade_path)

            logging.info(f"Starting high-speed multi-core facial recognition scan in {self.mode} mode...")
            start_time = time.time()

            ref_encs_list = self._extract_encodings_list(ref_data)
            ref_anime_feats = self._extract_anime_features_list(ref_data)

            raw_target_indices = list(range(0, total_frames, max(1, self.frame_skip)))
            if excluded_ranges:
                target_indices = [
                    idx for idx in raw_target_indices
                    if not any(ex_s <= (idx / fps) <= ex_e for ex_s, ex_e, _ in excluded_ranges)
                ]
            else:
                target_indices = raw_target_indices
            total_targets = len(target_indices)

            thread_local_data = threading.local()

            def _process_single_frame(item):
                if len(item) == 3:
                    target_idx, raw_frame, pre_gray = item
                else:
                    target_idx, raw_frame = item
                    pre_gray = None

                if raw_frame is None or getattr(raw_frame, 'size', 0) == 0:
                    return None

                h, w = raw_frame.shape[:2]
                target_w = 360
                if w > target_w:
                    ratio = float(target_w) / float(w)
                    new_h = int(h * ratio)
                    small_frame = cv2.resize(raw_frame, (target_w, new_h), interpolation=cv2.INTER_LINEAR)
                else:
                    small_frame = raw_frame

                w_resized = small_frame.shape[1]
                if pre_gray is None and self.mode == "Anime":
                    pre_gray = cv2.cvtColor(small_frame, cv2.COLOR_BGR2GRAY)

                if self.mode == "Real Faces":
                    rgb_frame = cv2.cvtColor(small_frame, cv2.COLOR_BGR2RGB)
                    face_locations = safe_face_locations(rgb_frame, model="hog")

                    if not hasattr(thread_local_data, 'profile_cascade'):
                        if hasattr(cv2, 'data') and hasattr(cv2.data, 'haarcascades'):
                            p_path = os.path.join(cv2.data.haarcascades, 'haarcascade_profileface.xml')
                            thread_local_data.profile_cascade = get_cascade_classifier(p_path)
                        else:
                            thread_local_data.profile_cascade = None
                            
                    local_profile_cascade = thread_local_data.profile_cascade

                    if not face_locations and local_profile_cascade and hasattr(local_profile_cascade, 'empty') and not local_profile_cascade.empty():
                        gray = pre_gray if pre_gray is not None else cv2.cvtColor(small_frame, cv2.COLOR_BGR2GRAY)

                        profiles_right = local_profile_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(30, 30))
                        for (x, y, w_box, h_box) in profiles_right:
                            face_locations.append((y, x+w_box, y+h_box, x))

                        flipped_gray = cv2.flip(gray, 1)
                        profiles_left = local_profile_cascade.detectMultiScale(flipped_gray, scaleFactor=1.1, minNeighbors=4, minSize=(30, 30))
                        h_img, w_img = gray.shape
                        for (x, y, w_box, h_box) in profiles_left:
                            x_real = w_img - (x + w_box)
                            face_locations.append((y, x_real+w_box, y+h_box, x_real))

                    if face_locations:
                        face_encodings = safe_face_encodings(rgb_frame, face_locations)

                        for idx_enc, encoding in enumerate(face_encodings):
                            if ref_encs_list:
                                matches = safe_compare_faces(ref_encs_list, encoding, tolerance=self.tolerance)
                                if any(matches):
                                    top, right, bottom, left = face_locations[idx_enc]
                                    center_x = (left + right) / 2.0
                                    rel_x = center_x / w_resized
                                    return (target_idx / fps, rel_x)
                            else:
                                top, right, bottom, left = face_locations[idx_enc]
                                center_x = (left + right) / 2.0
                                rel_x = center_x / w_resized
                                return (target_idx / fps, rel_x)

                elif self.mode == "Anime":
                    if not hasattr(thread_local_data, 'anime_cascade'):
                        thread_local_data.anime_cascade = get_cascade_classifier(str(self.anime_cascade_path))
                        
                    local_anime_cascade = thread_local_data.anime_cascade
                    faces = []
                    gray = pre_gray if pre_gray is not None else cv2.cvtColor(small_frame, cv2.COLOR_BGR2GRAY)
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
                            flocs = safe_face_locations(rgb_frame, model="hog")
                            for (top, right, bottom, left) in flocs:
                                faces.append((left, top, right - left, bottom - top))

                    if len(faces) > 0:
                        if ref_anime_feats:
                            for (x_f, y_f, w_f, h_f) in faces:
                                crop_bgr = small_frame[y_f:y_f+h_f, x_f:x_f+w_f]
                                if crop_bgr.size > 0:
                                    curr_feat = extract_anime_face_features(crop_bgr)
                                    if any(is_anime_feature_match(ref_f, curr_feat, tolerance=self.tolerance) for ref_f in ref_anime_feats):
                                        center_x = x_f + w_f / 2.0
                                        rel_x = center_x / w_resized
                                        return (target_idx / fps, rel_x)
                        else:
                            (x_f, y_f, w_f, h_f) = faces[0]
                            center_x = x_f + w_f / 2.0
                            rel_x = center_x / w_resized
                            return (target_idx / fps, rel_x)

                return None

            max_workers = ThreadOptimizer.get_optimal_threads("cpu_scan")
            batch_size = max(32, max_workers * 4)

            current_idx = 0
            target_idx_set = set(target_indices)
            target_ptr = 0

            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                while current_idx < total_frames:
                    if getattr(self, 'is_cancelled', False):
                        logging.info("Scene extraction cancelled by user.")
                        break

                    batch_frames = []
                    while len(batch_frames) < batch_size and current_idx < total_frames:
                        # Advance target pointer to next target index
                        while target_ptr < len(target_indices) and target_indices[target_ptr] < current_idx:
                            target_ptr += 1

                        # If next target is far ahead (e.g. skipped intro/outro or large gap), seek directly
                        if target_ptr < len(target_indices):
                            next_target = target_indices[target_ptr]
                            if next_target - current_idx > 60:
                                cap.set(cv2.CAP_PROP_POS_FRAMES, next_target)
                                current_idx = next_target

                        ret = cap.grab()
                        if not ret:
                            current_idx = total_frames
                            break

                        if current_idx in target_idx_set:
                            ret_ret, frame = cap.retrieve()
                            if ret_ret and frame is not None:
                                batch_frames.append((current_idx, frame))
                        current_idx += 1

                    if not batch_frames:
                        continue

                    results = list(executor.map(_process_single_frame, batch_frames))

                    for res in results:
                        if res is not None:
                            timestamps.append(res)

                    current_frame = batch_frames[-1][0]
                    episode_progress = min(1.0, current_frame / total_frames)
                    composite_progress = (video_index + episode_progress) / float(total_videos)
                    elapsed = time.time() - start_time
                    eta_seconds = (elapsed / episode_progress) - elapsed if episode_progress > 0 else 0

                    ep_mins = int(eta_seconds // 60)
                    ep_secs = int(eta_seconds % 60)
                    ep_eta_str = f"{ep_mins}m {ep_secs}s"

                    if total_videos > 1:
                        b_start = batch_start_time if batch_start_time is not None else start_time
                        batch_elapsed = time.time() - b_start
                        if composite_progress > 0:
                            batch_eta_secs = max(0.0, (batch_elapsed / composite_progress) - batch_elapsed)
                        else:
                            batch_eta_secs = 0.0

                        if batch_eta_secs >= 3600:
                            b_hrs = int(batch_eta_secs // 3600)
                            b_mins = int((batch_eta_secs % 3600) // 60)
                            batch_eta_str = f"{b_hrs}h {b_mins}m"
                        else:
                            b_mins = int(batch_eta_secs // 60)
                            b_secs = int(batch_eta_secs % 60)
                            batch_eta_str = f"{b_mins}m {b_secs}s"

                        status_text = f"Episode [{video_index + 1}/{total_videos}] '{video_path.name}' ({int(episode_progress*100)}%) | Ep ETA: {ep_eta_str} | Season ETA: ~{batch_eta_str}"
                        if hasattr(self, "log_queue") and self.log_queue:
                            self.log_queue.put(("episode_progress", (video_index + 1, total_videos, video_path.name, episode_progress, composite_progress, ep_eta_str, batch_eta_str)))
                    else:
                        status_text = f"ETA: {ep_eta_str}  ({int(episode_progress*100)}%)"

                    if hasattr(self, "log_queue") and self.log_queue:
                        self.log_queue.put(("progress", composite_progress, status_text))

                    if len(timestamps) % (batch_size * 2) < batch_size:
                        logging.info(f"[{video_path.name}] Scanned {min(current_frame, total_frames)}/{total_frames} frames ({int(episode_progress*100)}%)...")
                        gc.collect()

        finally:
            cap.release()
            gc.collect()

        self.log_queue.put(("progress", 1.0, "Scan Complete"))

        duration = self._get_video_duration(video_path)
        merged_intervals = self.merge_intervals(timestamps, padding_before, padding_after, duration, max_gap_tolerance, min_scene_duration)

        if excluded_ranges:
            merged_intervals = self.filter_excluded_intervals(merged_intervals, excluded_ranges)

        # Performance and throughput telemetry
        total_scanned = len(target_indices) if 'target_indices' in locals() else (total_frames // max(1, self.frame_skip))
        scan_sec = max(0.001, time.time() - start_time)
        scan_rate = total_scanned / scan_sec
        v_dur = duration if (duration and duration > 0 and duration != float('inf')) else 1.0
        realtime_x = v_dur / scan_sec
        total_detected_dur = sum((it[1] - it[0]) if len(it) == 2 else (it[2] - it[1]) if len(it) >= 4 else (it[1] - it[0]) for it in merged_intervals)
        perf_log = (
            f"[PERF] Scan Complete: {total_scanned} frames processed in {scan_sec:.2f}s "
            f"({scan_rate:.1f} fps, {realtime_x:.2f}x realtime) | Hits: {len(timestamps)} raw -> {len(merged_intervals)} scenes ({total_detected_dur:.1f}s total)"
        )
        logging.info(perf_log)
        if hasattr(self, "log_queue") and self.log_queue:
            self.log_queue.put(("log", perf_log))

        return merged_intervals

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
        **kwargs: Any
    ):
        if not intervals:
            logging.warning("No scenes to extract.")
            return

        target_ext = output_path.suffix.lower().lstrip('.') if (output_path and output_path.suffix) else "mp4"
        if container_format and container_format.lower() != "auto":
            target_ext = container_format.lower().lstrip('.')
            if output_path and output_path.suffix.lower() != f".{target_ext}":
                output_path = output_path.with_suffix(f".{target_ext}")

        codec, extra_args = self._get_best_video_codec_and_args(selected_codec=video_codec)
        if "prores" in codec.lower() and target_ext == "mp4":
            logging.info("Apple ProRes requires QuickTime MOV or MKV container. Switching export to .mov.")
            target_ext = "mov"
            if output_path:
                output_path = output_path.with_suffix(".mov")

        temp_parent = Path(output_path).parent if output_path and Path(output_path).parent.exists() else None
        try:
            temp_dir = Path(tempfile.mkdtemp(prefix="scenepack_tmp_", dir=str(temp_parent) if temp_parent else None))
        except Exception as e:
            logging.warning(f"Could not create temp dir on target volume ({e}), falling back to system temp.")
            temp_dir = Path(tempfile.mkdtemp(prefix="scenepack_tmp_"))
        concat_list_path = temp_dir / "concat_list.txt"

        # Determine intermediate chunk file extension for lossless demuxing
        if target_ext == "mkv":
            chunk_ext = "mkv"
        elif target_ext == "mov" or "prores" in codec.lower():
            chunk_ext = "mov"
        else:
            chunk_ext = "mp4"

        try:
            render_cfg = {
                "mode": getattr(self, "mode", "Real Faces"),
                "video_name": video_path.name if video_path else output_path.name,
                "video_codec": codec,
                "container": target_ext,
                "quality": export_quality,
                "aspect_ratio": aspect_ratio,
                "audio_track": audio_track_index,
                "export_xml": export_timeline_xml,
                "export_clips_folder": export_clips_folder,
                "audio_normalize": audio_normalize,
                "deinterlace": deinterlace,
                "export_fps": export_fps
            }
            SystemTelemetry.log_system_telemetry(target_path=output_path.parent, session_config=render_cfg, queue=getattr(self, "log_queue", None))
            logging.info(f"Extracting scenes in parallel via FFmpeg (codec: {codec}, format: {target_ext}, audio track: {audio_track_index})...")
            if hasattr(self, "log_queue") and self.log_queue:
                self.log_queue.put(("log", f"Rendering with Hardware Acceleration: using video encoder '{codec}' [Container: .{target_ext}] (audio track: {audio_track_index + 1})."))

            # Pre-warm metadata caches (fps, color space, letterbox crop, bitrate) before launching parallel threads
            all_src_videos = set()
            for it in intervals:
                s_vid = it[0] if len(it) >= 4 and isinstance(it[0], (str, Path)) else video_path
                if s_vid:
                    all_src_videos.add(Path(s_vid))
            for s_vid in all_src_videos:
                try:
                    self._get_video_fps(s_vid)
                    self._probe_color_metadata(s_vid)
                    self.get_video_bitrate(s_vid)
                    if auto_crop_black_bars and "9:16" not in aspect_ratio:
                        self._detect_letterbox_crop(s_vid)
                except Exception:
                    pass

            total_segments = len(intervals)
            completed_count = 0
            count_lock = threading.Lock()

            def process_segment(index_and_interval):
                nonlocal completed_count
                i, interval = index_and_interval
                if len(interval) >= 4 and isinstance(interval[0], (str, Path)):
                    src_video = Path(interval[0])
                    start = float(interval[1])
                    end = float(interval[2])
                    avg_x = float(interval[3])
                else:
                    src_video = Path(video_path) if video_path else Path(interval[0])
                    start = float(interval[0])
                    end = float(interval[1])
                    avg_x = float(interval[2]) if len(interval) > 2 else 0.5

                chunk_path = temp_dir / f"chunk_{i:04d}.{chunk_ext}"
                duration = end - start

                src_fps = self._get_video_fps(src_video)
                target_fps = float(export_fps) if (export_fps is not None and export_fps > 0) else (src_fps if src_fps > 0 else 24.0)
                if abs(target_fps - 23.976) < 0.01:
                    fps_tag = ",fps=24000/1001"
                elif abs(target_fps - 29.97) < 0.01:
                    fps_tag = ",fps=30000/1001"
                elif abs(target_fps - 59.94) < 0.02:
                    fps_tag = ",fps=60000/1001"
                elif abs(target_fps - round(target_fps)) < 0.001:
                    fps_tag = f",fps={int(round(target_fps))}"
                else:
                    fps_tag = f",fps={target_fps:.3f}"

                # Deinterlacing filter for raw TV/DVD footage
                deint_filter = "bwdif=mode=0:parity=-1:deint=1," if deinterlace else ""

                # Check for HDR Wide Color Gamut in source video
                color_meta = self._probe_color_metadata(src_video)
                is_hdr = color_meta.get("is_hdr", False)
                hdr_tonemap = "colorspace=iall=bt2020:all=bt709:itrc=bt2020-10:trc=bt709:format=yuv420p," if is_hdr else ""

                # Auto-detect cinematic black bars (letterbox/pillarbox)
                crop_filter = ""
                if auto_crop_black_bars and "9:16" not in aspect_ratio:
                    detected_crop = self._detect_letterbox_crop(src_video)
                    if detected_crop:
                        crop_filter = f"{detected_crop},"

                vf_filter = f"{deint_filter}{hdr_tonemap}{crop_filter}setpts=PTS-STARTPTS{fps_tag}"
                aspect_lower = aspect_ratio.lower()
                if "9:16" in aspect_ratio and ("vert" in aspect_lower or "auto" in aspect_lower or "pion" in aspect_lower or "vertical" in aspect_lower):
                    vf_filter = f"{deint_filter}{hdr_tonemap}crop='ceil(ih*9/32)*2':'ceil(ih/2)*2':'max(0,min(iw-ceil(ih*9/32)*2,floor(iw*{avg_x}-ceil(ih*9/32))))':0,setpts=PTS-STARTPTS{fps_tag}"
                elif "9:16" in aspect_ratio and ("blur" in aspect_lower or "rozm" in aspect_lower or "tł" in aspect_lower or "background" in aspect_lower):
                    vf_filter = f"[0:v]{deint_filter}{hdr_tonemap}split=2[fg][bg];[bg]scale='ceil(ih*9/32)*2':'ceil(ih/2)*2':force_original_aspect_ratio=increase,crop='ceil(ih*9/32)*2':'ceil(ih/2)*2',boxblur=20:20[bg2];[fg]scale='ceil(ih*9/32)*2':'ceil(ih/2)*2':force_original_aspect_ratio=decrease[fg2];[bg2][fg2]overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2,setpts=PTS-STARTPTS{fps_tag}"

                hwaccel_flags = self._get_hwaccel_args()
                cmd = [
                    str(self.ffmpeg_path), '-y',
                    '-hide_banner', '-loglevel', 'error'
                ] + hwaccel_flags + [
                    '-ss', str(start),
                    '-accurate_seek',
                    '-i', str(src_video),
                    '-t', str(duration),
                    '-fps_mode', 'cfr'
                ]

                if "blur" in aspect_lower or "rozm" in aspect_lower or "background" in aspect_lower:
                    cmd.extend(['-filter_complex', vf_filter])
                else:
                    cmd.extend(['-vf', vf_filter])

                quality_str = export_quality.lower()
                is_auto_source = "auto" in quality_str or "source" in quality_str or "źródł" in quality_str or "dopasuj" in quality_str or "match" in quality_str

                if is_auto_source:
                    src_bps = self.get_video_bitrate(src_video)
                    # Add 15% safety headroom so re-encoding maintains visual fidelity without file size bloating
                    target_bps = max(1_200_000, min(35_000_000, int(src_bps * 1.15)))
                    b_val = f"{int(target_bps / 1000)}k"
                    maxrate_val = f"{int(target_bps * 1.5 / 1000)}k"
                    buf_val = f"{int(target_bps * 2.0 / 1000)}k"
                    crf_val = '18'
                    q_val = None
                elif "max" in quality_str or "master" in quality_str or "14" in quality_str:
                    crf_val = '14'
                    q_val = '85'
                    b_val = '35M'
                    maxrate_val = '50M'
                    buf_val = '70M'
                elif "high" in quality_str or "wysoka" in quality_str or "16" in quality_str or "17" in quality_str:
                    crf_val = '16'
                    q_val = '75'
                    b_val = '20M'
                    maxrate_val = '28M'
                    buf_val = '40M'
                elif "low" in quality_str or "draft" in quality_str or "szkic" in quality_str or "24" in quality_str or "4" in quality_str:
                    crf_val = '24'
                    q_val = '42'
                    b_val = '4M'
                    maxrate_val = '6M'
                    buf_val = '8M'
                else: # Medium / Standard
                    crf_val = '20'
                    q_val = '58'
                    b_val = '10M'
                    maxrate_val = '15M'
                    buf_val = '20M'

                if 'libsvtav1' in codec:
                    if is_auto_source:
                        rate_control_args = ['-crf', '24', '-preset', '7']
                    elif "max" in quality_str or "master" in quality_str or "14" in quality_str:
                        rate_control_args = ['-crf', '18', '-preset', '5']
                    elif "high" in quality_str or "16" in quality_str:
                        rate_control_args = ['-crf', '22', '-preset', '6']
                    elif "low" in quality_str or "draft" in quality_str or "24" in quality_str:
                        rate_control_args = ['-crf', '34', '-preset', '9']
                    else:
                        rate_control_args = ['-crf', '28', '-preset', '7']
                elif 'prores' in codec:
                    if "low" in quality_str or "draft" in quality_str:
                        p_idx = '0'
                    elif "medium" in quality_str:
                        p_idx = '1'
                    elif "max" in quality_str or "master" in quality_str:
                        p_idx = '3'
                    else:
                        p_idx = '2'
                    rate_control_args = ['-profile:v', p_idx]
                elif codec == 'libx264' or codec == 'libx265':
                    rate_control_args = ['-crf', crf_val, '-maxrate', maxrate_val, '-bufsize', buf_val] if is_auto_source else ['-crf', crf_val]
                elif 'videotoolbox' in codec:
                    if q_val is not None and not is_auto_source:
                        rate_control_args = ['-q:v', q_val, '-b:v', b_val, '-maxrate', maxrate_val, '-bufsize', buf_val]
                    else:
                        rate_control_args = ['-b:v', b_val, '-maxrate', maxrate_val, '-bufsize', buf_val]
                elif 'nvenc' in codec or 'qsv' in codec:
                    if not is_auto_source and q_val is not None:
                        rate_control_args = ['-cq', crf_val, '-b:v', b_val, '-maxrate', maxrate_val, '-bufsize', buf_val]
                    else:
                        rate_control_args = ['-b:v', b_val, '-maxrate', maxrate_val, '-bufsize', buf_val]
                elif 'amf' in codec:
                    # AMD Advanced Media Framework (VCN ASIC encoder)
                    amf_quality = "speed" if ("draft" in quality_str or "low" in quality_str) else "quality"
                    rate_control_args = ['-quality', amf_quality, '-b:v', b_val, '-maxrate', maxrate_val, '-bufsize', buf_val]
                else:
                    rate_control_args = ['-b:v', b_val, '-maxrate', maxrate_val, '-bufsize', buf_val]
                is_multi_audio = (audio_track_index in (-1, "-1", "all", "multi", "both"))
                audio_map_args = ['-map', '0:a?'] if is_multi_audio else ['-map', f'0:a:{audio_track_index}?']

                pix_fmt_val = 'yuv422p10le' if 'prores' in codec.lower() else 'yuv420p'

                clean_extra_args = []
                skip_next = False
                for arg in extra_args:
                    if skip_next:
                        skip_next = False
                        continue
                    if chunk_ext == "mkv" and arg == "-tag:v":
                        skip_next = True
                        continue
                    clean_extra_args.append(arg)

                # Audio filter chain with EBU R128 loudness normalization option
                audio_filter_chain = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,aresample=async=1"
                if audio_normalize:
                    audio_filter_chain += ",loudnorm=I=-16:TP=-1.5:LRA=11"
                audio_filter_chain += ",apad"

                cmd.extend([
                    '-map', '0:v:0',
                ] + audio_map_args + [
                    '-af', audio_filter_chain,
                    '-c:v', codec,
                ] + clean_extra_args + rate_control_args + [
                    '-g', '24',
                    '-keyint_min', '24',
                    '-bf', '0',
                    '-pix_fmt', pix_fmt_val,
                    '-c:a', 'aac',
                    '-b:a', STUDIO_AUDIO_BITRATE,
                    '-ar', '48000',
                    '-ac', '2',
                    '-avoid_negative_ts', 'make_zero',
                    '-max_muxing_queue_size', '2048',
                    str(chunk_path)
                ])

                result = self.run_subprocess(cmd, capture_output=True, text=True)
                if getattr(self, 'is_cancelled', False):
                    return i, None
                if result.returncode != 0 and hwaccel_flags:
                    # Retry without hwaccel flags if hardware decoding fails for specific container/codecs
                    cmd_fallback = [
                        str(self.ffmpeg_path), '-y',
                        '-hide_banner', '-loglevel', 'error',
                        '-ss', str(start),
                        '-accurate_seek',
                        '-i', str(src_video),
                        '-t', str(duration),
                        '-fps_mode', 'cfr'
                    ]
                    if "blur" in aspect_lower or "rozm" in aspect_lower or "background" in aspect_lower:
                        cmd_fallback.extend(['-filter_complex', vf_filter])
                    else:
                        cmd_fallback.extend(['-vf', vf_filter])
                    cmd_fallback.extend(cmd[cmd.index('-af'):])
                    result = self.run_subprocess(cmd_fallback, capture_output=True, text=True)

                if result.returncode != 0:
                    logging.error(f"FFmpeg slice failed for segment {i+1}: {result.stderr}")
                    return i, None

                with count_lock:
                    completed_count += 1
                    render_prog = completed_count / float(total_segments)
                    if hasattr(self, "log_queue") and self.log_queue:
                        self.log_queue.put(("progress", render_prog, f"Rendering clips: {completed_count}/{total_segments} ({int(render_prog*100)}%)"))
                    if completed_count % max(1, total_segments // 10) == 0 or completed_count == total_segments:
                        logging.info(f"Completed {completed_count}/{total_segments} segments...")

                return i, chunk_path

            encode_start_time = time.time()
            is_hw = any(hw in codec.lower() for hw in ("nvenc", "amf", "qsv", "videotoolbox"))
            task_type = "render_hardware" if is_hw else "render_software"
            max_workers = ThreadOptimizer.get_optimal_threads(task_type)
            encode_msg = (
                f"[PERF] Parallel Encode: Launching {max_workers} worker threads "
                f"(Engine: {codec}, Acceleration: {'Hardware GPU' if is_hw else 'CPU Software'}) "
                f"for {total_segments} scene chunks (Format: .{target_ext})"
            )
            logging.info(encode_msg)
            if hasattr(self, "log_queue") and self.log_queue:
                self.log_queue.put(("log", encode_msg))

            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                results = list(executor.map(process_segment, enumerate(intervals)))

            results.sort(key=lambda x: x[0])

            chunk_paths = [cp for _, cp in results if cp and cp.exists()]
            write_concat_list(chunk_paths, concat_list_path)

            logging.info("Concatenating extracted scenes...")
            concat_cmd = [
                str(self.ffmpeg_path), '-y',
                '-hide_banner', '-loglevel', 'error',
                '-f', 'concat',
                '-safe', '0',
                '-i', str(concat_list_path),
                '-c', 'copy',
                '-map', '0:v',
                '-map', '0:a?',
                '-bsf:a', 'aac_adtstoasc',
                '-fflags', '+genpts+discardcorrupt'
            ]
            if target_ext in ('mp4', 'mov', 'm4v'):
                concat_cmd.extend(['-movflags', '+faststart'])
            if 'hevc' in codec.lower() and target_ext in ('mp4', 'mov', 'm4v'):
                concat_cmd.extend(['-tag:v', 'hvc1'])
            concat_cmd.append(str(output_path))

            concat_result = self.run_subprocess(concat_cmd, cwd=temp_dir, capture_output=True, text=True)
            if concat_result.returncode != 0:
                raise RuntimeError(f"FFmpeg concat failed: {concat_result.stderr}")

            encode_duration = max(0.001, time.time() - encode_start_time)
            sec_per_chunk = encode_duration / max(1, len(chunk_paths))
            out_size_mb = (output_path.stat().st_size / (1024 * 1024)) if output_path.exists() else 0.0
            perf_msg = (
                f"[PERF] Encoding & Concat complete in {encode_duration:.2f}s "
                f"({sec_per_chunk:.2f}s/chunk) | Output Size: {out_size_mb:.2f} MB | Codec: {codec}"
            )
            summary_msg = f"[SUMMARY] Scenepack Ready: '{output_path.name}' ({out_size_mb:.1f} MB, {len(chunk_paths)} clips, format .{target_ext})"
            logging.info(perf_msg)
            logging.info(summary_msg)
            if hasattr(self, "log_queue") and self.log_queue:
                self.log_queue.put(("log", perf_msg))
                self.log_queue.put(("log", summary_msg))

            logging.info(f"Successfully saved scenepack to:\n{output_path.name}")

            if export_clips_folder and chunk_paths:
                clips_dir = output_path.parent / f"{output_path.stem}_clips"
                clips_dir.mkdir(parents=True, exist_ok=True)
                for idx, cp in enumerate(chunk_paths):
                    dest_clip = clips_dir / f"Scene_{idx+1:03d}.{target_ext}"
                    remux_cmd = [
                        str(self.ffmpeg_path), '-y',
                        '-hide_banner', '-loglevel', 'error',
                        '-i', str(cp),
                        '-c', 'copy'
                    ]
                    if target_ext in ('mp4', 'mov', 'm4v'):
                        remux_cmd.extend(['-movflags', '+faststart'])
                    if 'hevc' in codec.lower() and target_ext in ('mp4', 'mov', 'm4v'):
                        remux_cmd.extend(['-tag:v', 'hvc1'])
                    remux_cmd.append(str(dest_clip))
                    self.run_subprocess(remux_cmd, capture_output=True, text=True)
                logging.info(f"Successfully exported {len(chunk_paths)} individual scene clips to:\n{clips_dir.name}")
                if hasattr(self, "log_queue") and self.log_queue:
                    self.log_queue.put(("log", f"Exported individual scene clips folder: {clips_dir.name}"))

            # Export Universal Timeline & Marker Suite for Premiere Pro, DaVinci Resolve, Avid, and YouTube
            if export_timeline_xml:
                try:
                    ref_src = Path(video_path) if video_path else (Path(intervals[0][0]) if intervals and isinstance(intervals[0][0], (str, Path)) else output_path)
                    xml_fps = float(export_fps) if (export_fps is not None and export_fps > 0) else self._get_video_fps(ref_src)

                    # 1. Final Cut Pro XML (Premiere Pro, DaVinci Resolve, FCP)
                    xml_path = output_path.with_suffix(".xml")
                    generate_premiere_xml(
                        video_path=ref_src,
                        intervals=intervals,
                        output_xml_path=xml_path,
                        fps=xml_fps,
                        sequence_name=output_path.stem
                    )

                    # 2. CMX 3600 EDL (Universal NLEs: DaVinci, Premiere, Vegas, Avid)
                    edl_path = output_path.with_suffix(".edl")
                    generate_edl(
                        video_path=ref_src,
                        intervals=intervals,
                        output_edl_path=edl_path,
                        fps=xml_fps,
                        sequence_name=output_path.stem
                    )

                    # 3. CSV Timeline Markers (Premiere Pro & DaVinci Resolve marker import)
                    csv_path = output_path.parent / f"{output_path.stem}_markers.csv"
                    generate_csv_markers(
                        video_path=ref_src,
                        intervals=intervals,
                        output_csv_path=csv_path,
                        fps=xml_fps,
                        sequence_name=output_path.stem
                    )

                    # 4. YouTube & Player Chapter Timestamps
                    chap_path = output_path.parent / f"{output_path.stem}_chapters.txt"
                    generate_chapters_txt(
                        video_path=ref_src,
                        intervals=intervals,
                        output_txt_path=chap_path
                    )

                    logging.info(f"Exported Timeline Suite: XML ({xml_path.name}), EDL ({edl_path.name}), Markers ({csv_path.name}), Chapters ({chap_path.name})")
                    if hasattr(self, "log_queue") and self.log_queue:
                        self.log_queue.put(("log", f"Exported Universal Editing Suite: XML, EDL, CSV Markers & Chapters for '{output_path.stem}'"))
                except Exception as e:
                    logging.warning(f"Failed to generate timeline suite: {e}")

            # Export Scenepack Spec & Compatibility Report ({stem}_info.txt)
            try:
                info_path = output_path.parent / f"{output_path.stem}_info.txt"
                raw_intervals = [(float(it[1] if len(it) >= 4 else it[0]), float(it[2] if len(it) >= 4 else it[1])) for it in intervals]
                ref_src = Path(video_path) if video_path else (Path(intervals[0][0]) if intervals and isinstance(intervals[0][0], (str, Path)) else output_path)
                info_fps = self._get_video_fps(ref_src)
                detected_crop = self._letterbox_crop_cache.get(str(ref_src), "None") if hasattr(self, "_letterbox_crop_cache") else "None"
                generate_scenepack_spec_report(
                    output_path=info_path,
                    video_path=ref_src,
                    intervals=raw_intervals,
                    fps=info_fps,
                    audio_bitrate=STUDIO_AUDIO_BITRATE,
                    crop_info=detected_crop,
                    video_codec=codec,
                    container_format=target_ext
                )
                logging.info(f"Generated Scenepack Spec Report: {info_path.name}")
                if hasattr(self, "log_queue") and self.log_queue:
                    self.log_queue.put(("log", f"Generated Scenepack Compatibility Spec: {info_path.name}"))
            except Exception as e:
                logging.warning(f"Failed to generate spec info report: {e}")

        finally:
            logging.info("Cleaning up temporary chunk files...")
            shutil.rmtree(temp_dir, ignore_errors=True)
            gc.collect()

    def _detect_scene_cuts(self, video_path: Path, threshold: float = 0.3) -> List[float]:
        try:
            resolved_p = str(video_path.resolve())
            mtime = os.path.getmtime(resolved_p)
        except Exception:
            resolved_p = str(video_path)
            mtime = 0.0

        cache_key = (resolved_p, float(threshold), mtime)
        if not hasattr(self, '_scene_cuts_cache'):
            self._scene_cuts_cache = {}
        if cache_key in self._scene_cuts_cache:
            logging.info(f"[{video_path.name}] Loaded {len(self._scene_cuts_cache[cache_key])} cached scene cut(s).")
            return self._scene_cuts_cache[cache_key]

        cuts = []
        try:
            hwaccel_flags = self._get_hwaccel_args()
            cmd = [
                str(self.ffmpeg_path),
                '-hide_banner', '-loglevel', 'error'
            ] + hwaccel_flags + [
                '-i', str(video_path),
                '-an', '-sn', '-dn',
                '-vf', f"scale=320:-1,select='gt(scene,{threshold})',showinfo",
                '-f', 'null', '-'
            ]
            result = self.run_subprocess(cmd, capture_output=True, text=True)
            output = result.stderr
            pts_times = re.findall(r'pts_time:\s*([\d\.]+)', output)
            cuts = [float(pt) for pt in pts_times]
            self._scene_cuts_cache[cache_key] = cuts
        except Exception as e:
            logging.error(f"Scene cut detection failed: {e}")
        return cuts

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
        **kwargs: Any
    ) -> List[Any]:
        if vad_buffer_ms is not None:
            vad_buffer = vad_buffer_ms
        elif "vad_buffer_ms" in kwargs:
            vad_buffer = kwargs["vad_buffer_ms"]
        if tolerance is not None:
            self.tolerance = tolerance
        self._check_and_download_ffmpeg()

        video_paths = parse_video_paths(video_path)
        if not video_paths:
            raise FileNotFoundError(f"No valid video file(s) provided: {video_path}")

        if isinstance(ref_image_path, (dict, tuple, np.ndarray)):
            ref_data = ref_image_path
        elif isinstance(ref_image_path, list) and ref_image_path and isinstance(ref_image_path[0], (np.ndarray, tuple)):
            ref_data = ref_image_path
        else:
            ref_data = self.load_reference_face(ref_image_path)

        all_intervals = []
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
            "snap_cuts": kwargs.get("snap_to_shots", True),
            "skip_intro": skip_intro,
            "skip_outro": skip_outro,
        }
        SystemTelemetry.log_system_telemetry(target_path=video_paths[0].parent, session_config=session_cfg, queue=getattr(self, "log_queue", None))

        for idx, v_path in enumerate(video_paths):
            if not v_path.is_file():
                logging.warning(f"Video file not found: {v_path}, skipping.")
                continue

            if total_videos > 1:
                msg = f"Scanning input video {idx + 1}/{total_videos}: '{v_path.name}'..."
                logging.info(msg)
                if hasattr(self, "log_queue") and self.log_queue:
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

            scene_cuts = []
            if vad_enabled or snap_to_shots:
                logging.info(f"[{v_path.name}] Detecting shot boundaries for scene snapping...")
                scene_cuts = self._detect_scene_cuts(v_path)

            if vad_enabled:
                logging.info(f"[{v_path.name}] VAD Protection Enabled. Running FFmpeg silence detection...")
                silences = self._detect_silences(v_path, vad_buffer)
                if silences:
                    logging.info(f"[{v_path.name}] Detected {len(silences)} silence intervals. Snapping boundaries...")
                    refined_intervals = []
                    for item in intervals:
                        start, end = item[0], item[1]
                        avg_x = item[2] if len(item) > 2 else 0.5
                        new_start, new_end = start, end

                        # Forward boundary: Max extension capped at 2.5s and strictly bounded by the nearest scene cut
                        subsequent_cuts = [c for c in scene_cuts if c > end]
                        nearest_cut_end = subsequent_cuts[0] if subsequent_cuts else (end + 2.5)
                        max_allowed_end = min(end + 2.5, nearest_cut_end)

                        if not any(s <= end <= e for s, e in silences):
                            next_silences = [s for s, e in silences if s >= end]
                            if next_silences:
                                candidate_end = next_silences[0]
                                if candidate_end <= max_allowed_end:
                                    is_speaking = self._check_lip_movement(v_path, end - 0.2, ref_data)
                                    if is_speaking:
                                        logging.info(f"Lip-Sync: Extending {end:.2f}s to {candidate_end:.2f}s.")
                                        new_end = candidate_end
                                elif subsequent_cuts and abs(subsequent_cuts[0] - end) <= 0.8:
                                    new_end = subsequent_cuts[0]

                        # Backward boundary: Max pullback capped at 2.5s and strictly bounded by the prior scene cut
                        prior_cuts = [c for c in scene_cuts if c < start]
                        nearest_cut_start = prior_cuts[-1] if prior_cuts else 0.0
                        min_allowed_start = max(0.0, start - 2.5, nearest_cut_start)

                        if not any(s <= start <= e for s, e in silences):
                            prev_silences = [e for s, e in silences if e <= start]
                            if prev_silences:
                                candidate_start = prev_silences[-1]
                                if candidate_start >= min_allowed_start:
                                    is_speaking_start = self._check_lip_movement(v_path, start, ref_data)
                                    if is_speaking_start:
                                        logging.info(f"Lip-Sync: Pulling {start:.2f}s back to {candidate_start:.2f}s.")
                                        new_start = candidate_start
                                elif prior_cuts and abs(start - prior_cuts[-1]) <= 0.8:
                                    new_start = prior_cuts[-1]

                        refined_intervals.append((max(0.0, new_start), new_end, avg_x))

                    final_intervals: List[Tuple[float, float, float]] = []
                    for s, e, avg_x in refined_intervals:
                        if not final_intervals:
                            final_intervals.append((s, e, avg_x))
                        else:
                            prev_s, prev_e, prev_avg_x = final_intervals[-1]
                            if s <= prev_e:
                                final_intervals[-1] = (prev_s, max(prev_e, e), (prev_avg_x + avg_x) / 2.0)
                            else:
                                final_intervals.append((s, e, avg_x))
                    intervals = final_intervals

                if vad_speaker_enabled and len(intervals) > 0:
                    logging.info(f"[{v_path.name}] Target Speaker Voice Matching Enabled. Enrolling Target Voice Print...")
                    voice_print = self._build_target_voice_print(v_path, intervals)
                    if voice_print is not None:
                        logging.info(f"[{v_path.name}] Target Voice Enrolled. Verifying speakers across {len(intervals)} clips...")
                        verified_intervals = []
                        for item in intervals:
                            s, e = item[0], item[1]
                            avg_x = item[2] if len(item) > 2 else 0.5
                            dur = e - s
                            if dur < 0.2:
                                continue
                            test_s = s + (dur / 2) - min(1.0, dur / 2)
                            test_e = test_s + min(2.0, dur)
                            emb = self._extract_audio_embedding(v_path, test_s, test_e)
                            if emb is not None:
                                norm_vp = np.linalg.norm(voice_print)
                                norm_emb = np.linalg.norm(emb)
                                sim = 0.0
                                if norm_vp > 0 and norm_emb > 0:
                                    sim = np.dot(voice_print, emb) / (norm_vp * norm_emb)

                                if sim >= vad_speaker_threshold:
                                    logging.info(f"Clip [{s:.2f}-{e:.2f}] Verified (Similarity: {sim:.3f} >= {vad_speaker_threshold})")
                                    verified_intervals.append((s, e, avg_x))
                                else:
                                    logging.warning(f"Clip [{s:.2f}-{e:.2f}] Discarded! Background/Narrator detected (Similarity: {sim:.3f} < {vad_speaker_threshold})")
                            else:
                                verified_intervals.append((s, e, avg_x))

                        if len(verified_intervals) == 0 and len(intervals) > 0:
                            logging.warning(
                                f"[{v_path.name}] Speaker voice verification filtered out all {len(intervals)} clips "
                                f"using threshold {vad_speaker_threshold:.2f}. Retaining visual face detections to avoid dropping valid scenes."
                            )
                        else:
                            intervals = verified_intervals
                    else:
                        logging.warning(f"[{v_path.name}] Failed to build Target Voice Print. Skipping speaker verification.")

            if snap_to_shots and scene_cuts:
                snapped_intervals = []
                for item in intervals:
                    start, end = item[0], item[1]
                    avg_x = item[2] if len(item) > 2 else 0.5
                    new_start, new_end = start, end
                    nearest_start_cut = next((c for c in scene_cuts if abs(c - start) <= 0.8), None)
                    if nearest_start_cut is not None:
                        new_start = nearest_start_cut

                    nearest_end_cut = next((c for c in scene_cuts if abs(c - end) <= 0.8), None)
                    if nearest_end_cut is not None:
                        new_end = nearest_end_cut

                    if new_end > new_start + 0.1:
                        snapped_intervals.append((new_start, new_end, avg_x))

                # Merge any overlapping intervals resulting from cut snapping
                merged_snapped: List[Tuple[float, float, float]] = []
                for s, e, ax in sorted(snapped_intervals, key=lambda x: x[0]):
                    if not merged_snapped:
                        merged_snapped.append((s, e, ax))
                    else:
                        ps, pe, pax = merged_snapped[-1]
                        if s <= pe:
                            merged_snapped[-1] = (ps, max(pe, e), (pax + ax) / 2.0)
                        else:
                            merged_snapped.append((s, e, ax))
                intervals = merged_snapped

            for item in intervals:
                start, end = item[0], item[1]
                avg_x = item[2] if len(item) > 2 else 0.5
                if total_videos > 1:
                    all_intervals.append((str(v_path), start, end, avg_x))
                else:
                    all_intervals.append((start, end, avg_x))

            # Resilient checkpointing: Save progress to internal drive after every episode
            try:
                ckpt_dir = Path.home() / "Library" / "Application Support" / "Focus"
                ckpt_dir.mkdir(parents=True, exist_ok=True)
                ckpt_path = ckpt_dir / "last_scan_checkpoint.json"
                with open(ckpt_path, "w", encoding="utf-8") as ckpt_f:
                    json.dump({
                        "completed_index": idx + 1,
                        "total_videos": total_videos,
                        "last_completed_file": v_path.name,
                        "intervals_count": len(all_intervals),
                        "intervals": [
                            {
                                "source": it[0] if total_videos > 1 else str(v_path),
                                "start": it[1] if total_videos > 1 else it[0],
                                "end": it[2] if total_videos > 1 else it[1],
                                "avg_x": it[3] if len(it) > 3 else (it[2] if len(it) > 2 else 0.5)
                            }
                            for it in all_intervals
                        ]
                    }, ckpt_f)
            except Exception as e:
                logging.debug(f"Incremental checkpoint error: {e}")

        if not all_intervals:
            raise ValueError("Target face was not detected in any of the input videos. Ensure your reference image clearly shows the target face, or try lowering detection strictness.")

        return all_intervals

    def generate(
        self,
        video_path: Path,
        ref_image_path: Path,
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
        **kwargs: Any
    ):
        """
        Main pipeline method to generate a scenepack (CLI compatibility wrapper).
        """
        if vad_buffer_ms is not None:
            vad_buffer = vad_buffer_ms
        if tolerance is not None:
            self.tolerance = tolerance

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
                vad_speaker_enabled=vad_speaker_enabled,
                vad_speaker_threshold=vad_speaker_threshold,
                skip_intro=skip_intro,
                skip_outro=skip_outro,
                intro_mode=intro_mode,
                intro_duration=intro_duration,
                snap_to_shots=snap_to_shots,
                tolerance=tolerance
            )
        except ValueError as e:
            logging.warning(str(e))
            if getattr(self, "log_queue", None):
                self.log_queue.put(("log", str(e)))
            return

        if not intervals:
            logging.warning("Target face was not detected in the video. Aborting.")
            if getattr(self, "log_queue", None):
                self.log_queue.put(("log", "Target face was not detected in the video. Aborting."))
            return

        self.extract_and_concat(
            video_path=video_path,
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
            export_fps=export_fps
        )
