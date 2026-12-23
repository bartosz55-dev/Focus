#!/usr/bin/env python3
"""
Finishes the Mac app built by PyInstaller: writes the version into it and signs it.
PyInstaller's command line has no option for the version, so Finder shows 0.0.0, and when it cannot sign the app
it only prints a warning. macOS treats a downloaded app with a broken signature as damaged.
Usage: python3 scripts/finish_mac_app.py <path to the .app>
"""
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
# Parts of PySide6 that Focus does not use and that break the signature: Qt Assistant, Designer and Linguist, because
# codesign refuses the links PyInstaller puts into them, and object files, which can only be signed in extended attributes
LEFTOVERS = ("*.app", "*__dot__app", "Qt/qml/**/objects-*")


def engine_version() -> str:
    source = (ROOT_DIR / "scenepack_generator_backend.py").read_text(encoding="utf-8")
    found = re.search(r'^APP_VERSION\s*=\s*"v(\d+(?:\.\d+)+)"', source, re.MULTILINE)
    if not found:
        sys.exit("Could not find APP_VERSION in scenepack_generator_backend.py")
    return found.group(1)


def finish(app: Path) -> str:
    for leftover in [path for pattern in LEFTOVERS for path in app.glob(f"Contents/*/PySide6/{pattern}")]:
        if leftover.is_symlink():
            leftover.unlink()
        else:
            shutil.rmtree(leftover)

    version = engine_version()
    info_plist = app / "Contents" / "Info.plist"
    info = plistlib.loads(info_plist.read_bytes())
    info["CFBundleShortVersionString"] = info["CFBundleVersion"] = version
    info_plist.write_bytes(plistlib.dumps(info))

    # Last, because the signature covers everything above. It has to hold without extended attributes: a zip file
    # does not carry them, and Uruchom_Focus.command and the app itself remove them.
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app)], check=True)
    subprocess.run(["xattr", "-cr", str(app)])
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    return version


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(f"{sys.argv[1]} is signed and has version {finish(Path(sys.argv[1]))}")
