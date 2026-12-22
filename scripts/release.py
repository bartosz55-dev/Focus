#!/usr/bin/env python3
"""
Focus - Automated Unified Release Script
Usage:
    python3 scripts/release.py <new_version> <build_number> [release_title]

Example:
    python3 scripts/release.py 2.4.0 240 "Ultra-Fast Multi-Angle Recognition"
"""

import sys
import re
import subprocess
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent

def update_python_versions(ver: str):
    v_ver = f"v{ver}" if not ver.startswith("v") else ver
    targets = [
        ROOT_DIR / "scenepack_generator_backend.py",
        ROOT_DIR / "scenepack_generator.py",
        ROOT_DIR / "scenepack_generator_gui_qt.py",
        ROOT_DIR / "scenepack_generator_gui.py",
    ]
    for p in targets:
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8")
        new_text = re.sub(r'APP_VERSION\s*=\s*"[^"]+"', f'APP_VERSION = "{v_ver}"', text)
        if text != new_text:
            p.write_text(new_text, encoding="utf-8")
            print(f"  ✓ Updated {p.name} -> {v_ver}")

def update_swift_versions(ver: str, build: str):
    # AppState.swift holds the only copy of the version; every view reads it from there
    p_state = ROOT_DIR / "FocusMac/Sources/FocusMac/Models/AppState.swift"
    t = p_state.read_text(encoding="utf-8")
    for name, value in (("appVersion", f"v{ver}"), ("appVersionShort", ver), ("appBuild", build)):
        t, count = re.subn(rf'(static let {name}: String = )"[^"]+"', rf'\g<1>"{value}"', t)
        if count != 1:
            sys.exit(f"  ! Could not find {name} in {p_state.name}. Nothing else was changed.")
    p_state.write_text(t, encoding="utf-8")
    print(f"  ✓ Updated AppState.swift -> v{ver} (Build {build})")

    # build_mac.sh
    p_sh = ROOT_DIR / "FocusMac/build_mac.sh"
    if p_sh.exists():
        t = p_sh.read_text(encoding="utf-8")
        t = re.sub(r'<key>CFBundleShortVersionString</key>\s*<string>[^<]+</string>',
                   f'<key>CFBundleShortVersionString</key>\n    <string>{ver}</string>', t)
        t = re.sub(r'<key>CFBundleVersion</key>\s*<string>[^<]+</string>',
                   f'<key>CFBundleVersion</key>\n    <string>{build}</string>', t)
        p_sh.write_text(t, encoding="utf-8")
        print(f"  ✓ Updated build_mac.sh Info.plist template -> {ver} ({build})")

def build_and_deploy_macos():
    build_script = ROOT_DIR / "FocusMac/build_mac.sh"
    if not build_script.exists():
        print("  ! build_mac.sh not found, skipping native build.")
        return

    print("==> Building native macOS app via build_mac.sh...")
    subprocess.run(["bash", str(build_script)], cwd=str(ROOT_DIR / "FocusMac"), check=True)

    dist_app = ROOT_DIR / "dist_mac/Focus.app"
    app_target = Path("/Applications/Focus.app")
    if dist_app.exists():
        print("==> Installing to /Applications/Focus.app...")
        subprocess.run(["pkill", "-f", "/Applications/Focus.app/Contents/MacOS/Focus"], check=False)
        subprocess.run(["rm", "-rf", str(app_target)], check=True)
        subprocess.run(["cp", "-R", str(dist_app), str(app_target)], check=True)
        print("  ✓ Successfully installed fresh Focus.app into /Applications!")

def main():
    if len(sys.argv) < 2:
        print("Usage: python3 scripts/release.py <version> [build_number]")
        sys.exit(1)

    ver = sys.argv[1].lstrip("v")
    build = sys.argv[2] if len(sys.argv) > 2 else ver.replace(".", "")

    print("==================================================")
    print(f" Starting Automated Release Workflow for v{ver} (Build {build})")
    print("==================================================")

    print("\n1. Updating Python versions...")
    update_python_versions(ver)

    print("\n2. Updating Swift / macOS Native versions...")
    update_swift_versions(ver, build)

    print("\n3. Building and installing macOS native bundle...")
    build_and_deploy_macos()

    print("\n==================================================")
    print(f" Release v{ver} prepared & installed successfully!")
    print(" Don't forget to add changelog entries and git commit!")
    print("==================================================")

if __name__ == "__main__":
    main()
