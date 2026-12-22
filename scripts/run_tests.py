"""
Runs the test suite, every test file in its own process and several at a time. In one process the windows of
all GUI tests add up and each new one takes longer.

On GitHub every failure is also written as an annotation: those are shown on the pull request and can be read
by anybody, while the log needs an account with access.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# GitHub shows at most 10 annotations of one kind per step and cuts each after 4096 characters
MAX_ANNOTATIONS, MAX_LENGTH = 10, 4000


class TimedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seconds = {}

    def startTest(self, test):
        self._started = time.monotonic()
        super().startTest(test)

    def stopTest(self, test):
        self.seconds[test.id()] = time.monotonic() - self._started
        super().stopTest(test)


def run_file(name: str, report: str) -> int:
    """The child process: runs one test file and leaves a report for the parent."""
    sys.path.insert(0, str(ROOT))
    result = unittest.TextTestRunner(resultclass=TimedResult).run(unittest.defaultTestLoader.discover("tests", pattern=name))
    problems = [(test.id(), trace) for test, trace in result.failures + result.errors]
    problems += [(test.id(), "This test was expected to fail.") for test in result.unexpectedSuccesses]
    Path(report).write_text(json.dumps({"problems": problems, "seconds": result.seconds, "skipped": len(result.skipped)}), encoding="utf-8")
    return 0 if result.wasSuccessful() else 1


def start_file(name: str) -> dict:
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.json"
        child = subprocess.run([sys.executable, __file__, name, str(report)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = child.stdout.decode("utf-8", "replace")
        print(f"===== {name}\n{output}", flush=True)
        if report.exists():
            return json.loads(report.read_text(encoding="utf-8"))
        return {"problems": [(name, f"The process ended with code {child.returncode}.\n{output}")], "seconds": {}, "skipped": 0}


def annotate(kind: str, title: str, message: str) -> None:
    for char, code in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A")):
        message = message.replace(char, code)
    print(f"::{kind} title={title}::{message}", flush=True)


def group(texts, size):
    """Joins short texts, so that many failures fit into few annotations."""
    page = ""
    for text in texts:
        if page and len(page) + len(text) + 2 > size:
            yield page
            page = ""
        page += ("\n\n" if page else "") + text
    if page:
        yield page


def encoders() -> str:
    """Which encoders this computer offers; half of the engine depends on it."""
    code = ("from scenepack_generator_backend import ScenePackGenerator as G; g = G()\n"
            "for wanted in ('auto', 'h264', 'hevc', 'av1'):\n"
            "    codec, options = g._get_best_video_codec_and_args(wanted); print(wanted + ':', codec, *options)")
    return subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    os.chdir(ROOT)
    if len(sys.argv) == 3:
        return run_file(*sys.argv[1:])

    # The longest files first, so that none of them runs alone at the end
    files = sorted((ROOT / "tests").glob("test_*.py"), key=lambda file: -file.stat().st_size)
    with ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as executor:
        reports = list(executor.map(start_file, [file.name for file in files]))
    problems = [problem for report in reports for problem in report["problems"]]
    seconds = {name: value for report in reports for name, value in report["seconds"].items()}
    print(f"{len(seconds)} tests in {len(files)} files, {len(problems)} failed, {sum(report['skipped'] for report in reports)} skipped")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        if problems:
            annotate("error", "Failed tests", "\n".join(name for name, _ in problems)[:MAX_LENGTH])
        # The end of a traceback says what went wrong
        details = group((f"{name}\n{trace.strip()[-1500:]}" for name, trace in problems), MAX_LENGTH)
        for page, _ in zip(details, range(MAX_ANNOTATIONS - 1)):
            annotate("error", "Details", page)
        annotate("notice", "Encoders used on this computer", encoders())
        slowest = sorted(seconds.items(), key=lambda item: -item[1])[:15]
        annotate("notice", "Slowest tests", "\n".join(f"{value:6.1f} s  {name}" for name, value in slowest))
    return 1 if problems or not seconds else 0


if __name__ == "__main__":
    sys.exit(main())
