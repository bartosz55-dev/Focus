#!/usr/bin/env python3
"""
Copies the license texts of everything a Focus package contains into one folder.
Usage: python3 scripts/collect_licenses.py <target folder>
"""
import importlib.metadata
import shutil
import sys
import sysconfig
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
PACKAGES = ("numpy", "opencv-python", "dlib", "face_recognition", "face_recognition_models", "Pillow",
            "PySide6", "shiboken6", "certifi", "pyinstaller", "click")


def collect(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for text in (ROOT_DIR / "licenses").glob("*.txt"):
        shutil.copy2(text, target / text.name)
    shutil.copy2(ROOT_DIR / "THIRD_PARTY_NOTICES.md", target / "THIRD_PARTY_NOTICES.md")

    python_license = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
    if python_license.is_file():
        shutil.copy2(python_license, target / "Python.txt")

    for name in PACKAGES:
        try:
            distribution = importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        texts = [f for f in distribution.files or [] if f.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE"))]
        for number, text in enumerate(texts):
            source = Path(distribution.locate_file(text))
            if source.is_file():
                shutil.copy2(source, target / f"{name}{'' if number == 0 else f'-{number + 1}'}.txt")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    collect(Path(sys.argv[1]))
    print(f"License texts copied to {sys.argv[1]}")
