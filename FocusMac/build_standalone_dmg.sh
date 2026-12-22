#!/usr/bin/env bash
set -e

# ==============================================================================
# Focus macOS Standalone DMG Builder (Zero-Dependency Plug-and-Play)
# Bundles Focus.app with embedded static FFmpeg and packages it into a distributable .dmg
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
OUTPUT_DIR="${ROOT_DIR}/dist_mac"
APP_BUNDLE="${OUTPUT_DIR}/Focus.app"
APP_BIN_DIR="${APP_BUNDLE}/Contents/Resources/bin"
DMG_NAME="Focus-macOS-AppleSilicon.dmg"
FINAL_DMG="${OUTPUT_DIR}/${DMG_NAME}"
VOL_NAME="Focus Installer"

echo "=========================================="
echo " Focus Standalone macOS DMG Builder       "
echo "=========================================="

# 1. Always build Focus.app from the current sources; a leftover bundle would ship the previous version
echo "==> Building Focus.app..."
"${SCRIPT_DIR}/build_mac.sh"
# The development venv is a link into this computer and means nothing on anyone else's
rm -f "${APP_BUNDLE}/Contents/Resources/venv"

# 2. Ensure embedded static FFmpeg & FFprobe are bundled (Zero-Dependency)
rm -rf "${APP_BIN_DIR}"
mkdir -p "${APP_BIN_DIR}"

# A GPL build without nonfree parts, so it may be passed on (see THIRD_PARTY_NOTICES.md).
# scenepack_generator_backend.py downloads the same files when the app has no FFmpeg.
FFMPEG_VERSION="9.1"
FFMPEG_URL="https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1"
FFMPEG_SHA256="1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1"
FFPROBE_SHA256="6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd"
CACHE_DIR="${ROOT_DIR}/.bin_cache/ffmpeg-${FFMPEG_VERSION}"
mkdir -p "${CACHE_DIR}"

bundle_tool() {
    local name="$1" expected="$2" archive="${CACHE_DIR}/$1.zip"
    if [ ! -f "${archive}" ]; then
        echo "==> Downloading ${name} ${FFMPEG_VERSION} (Apple Silicon)..."
        curl -fsSL "${FFMPEG_URL}/${name}.zip" -o "${archive}.part"
        mv "${archive}.part" "${archive}"
    fi
    if ! echo "${expected}  ${archive}" | shasum -a 256 -c - >/dev/null; then
        echo "Error: ${archive} is not the expected file. Delete it and try again."
        exit 1
    fi
    unzip -qo "${archive}" "${name}" -d "${APP_BIN_DIR}"
    chmod +x "${APP_BIN_DIR}/${name}"
    if "${APP_BIN_DIR}/${name}" -L 2>/dev/null | grep -qi "not legally redistributable"; then
        echo "Error: this build of ${name} must not be redistributed."
        exit 1
    fi
    echo "Bundled ${name} ${FFMPEG_VERSION} -> ${APP_BIN_DIR}/${name}"
}
bundle_tool ffmpeg "${FFMPEG_SHA256}"
bundle_tool ffprobe "${FFPROBE_SHA256}"

# 3. Compile and bundle standalone AI Engine (focus-engine) if PyInstaller is available
ENGINE_TARGET="${APP_BUNDLE}/Contents/Resources/engine"
if [ ! -f "${ENGINE_TARGET}/focus-engine" ]; then
    PYINSTALLER=""
    if [ -x "${ROOT_DIR}/venv/bin/pyinstaller" ]; then
        PYINSTALLER="${ROOT_DIR}/venv/bin/pyinstaller"
    elif command -v pyinstaller >/dev/null 2>&1; then
        PYINSTALLER="pyinstaller"
    fi

    if [ -n "${PYINSTALLER}" ]; then
        echo "==> Compiling standalone Focus AI Engine (focus-engine)..."
        ENGINE_BUILD_DIR="${ROOT_DIR}/build_engine"
        ENGINE_DIST_DIR="${ROOT_DIR}/dist_engine"
        rm -rf "${ENGINE_BUILD_DIR}" "${ENGINE_DIST_DIR}"

        "${PYINSTALLER}" --onedir --clean --noconfirm --name focus-engine \
            --collect-all cv2 \
            --collect-all face_recognition_models \
            --collect-all face_recognition \
            --collect-all dlib \
            --collect-all PIL \
            --add-data "${ROOT_DIR}/models:models" \
            --distpath "${ENGINE_DIST_DIR}" \
            --workpath "${ENGINE_BUILD_DIR}" \
            "${ROOT_DIR}/scenepack_generator.py"

        rm -rf "${ENGINE_TARGET}"
        mkdir -p "${APP_BUNDLE}/Contents/Resources"
        cp -R "${ENGINE_DIST_DIR}/focus-engine" "${ENGINE_TARGET}"
        chmod +x "${ENGINE_TARGET}/focus-engine"
        rm -rf "${ENGINE_BUILD_DIR}" "${ENGINE_DIST_DIR}"
        echo "Bundled standalone focus-engine -> ${ENGINE_TARGET}"
    else
        echo "Note: pyinstaller not found in venv or PATH. Standalone engine compilation skipped (falling back to Python scripts)."
    fi
else
    echo "Standalone focus-engine already bundled -> ${ENGINE_TARGET}"
fi

# License texts of everything in the package
LICENSE_PYTHON="python3"
[ -x "${ROOT_DIR}/venv/bin/python3" ] && LICENSE_PYTHON="${ROOT_DIR}/venv/bin/python3"
"${LICENSE_PYTHON}" "${ROOT_DIR}/scripts/collect_licenses.py" "${APP_BUNDLE}/Contents/Resources/licenses"

# 4. Clean extended attributes and re-sign bundle
echo "==> Sanitizing permissions and re-signing Focus.app bundle..."
xattr -cr "${APP_BUNDLE}" 2>/dev/null || true
codesign --force --deep --sign - "${APP_BUNDLE}"

# 5. Create DMG
echo "==> Creating DMG file: ${DMG_NAME}..."
rm -f "${FINAL_DMG}"

# Create staging directory
STAGE_DIR="${OUTPUT_DIR}/dmg_staging"
rm -rf "${STAGE_DIR}"
mkdir -p "${STAGE_DIR}"

# Copy Focus.app and Applications symlink
cp -R "${APP_BUNDLE}" "${STAGE_DIR}/Focus.app"
ln -s /Applications "${STAGE_DIR}/Applications"

# Build compressed DMG
hdiutil create -volname "${VOL_NAME}" -srcfolder "${STAGE_DIR}" -ov -format UDZO "${FINAL_DMG}"

# Cleanup staging
rm -rf "${STAGE_DIR}"

DMG_SIZE=$(du -sh "${FINAL_DMG}" | cut -f1)
echo "=========================================="
echo " Standalone DMG Successfully Created!     "
echo " File: ${FINAL_DMG} (${DMG_SIZE})         "
echo "=========================================="
