"""
Runs the test suite. On GitHub every failure is also written as an annotation: those are shown on the
pull request and can be read by anybody, while the log needs an account with access.
"""
import os
import sys
import time
import unittest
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


def main() -> int:
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    result = unittest.TextTestRunner(resultclass=TimedResult).run(unittest.defaultTestLoader.discover("tests"))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
        problems = result.failures + result.errors
        if problems:
            annotate("error", "Failed tests", "\n".join(test.id() for test, _ in problems)[:MAX_LENGTH])
        # The end of a traceback says what went wrong
        details = group((f"{test.id()}\n{trace.strip()[-1500:]}" for test, trace in problems), MAX_LENGTH)
        for page, _ in zip(details, range(MAX_ANNOTATIONS - 1)):
            annotate("error", "Details", page)
        slowest = sorted(result.seconds.items(), key=lambda item: -item[1])[:15]
        from scenepack_generator_backend import ScenePackGenerator
        generator = ScenePackGenerator()
        annotate("notice", "Encoders used on this computer", "\n".join(
            f"{wanted}: {' '.join([codec, *options])}" for wanted in ("auto", "h264", "hevc", "av1")
            for codec, options in [generator._get_best_video_codec_and_args(wanted)]))
        annotate("notice", "Slowest tests", "\n".join(f"{seconds:6.1f} s  {name}" for name, seconds in slowest))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
