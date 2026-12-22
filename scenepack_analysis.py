"""
Looks at the finished scan clip by clip: how good each one is, who else is in it, whether the same shot already
appeared elsewhere and whether text is burned into the picture. `select_clips` then picks from the results,
so changing "best 100" to "best 50" or "solo only" needs no second scan.
"""
import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Tuple

import cv2
import numpy as np

import scenepack_generator_backend as engine

SAMPLE_WIDTH = 640
SAMPLES_PER_SECOND = 2.0
MAX_FACE_SAMPLES = 8       # recognising faces is the slow part; this many per clip tell enough
REPEAT_DISTANCE = 6        # of 64 bits: the same picture after another round of compression
REPEAT_SHARE = 0.6         # of a clip's pictures have to appear in the other clip
REPEAT_MIN_GAP = 120.0     # seconds; closer than that it is a dialogue cutting back and forth


@dataclass
class ClipReport:
    score: int = 0                      # 0 to 100, for comparing clips of one scan
    company: str = "unknown"            # solo (no other face visible), group, or unknown when no face was found
    together: bool = False              # the second chosen character is there as well
    text: bool = False                  # burned-in subtitles or captions
    logo: bool = False                  # a channel logo stays in a corner of the whole video
    repeat_of: Optional[int] = None     # index of the better clip with the same shots
    face: float = 0.0                   # height of the face, share of the picture
    sharpness: float = 0.0
    motion: float = 0.0
    light: float = 0.0
    presence: float = 0.0               # share of the samples with a face that show the character
    hashes: np.ndarray = field(default_factory=lambda: np.zeros(0, np.uint64), repr=False)
    corners: Optional[np.ndarray] = field(default=None, repr=False)

    def as_dict(self) -> dict:
        data = asdict(self)
        del data["hashes"], data["corners"]
        return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in data.items()}


def picture_hash(gray: np.ndarray) -> Optional[int]:
    """64-bit fingerprint that survives rescaling and recompression. None for black or flat pictures."""
    if float(gray.std()) < 12.0:
        return None
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return int(np.packbits(bits).view(">u8")[0])


def has_burned_in_text(frame: np.ndarray) -> bool:
    """
    True when a row of letters is drawn over the lower or upper part of the picture. Subtitles are bright,
    nearly colourless or yellow strokes next to a dark outline, many of similar height side by side.
    """
    height, width = frame.shape[:2]
    for top, bottom in ((0.72, 0.99), (0.01, 0.18)):
        band = frame[int(height * top):int(height * bottom)]
        hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
        hue, saturation, value = cv2.split(hsv)
        bright = (value > 205) & ((saturation < 45) | ((hue > 20) & (hue < 35) & (saturation > 90)))
        dark = cv2.dilate((value < 75).astype(np.uint8), np.ones((5, 5), np.uint8))
        letters = (bright & (cv2.dilate(bright.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0)).astype(np.uint8)
        count, _, stats, centers = cv2.connectedComponentsWithStats(letters, connectivity=8)
        rows: List[Tuple[float, float, int, int]] = []
        for i in range(1, count):
            x, y, w, h, area = stats[i]
            if not (height * 0.016 <= h <= height * 0.085 and w <= h * 2.2 and 0.12 <= area / (w * h) <= 0.92):
                continue
            # The outline runs around the whole letter, a highlight in the picture has it on one side at most
            box = dark[max(0, y - 2):y + h + 2, max(0, x - 2):x + w + 2]
            if box.mean() < 0.62:
                continue
            rows.append((centers[i][1], h, x, x + w))
        rows.sort()
        for i, (center, size, _, _) in enumerate(rows):
            line = [r for r in rows[i:] if r[0] - center <= height * 0.022 and 0.45 <= r[1] / size <= 2.2]
            if len(line) < 7:
                continue
            spans = sorted((r[2], r[3]) for r in line)
            gaps = [b[0] - a[1] for a, b in zip(spans, spans[1:])]
            close = sum(gap <= size * 1.6 for gap in gaps)
            if close >= 6 and close >= 0.75 * len(gaps):
                return True
    return False


def corner_edges(gray: np.ndarray) -> np.ndarray:
    """Edges in the four corners of the picture, the places where channels put their logo."""
    h, w = gray.shape[0] // 5, gray.shape[1] // 4
    corners = np.stack([gray[:h, :w], gray[:h, -w:], gray[-h:, :w], gray[-h:, -w:]])
    return np.stack([cv2.morphologyEx(c, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 28 for c in corners])


def _mark_logos(reports: List["ClipReport"], clips: List[Tuple[Path, float, float]]) -> None:
    """A logo is what keeps the very same edges in one corner while everything else changes."""
    for source in dict.fromkeys(clip[0] for clip in clips):
        own = [i for i, clip in enumerate(clips) if clip[0] == source and reports[i].corners is not None]
        # Clips of one scene share their background, so only pictures well apart in time count
        spread, last = [], -math.inf
        for i in sorted(own, key=lambda i: clips[i][1]):
            if clips[i][1] - last >= 20.0:
                spread.append(i)
                last = clips[i][1]
        if len(spread) < 8:
            continue
        steady = np.mean([reports[i].corners for i in spread], axis=0) >= 0.85
        amounts = steady.reshape(4, -1).sum(axis=1)
        if amounts.max() >= 60:
            corner = ("top left", "top right", "bottom left", "bottom right")[int(amounts.argmax())]
            logging.info(f"[{source.name}] A logo stays in the {corner} corner of this video.")
            for i in own:
                reports[i].logo = True


class ClipAnalyzer:
    def __init__(self, generator: "engine.ScenePackGenerator", character: Any, companion: Any = None):
        self.generator = generator
        self.anime = generator.mode == "Anime"
        self.character = self._references(character)
        self.companion = self._references(companion) if companion is not None else []
        self._thread = threading.local()

    def _references(self, data: Any) -> List[Any]:
        return self.generator._extract_anime_features_list(data) if self.anime else self.generator._extract_encodings_list(data)

    def _frames(self, source: Path, start: float, end: float) -> List[np.ndarray]:
        """Small pictures at a steady pace, read by FFmpeg: exact with any frame rate, and upright."""
        info = self.generator._probe_source(source)
        if not info["known"]:
            return []
        height = max(2, round(SAMPLE_WIDTH * info["height"] / (info["width"] * info["sar"]) / 2) * 2)
        size = SAMPLE_WIDTH * height * 3
        length = max(0.1, end - start)
        rate = min(SAMPLES_PER_SECOND, 120 / length)
        if length * rate < 3:
            rate = 3 / length
        options = ["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(source), "-map", "0:V:0",
                   "-vf", f"fps={rate:.4f},scale={SAMPLE_WIDTH}:{height}", "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
        raw = b""
        for hwaccel in dict.fromkeys((tuple(self.generator._get_hwaccel_args()), ())):
            # Some codecs cannot be decoded in hardware
            command = [str(self.generator.ffmpeg_path), "-hide_banner", "-loglevel", "error", *hwaccel, *options]
            raw = self.generator.run_subprocess(command, capture_output=True).stdout or b""
            self.generator._check_cancelled()
            if raw:
                break
        return [np.frombuffer(raw, np.uint8, size, i * size).reshape(height, SAMPLE_WIDTH, 3) for i in range(len(raw) // size)]

    def _faces(self, frame: np.ndarray) -> List[Tuple[Tuple[int, int, int, int], Any]]:
        """Returns ((top, right, bottom, left), features) of every face."""
        if self.anime:
            if not hasattr(self._thread, "cascade"):
                self._thread.cascade = engine.get_cascade_classifier(str(self.generator.anime_cascade_path))
            if self._thread.cascade is None:
                return []
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            found = self._thread.cascade.detectMultiScale(gray, scaleFactor=1.05, minNeighbors=4, minSize=(28, 28))
            return [((y, x + w, y + h, x), engine.extract_anime_face_features(frame[y:y + h, x:x + w])) for (x, y, w, h) in found]
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        boxes = self.generator._locate_real_faces(frame, rgb, self._thread)
        return list(zip(boxes, engine.safe_face_encodings(rgb, boxes))) if boxes else []

    def _is(self, references: List[Any], features: Any) -> bool:
        if not references:
            return False
        if self.anime:
            return any(engine.is_anime_feature_match(known, features, tolerance=self.generator.tolerance) for known in references)
        return bool(any(engine.safe_compare_faces(references, features, tolerance=self.generator.tolerance)))

    def analyze(self, source: Path, start: float, end: float) -> ClipReport:
        report = ClipReport()
        frames = self._frames(source, start, end)
        if not frames:
            return report
        grays = [cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) for frame in frames]
        report.hashes = np.array([h for h in map(picture_hash, grays) if h is not None], np.uint64)
        report.corners = corner_edges(grays[len(grays) // 2])
        report.text = sum(map(has_burned_in_text, frames)) >= max(1, math.ceil(len(frames) * 0.2))

        # Movement inside a shot; the jump at a camera cut is not movement
        small = [cv2.resize(gray, (80, 45), interpolation=cv2.INTER_AREA).astype(np.int16) for gray in grays]
        steps = [float(np.abs(b - a).mean()) for a, b in zip(small, small[1:])]
        steps = [step for step in steps if step < 40.0]
        report.motion = float(np.mean(steps)) if steps else 0.0

        picked = range(len(frames))
        if len(frames) > MAX_FACE_SAMPLES:
            picked = sorted({round(i * (len(frames) - 1) / (MAX_FACE_SAMPLES - 1)) for i in range(MAX_FACE_SAMPLES)})
        heights, sharpness, light = [], [], []
        with_face = with_character = with_others = with_companion = 0
        for i in picked:
            self.generator._check_cancelled()
            faces = self._faces(frames[i])
            if not faces:
                continue
            with_face += 1
            own = [face for face in faces if not self.character or self._is(self.character, face[1])]
            main = max(own, key=lambda face: face[0][2] - face[0][0], default=None)
            main_height = main[0][2] - main[0][0] if main else 0
            others = [face for face in faces if face is not main and (face[0][2] - face[0][0]) >= 0.4 * main_height]
            with_others += bool(others)
            with_companion += any(self._is(self.companion, face[1]) for face in others)
            if main is None:
                continue
            with_character += 1
            top, right, bottom, left = main[0]
            face_gray = grays[i][max(0, top):bottom, max(0, left):right]
            if face_gray.size:
                heights.append(main_height / frames[i].shape[0])
                sharpness.append(float(cv2.Laplacian(cv2.resize(face_gray, (96, 96), interpolation=cv2.INTER_AREA), cv2.CV_64F).var()))
                light.append(float(face_gray.mean()))
        if with_face:
            report.presence = with_character / with_face
            report.company = "group" if with_others / with_face > 0.25 else "solo"
            # A single hit among several pictures is more often a mistake than a guest
            report.together = with_companion >= max(1, math.ceil(0.25 * with_face))
            if report.together:
                report.company = "group"
        if heights:
            report.face = float(np.median(heights))
            report.sharpness = float(np.median(sharpness))
            report.light = float(np.median(light))
        return report


def _score(reports: List[ClipReport], lengths: List[float]) -> None:
    """Sharpness and movement depend on the source, so they count compared with the other clips."""
    def rank(values: List[float]) -> List[float]:
        ordered = np.sort(np.array(values))
        return [float(np.searchsorted(ordered, v, side="right")) / len(ordered) for v in values]

    if not reports:
        return
    for report, sharp, motion, length in zip(reports, rank([r.sharpness for r in reports]), rank([r.motion for r in reports]), lengths):
        size = min(1.0, report.face / 0.45)
        light = max(0.0, min(1.0, (report.light - 25) / 45.0, (250 - report.light) / 25.0)) if report.face else 0.0
        value = 0.34 * size + 0.20 * sharp + 0.14 * motion + 0.20 * report.presence + 0.12 * light
        if report.company == "unknown":
            value = 0.45    # no face at all, often an extreme close-up: neither recommended nor thrown out
        elif report.face == 0:
            value *= 0.4    # somebody else's scene
        if length < 1.0:
            value *= 0.7
        report.score = int(round(100 * max(0.0, min(1.0, value))))


_BIT_COUNT = np.array([bin(i).count("1") for i in range(1 << 16)], np.uint8)


def _mark_repeats(reports: List[ClipReport], clips: List[Tuple[Path, float, float]]) -> None:
    """Of clips that show the same shots at different places only the best scored one stays without a mark."""
    owners = np.concatenate([np.full(len(r.hashes), i, np.int32) for i, r in enumerate(reports)]) if reports else np.zeros(0, np.int32)
    if not len(owners):
        return
    everything = np.concatenate([r.hashes for r in reports])
    kept: set = set()
    for index in sorted(range(len(reports)), key=lambda i: (-reports[i].score, i)):
        report = reports[index]
        if len(report.hashes) >= 2 and kept:
            distance = _BIT_COUNT[(report.hashes[:, None] ^ everything[None, :]).view(np.uint16).reshape(len(report.hashes), -1, 4)].sum(axis=2)
            near = distance <= REPEAT_DISTANCE
            source, start, end = clips[index]
            best = 0.0
            for other in np.unique(owners[near.any(axis=0)]):
                if other == index or other not in kept:
                    continue
                other_source, other_start, other_end = clips[other]
                if other_source == source and max(start - other_end, other_start - end) < REPEAT_MIN_GAP:
                    continue
                share = float(near[:, owners == other].any(axis=1).mean())
                if share >= REPEAT_SHARE and share > best:
                    report.repeat_of, best = int(other), share
        if report.repeat_of is None:
            kept.add(index)


def analyze_clips(generator: "engine.ScenePackGenerator", intervals: List[Any], default_source: Any,
                  character: Any, companion: Any = None) -> List[ClipReport]:
    """
    Returns one report per clip, in the same order. `character` and `companion` are images, lists of images
    or already loaded reference data. Raises OperationCancelled after cancel().
    """
    clips = list(engine.iter_clips(intervals, default_source))

    def load(reference: Any) -> Any:
        is_path = isinstance(reference, (str, Path)) or (isinstance(reference, list) and reference and isinstance(reference[0], (str, Path)))
        return generator.load_reference_face(reference) if is_path else reference

    analyzer = ClipAnalyzer(generator, load(character), load(companion) if companion is not None and len(companion) else None)
    done = 0
    lock = threading.Lock()

    def work(clip: Tuple[Path, float, float]) -> ClipReport:
        nonlocal done
        generator._check_cancelled()
        try:
            report = analyzer.analyze(*clip)
        except engine.OperationCancelled:
            raise
        except Exception as e:
            logging.warning(f"Could not rate the clip at {clip[1]:.1f}s of {clip[0].name}: {e}")
            report = ClipReport()
        with lock:
            done += 1
            generator.log_queue.put(("progress", done / len(clips), f"Rating clips: {done}/{len(clips)}"))
        return report

    with ThreadPoolExecutor(max_workers=engine.ThreadOptimizer.get_optimal_threads("gallery_scan")) as executor:
        reports = list(executor.map(work, clips))
    _score(reports, [end - start for _, start, end in clips])
    _mark_repeats(reports, clips)
    _mark_logos(reports, clips)
    summary = (f"Rated {len(reports)} clip(s): {sum(r.company == 'solo' for r in reports)} solo, "
               f"{sum(r.repeat_of is not None for r in reports)} repeated, {sum(r.text for r in reports)} with burned-in text, "
               f"{sum(r.logo for r in reports)} with a channel logo.")
    logging.info(summary)
    generator.log_queue.put(("log", summary))
    return reports


def select_clips(reports: List[dict], lengths: List[float], best_clips: int = 0, best_minutes: float = 0.0,
                 company: str = "any", skip_repeats: bool = False, skip_text: bool = False) -> List[bool]:
    """
    Decides which clips to keep. Filters go first, then the best scored of the rest until the wanted
    number or length is reached. The native app has the same rules in ClipSelection.swift.
    """
    keep = []
    for report in reports:
        fits = {"solo": report["company"] == "solo", "together": report["together"]}.get(company, True)
        keep.append(fits and not (skip_repeats and report["repeat_of"] is not None) and not (skip_text and report["text"]))
    ranked = sorted((i for i, k in enumerate(keep) if k), key=lambda i: (-reports[i]["score"], i))
    if best_clips > 0:
        ranked = ranked[:best_clips]
    if best_minutes > 0:
        chosen, seconds = [], 0.0
        for i in ranked:
            if seconds + lengths[i] <= best_minutes * 60 or not chosen:
                chosen.append(i)
                seconds += lengths[i]
        ranked = chosen
    chosen_set = set(ranked)
    return [i in chosen_set for i in range(len(reports))]
