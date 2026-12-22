"""
Points the home folder at a throw-away directory. Every test module imports this first:
the GUI and the scanner save settings, presets, scan checkpoints and logs in the home folder,
and a test run must never overwrite the real ones.
"""
import atexit
import os
import shutil
import tempfile

HOME = tempfile.mkdtemp(prefix="focus_tests_home_")
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
for _name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
    os.environ[_name] = HOME
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
