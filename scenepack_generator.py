import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Tuple, Optional

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

from scenepack_generator_backend import (
    CharacterLibrary,
    ScenePackGenerator,
    OperationCancelled,
    PlatformManager,
    apply_container_extension,
    discard_unfinished_render,
    find_unfinished_render,
    make_picture_dir,
    parse_reference_image_paths,
    parse_video_paths,
    SleepInhibitor,
    SystemTelemetry,
    ThreadOptimizer
)
CREATE_NO_WINDOW = PlatformManager.get_creation_flags()


class JsonStreamQueueProxy:
    """
    Queue proxy that serializes progress, review data, and status events
    directly to stdout as JSON lines for consumption by native frontends (e.g. FocusMac SwiftUI).
    """
    def __init__(self, thumb_dir: Optional[Path] = None):
        self.thumb_dir = thumb_dir  # made with the first thumbnail; most commands have none
        self._lock = threading.Lock()

    def _emit(self, obj: dict):
        try:
            line = json.dumps(obj, ensure_ascii=False)
            # Scan and render threads report at the same time; keep their lines whole
            with self._lock:
                sys.stdout.write(f"{line}\n")
                sys.stdout.flush()
        except Exception as e:
            logging.debug(f"JsonStream emit error: {e}")

    def put(self, item: Tuple[Any, ...]):
        if not isinstance(item, tuple) or len(item) == 0:
            return
        tag = item[0]
        try:
            if tag == "log" and len(item) >= 2:
                self._emit({"type": "log", "message": str(item[1])})
            elif tag == "progress" and len(item) >= 3:
                self._emit({"type": "progress", "val": float(item[1]), "status": str(item[2])})
            elif tag == "episode_progress" and len(item) >= 2:
                data = item[1]
                cur_ep, tot_eps, ep_name, ep_prog, tot_prog = data[:5]
                ep_eta = str(data[5]) if len(data) > 5 else ""
                batch_eta = str(data[6]) if len(data) > 6 else ""
                payload = {
                    "type": "episode_progress",
                    "cur": int(cur_ep),
                    "tot": int(tot_eps),
                    "name": str(ep_name),
                    "ep_prog": float(ep_prog),
                    "tot_prog": float(tot_prog)
                }
                if ep_eta:
                    payload["ep_eta"] = ep_eta
                if batch_eta:
                    payload["batch_eta"] = batch_eta
                self._emit(payload)
            elif tag == "gallery_progress" and len(item) >= 3:
                self._emit({"type": "gallery_progress", "val": float(item[1]), "status": str(item[2])})
            elif tag == "gallery_status" and len(item) >= 2:
                self._emit({"type": "gallery_status", "status": str(item[1])})
            elif tag == "gallery_error" and len(item) >= 2:
                self._emit({"type": "gallery_error", "error": str(item[1])})
            elif tag == "gallery_results" and len(item) >= 2:
                self._emit({"type": "gallery_results", "clusters": item[1]})
            elif tag == "show_review_checklist" and len(item) >= 2:
                intervals, thumbs = item[1]
                ratings = item[2] if len(item) > 2 else []
                if self.thumb_dir is None and any(thumb is not None for thumb in thumbs):
                    self.thumb_dir = make_picture_dir("focus_thumbs_")
                clips_payload = []
                for idx, interval in enumerate(intervals):
                    if len(interval) >= 4:
                        src_v, s, e, avg_x = str(interval[0]), float(interval[1]), float(interval[2]), float(interval[3])
                    else:
                        src_v, s, e, avg_x = "", float(interval[0]), float(interval[1]), float(interval[2]) if len(interval) > 2 else 0.5
                    
                    thumb_path = ""
                    if idx < len(thumbs) and thumbs[idx] is not None:
                        t_path = self.thumb_dir / f"clip_thumb_{idx:04d}.jpg"
                        try:
                            thumbs[idx].convert("RGB").save(t_path, "JPEG", quality=85)
                            thumb_path = str(t_path)
                        except Exception:
                            pass

                    clips_payload.append({
                        "id": idx,
                        "source": src_v,
                        "start": s,
                        "end": e,
                        "duration": round(e - s, 2),
                        "avg_x": avg_x,
                        "thumb_path": thumb_path,
                        **(ratings[idx] if idx < len(ratings) else {})
                    })
                self._emit({"type": "review_ready", "clips": clips_payload})
            elif tag == "render_complete" and len(item) >= 2:
                parts = [str(part) for part in item[2]] if len(item) > 2 else [str(item[1])]
                self._emit({"type": "render_complete", "output": str(item[1]), "parts": parts})
            elif tag == "error" and len(item) >= 2:
                self._emit({"type": "error", "message": str(item[1])})
            elif tag == "audio_tracks" and len(item) >= 2:
                self._emit({"type": "audio_tracks", "tracks": item[1]})
            elif tag == "master_concat_complete" and len(item) >= 2:
                self._emit({"type": "master_concat_complete", "output": str(item[1])})
        except Exception as e:
            logging.debug(f"Error handling tag {tag}: {e}")


def install_cancel_handlers(generator: ScenePackGenerator, watch_parent: bool = False) -> dict:
    """
    Turns Ctrl+C, a termination request and (optionally) the death of the parent app into an orderly cancel:
    FFmpeg children are stopped and the temporary folder, often many gigabytes, is removed.
    When the terminal or the app goes away (hang-up) nobody decided to give the render up, so finished clips stay.
    """
    received = {"signal": None}

    def handle(signum, _frame):
        received["signal"] = signum
        generator.cancel(keep_finished=signum == getattr(signal, "SIGHUP", None))

    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), handle)

    if watch_parent and hasattr(os, "getppid"):
        parent = os.getppid()

        def watch():
            while os.getppid() == parent:
                time.sleep(2)
            generator.cancel(keep_finished=True)

        threading.Thread(target=watch, daemon=True).start()
    return received


def default_output_path(first_video: Path, video_count: int, ext: str) -> Path:
    name = f"{first_video.stem}_scenepack.{ext}" if video_count == 1 else f"{first_video.parent.name or 'Focus'} - Master Scenepack.{ext}"
    return first_video.parent / name


def main():
    parser = argparse.ArgumentParser(description="Focus Scenepack Generator CLI & Native Bridge.")
    parser.add_argument("-v", "--video", type=str, help="Path to the input video file (or comma-separated paths).")
    parser.add_argument("-i", "--image", type=str, help="Path to reference face image(s), or comma/semicolon-separated paths.")
    parser.add_argument("-o", "--output", type=str, help="Path to save the output scenepack video.")
    parser.add_argument("--mode", type=str, default="Real Faces", choices=["Real Faces", "Anime"], help="Detection mode.")
    parser.add_argument("--pad-before", type=float, default=2.0, help="Seconds of padding before a detected face.")
    parser.add_argument("--pad-after", type=float, default=2.0, help="Seconds of padding after a detected face.")
    parser.add_argument("--max-gap", type=float, default=1.5, help="Tolerance for bridging short detection gaps in seconds.")
    parser.add_argument("--min-scene", type=float, default=1.0, help="Minimum scene length duration in seconds.")
    parser.add_argument("--skip-frames", type=int, default=15, help="Process every Nth frame.")
    parser.add_argument("--vad", action="store_true", help="Enable Voice Activity Detection.")
    parser.add_argument("--vad-buffer", type=int, default=300, help="VAD padding buffer in milliseconds.")
    parser.add_argument("--vad-speaker", action="store_true", help="Enable Speaker Voice Matching.")
    parser.add_argument("--vad-speaker-threshold", type=float, default=0.68, help="Speaker cosine similarity threshold.")
    parser.add_argument("--skip-intro", action="store_true", help="Skip Opening/Intro.")
    parser.add_argument("--skip-outro", action="store_true", help="Skip Ending/Outro.")
    parser.add_argument("--intro-mode", type=str, default="Auto Chapters (MKV/MP4)", help="Intro detection mode.")
    parser.add_argument("--intro-duration", type=float, default=90.0, help="Fallback intro duration.")
    parser.add_argument("--aspect", type=str, default="16:9 Original", help="Output aspect ratio.")
    parser.add_argument("--quality", type=str, default="Auto (Match Source Bitrate)", help="Export video quality preset.")
    parser.add_argument("--video-codec", type=str, default="auto", choices=["auto", "h264", "hevc", "h265", "av1", "prores"], help="Video compression codec (auto, h264, hevc, av1, prores).")
    parser.add_argument("--container", type=str, default="auto", choices=["auto", "mp4", "mkv", "mov"], help="Output container format (mp4, mkv, mov).")
    parser.add_argument("--audio-track", type=int, default=0, help="Audio stream index to preserve (or -1 for all tracks).")
    parser.add_argument("--tolerance", type=float, default=0.6, help="Face recognition distance tolerance.")
    parser.add_argument("--json-stream", action="store_true", help="Emit real-time progress events as JSON lines on stdout.")
    parser.add_argument("--scan-only", action="store_true", help="Perform scan and prepare review list without final render.")
    parser.add_argument("--intervals-json-file", type=str, help="Path to JSON file with reviewed clip intervals to render directly.")
    parser.add_argument("--get-audio-tracks", action="store_true", help="Query and print audio streams as JSON for video file.")
    parser.add_argument("--export-clips-folder", action="store_true", help="Export individual scene clips folder alongside master scenepack.")
    parser.add_argument("--no-crop-black-bars", action="store_true", help="Disable automatic letterbox/pillarbox detection and cropping.")
    parser.add_argument("--export-xml", action="store_true", default=True, help="Export Premiere Pro / DaVinci Resolve FCPXML timeline.")
    parser.add_argument("--no-export-xml", dest="export_xml", action="store_false", help="Disable timeline XML export.")
    parser.add_argument("--snap-cuts", action="store_true", default=True, help="Snap clip boundaries to camera shot cuts.")
    parser.add_argument("--no-snap-cuts", dest="snap_cuts", action="store_false", help="Disable shot boundary snapping.")
    parser.add_argument("--normalize-audio", action="store_true", default=False, help="Normalize audio to ITU-R BS.1770 / EBU R128 (-16 LUFS, True Peak -1.5 dB).")
    parser.add_argument("--deinterlace", action="store_true", default=False, help="Apply motion-adaptive bwdif deinterlacing for 1080i/DVD footage.")
    parser.add_argument("--fps", type=float, default=None, help="Conform output framerate (e.g. 23.976, 24, 29.97, 60).")
    parser.add_argument("--prevent-sleep", action="store_true", default=False, help="Inhibit system & display sleep during processing.")
    parser.add_argument("--gallery-scan", action="store_true", help="Discover the characters in the video and save a portrait of each one.")
    parser.add_argument("--rate-clips", action="store_true", help="Score every clip and mark solo scenes, repeats and burned-in text.")
    parser.add_argument("--best-clips", type=int, default=0, help="Keep only this many of the best scored clips.")
    parser.add_argument("--best-minutes", type=float, default=0.0, help="Keep the best scored clips up to this total length.")
    parser.add_argument("--company", choices=["any", "solo", "together"], default="any", help="Keep only clips where nobody else's face is visible, or those with --with-character.")
    parser.add_argument("--with-character", type=str, default=None, help="Image or saved name of the second character for --company together.")
    parser.add_argument("--skip-repeats", action="store_true", help="Keep one of the clips that show the same shots (recaps, flashbacks, openings).")
    parser.add_argument("--skip-text", action="store_true", help="Leave out clips with burned-in subtitles or captions.")
    parser.add_argument("--save-character", type=str, default=None, metavar="NAME", help="Save the image given with -i in the character library.")
    parser.add_argument("--list-characters", action="store_true", help="Print the character library as JSON.")
    parser.add_argument("--max-size-gb", type=float, default=None, help="Fit the scenepack into this size; lowers the bitrate, then splits it into parts.")
    parser.add_argument("--resume", action="store_true", help="Continue the last interrupted render with the settings it was started with.")
    parser.add_argument("--unfinished", action="store_true", help="Print the interrupted render that can be resumed as JSON.")
    parser.add_argument("--discard-unfinished", action="store_true", help="Delete the finished clips of the interrupted render.")
    parser.add_argument("--threads", type=int, default=None, help="Number of worker threads (default: None for auto-tuned detection).")

    args = parser.parse_args()

    if args.threads is not None:
        ThreadOptimizer.set_thread_override(args.threads)

    # Paths and media titles are not limited to the console's code page
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")

    # 1. Query Audio Tracks mode
    if args.get_audio_tracks:
        if not args.video:
            print(json.dumps({"error": "Missing video path"}))
            sys.exit(1)
        gen = ScenePackGenerator()
        tracks = gen.get_audio_tracks(args.video)
        out = [{"index": idx, "label": lbl} for idx, lbl in tracks]
        print(json.dumps({"type": "audio_tracks", "tracks": out}))
        sys.exit(0)

    if args.list_characters:
        print(json.dumps({"type": "characters", "characters": CharacterLibrary.load()}, ensure_ascii=False))
        return
    saved = {c["name"].casefold(): c["image"] for c in CharacterLibrary.load()}
    for option in ("image", "with_character"):
        name = getattr(args, option)
        if name and not os.path.exists(name):
            setattr(args, option, saved.get(name.strip().casefold(), name))
    if args.save_character:
        if not args.image:
            parser.error("--save-character needs an image, see -i")
        print(f"Saved: {CharacterLibrary.save(args.save_character, args.image, args.mode)}")
        return
    if args.company == "together" and not args.with_character:
        parser.error("--company together needs the second character, see --with-character")

    if args.discard_unfinished:
        discard_unfinished_render()
        return
    if args.unfinished:
        job = find_unfinished_render()
        print(json.dumps({"type": "unfinished_render", "job": job and {k: job[k] for k in ("output", "done", "total")}}, ensure_ascii=False))
        return

    if not args.resume and (not args.video or not (args.intervals_json_file or args.image or args.gallery_scan)):
        parser.print_help()
        sys.exit(1)

    queue = JsonStreamQueueProxy() if args.json_stream else None
    generator = ScenePackGenerator(log_queue=queue, frame_skip=max(1, args.skip_frames), mode=args.mode, tolerance=args.tolerance)
    received = install_cancel_handlers(generator, watch_parent=args.json_stream)

    try:
        if args.prevent_sleep:
            SleepInhibitor.prevent_sleep()
        run(args, generator, queue)
        # The gallery returns what it found instead of raising
        if generator.is_cancelled:
            raise OperationCancelled()
    except OperationCancelled:
        logging.info("Interrupted. Finished clips were kept, --resume continues." if generator.keep_finished else "Cancelled. Temporary files were removed.")
        if args.prevent_sleep:
            SleepInhibitor.allow_sleep()
        if received["signal"] is not None and os.name == "posix":
            # Die from the same signal, so the caller sees a cancelled process and not a failed one
            signal.signal(received["signal"], signal.SIG_DFL)
            os.kill(os.getpid(), received["signal"])
        sys.exit(130)
    except Exception as e:
        logging.error(f"Scenepack processing failed: {str(e)}")
        if queue:
            queue.put(("error", str(e)))
        sys.exit(1)
    finally:
        if args.prevent_sleep:
            SleepInhibitor.allow_sleep()


def run(args: argparse.Namespace, generator: ScenePackGenerator, queue: Optional[JsonStreamQueueProxy]) -> None:
    def report_render(result: Optional[Path]) -> None:
        if queue:
            queue.put(("render_complete", result, generator.last_outputs or [result]))
        else:
            for part in generator.last_outputs or [result]:
                print(f"Saved: {part}")

    if args.resume:
        job = find_unfinished_render()
        if job is None:
            raise ValueError("There is no interrupted render to continue.")
        if job["missing"]:
            raise FileNotFoundError(f"Source video not found: {job['missing'][0]}. Connect the drive to continue; the finished clips are kept.")
        clips = [(clip["source"], clip["start"], clip["end"], clip["avg_x"]) for clip in job["clips"]]
        report_render(generator.extract_and_concat(Path(clips[0][0]), clips, Path(job["output"]), **job["options"]))
        return

    video_paths = parse_video_paths(args.video)
    ext = args.container if args.container != "auto" else "mp4"
    if args.output:
        output_path = Path(args.output).resolve()
        if args.container != "auto":
            output_path = apply_container_extension(output_path, args.container)
    else:
        output_path = default_output_path(video_paths[0], len(video_paths), ext)

    # Telemetry & Session Configuration Diagnostic Banner
    session_config = {
        "mode": args.mode,
        "video_name": ", ".join(p.name for p in video_paths),
        "character_name": Path(args.image).name if args.image else ("Review Intervals List" if args.intervals_json_file else "All Faces"),
        "pad_before": args.pad_before,
        "pad_after": args.pad_after,
        "max_gap": args.max_gap,
        "min_scene": args.min_scene,
        "frame_skip": args.skip_frames,
        "video_codec": args.video_codec,
        "container": args.container,
        "quality": args.quality,
        "vad": args.vad,
        "vad_buffer": args.vad_buffer,
        "vad_speaker": args.vad_speaker,
        "vad_speaker_threshold": args.vad_speaker_threshold,
        "snap_cuts": args.snap_cuts,
        "skip_intro": args.skip_intro,
        "skip_outro": args.skip_outro,
        "export_clips_folder": args.export_clips_folder,
        "export_xml": args.export_xml,
    }
    for bline in SystemTelemetry.format_session_banner(session_config):
        logging.info(bline)
        if queue:
            queue.put(("log", bline))

    render_options = dict(
        aspect_ratio=args.aspect,
        audio_track_index=args.audio_track,
        export_quality=args.quality,
        video_codec=args.video_codec,
        container_format=args.container,
        export_clips_folder=args.export_clips_folder,
        auto_crop_black_bars=not args.no_crop_black_bars,
        export_timeline_xml=args.export_xml,
        audio_normalize=args.normalize_audio,
        deinterlace=args.deinterlace,
        export_fps=args.fps,
        max_size_gb=args.max_size_gb
    )

    # 2. Character gallery
    if args.gallery_scan:
        report = (lambda value, status: queue.put(("gallery_progress", value, status))) if queue else None
        clusters = generator.discover_characters(video_paths[0], on_progress=report)
        found = [{k: c[k] for k in ("id", "count", "crop_path")} for c in clusters]
        if queue:
            queue.put(("gallery_results", found))
        else:
            print(json.dumps(found, indent=2, ensure_ascii=False))
        return

    # 3. Direct Render from Reviewed Intervals (skips re-scanning!)
    if args.intervals_json_file:
        with open(args.intervals_json_file, "r", encoding="utf-8") as f:
            raw_intervals = json.load(f)
        if isinstance(raw_intervals, dict):
            raw_intervals = raw_intervals.get("intervals", [])
        render_intervals = [
            (item.get("source") or str(video_paths[0]), float(item.get("start", 0.0)), float(item.get("end", 0.0)), float(item.get("avg_x", 0.5)))
            for item in raw_intervals
        ]
        if not render_intervals:
            raise ValueError("The list of clips to render is empty.")
        logging.info(f"Direct rendering {len(render_intervals)} reviewed clips to: {output_path}")
        report_render(generator.extract_and_concat(
            video_path=Path(render_intervals[0][0]), intervals=render_intervals, output_path=output_path, **render_options
        ))
        return

    ref_paths = parse_reference_image_paths(args.image)
    scan_options = dict(
        video_path=video_paths,
        ref_image_path=ref_paths if len(ref_paths) > 1 else ref_paths[0],
        padding_before=max(0.0, args.pad_before),
        padding_after=max(0.0, args.pad_after),
        max_gap_tolerance=max(0.0, args.max_gap),
        min_scene_duration=max(0.0, args.min_scene),
        vad_enabled=args.vad,
        vad_buffer=args.vad_buffer,
        vad_speaker_enabled=args.vad_speaker,
        vad_speaker_threshold=args.vad_speaker_threshold,
        skip_intro=args.skip_intro,
        skip_outro=args.skip_outro,
        intro_mode=args.intro_mode,
        intro_duration=args.intro_duration,
        tolerance=args.tolerance,
        snap_to_shots=args.snap_cuts
    )

    rules = dict(best_clips=args.best_clips, best_minutes=args.best_minutes, company=args.company,
                 skip_repeats=args.skip_repeats, skip_text=args.skip_text)
    selecting = args.best_clips > 0 or args.best_minutes > 0 or args.company != "any" or args.skip_repeats or args.skip_text
    companion = parse_reference_image_paths(args.with_character) if args.with_character else None

    # 4. Full generation
    if not args.scan_only:
        result = generator.generate(output_path=output_path, selection=rules if selecting else None, companion_image=companion, **scan_options, **render_options)
        if result is None:
            raise RuntimeError("Nothing was rendered: the character was not found, or no clip matches the selection rules.")
        report_render(result)
        return

    # 5. Scan & Review
    intervals = generator.scan_and_prepare(audio_track_index=args.audio_track, **scan_options)
    normalized_intervals = [
        item if len(item) >= 4 else (str(video_paths[0]), float(item[0]), float(item[1]), float(item[2]) if len(item) > 2 else 0.5)
        for item in intervals
    ]

    logging.info(f"Scanning complete! Generating thumbnails for {len(normalized_intervals)} detected scene clips...")
    thumbnails = generator.extract_thumbnails(normalized_intervals)
    ratings = []
    if args.rate_clips or selecting:
        reports, keep = generator.rate_and_select(video_paths, normalized_intervals, scan_options["ref_image_path"], companion, **rules)
        ratings = [dict(report, selected=kept) for report, kept in zip(reports, keep)]
    if queue:
        queue.put(("show_review_checklist", (normalized_intervals, thumbnails), ratings))
    else:
        print(json.dumps({"type": "review_ready", "intervals": normalized_intervals, "ratings": ratings}))


if __name__ == "__main__":
    main()
