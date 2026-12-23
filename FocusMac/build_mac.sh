#!/usr/bin/env bash
set -e

# ==============================================================================
# Focus macOS Native (SwiftUI) Build & Packaging Script
# Produces a self-contained Focus.app bundle with native icon and ad-hoc signing.
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
BUILD_DIR="${SCRIPT_DIR}/.build"
OUTPUT_DIR="${ROOT_DIR}/dist_mac"
APP_NAME="Focus.app"
APP_BUNDLE="${OUTPUT_DIR}/${APP_NAME}"

echo "=========================================="
echo " Building Focus (macOS Native SwiftUI)    "
echo "=========================================="

# 1. Resolve Swift macro plugins if Xcode is available
EXTRA_SWIFT_FLAGS=()
XCODE_PLUGINS_DIR=""
# Xcode may live on an external drive
for DEVELOPER in "$(xcode-select -p 2>/dev/null)" /Applications/Xcode*.app/Contents/Developer /Volumes/*/Applications/Xcode*.app/Contents/Developer; do
    if [ -d "${DEVELOPER}/Platforms/MacOSX.platform/Developer/usr/lib/swift/host/plugins" ]; then
        XCODE_PLUGINS_DIR="${DEVELOPER}/Platforms/MacOSX.platform/Developer/usr/lib/swift/host/plugins"
        break
    fi
done

if [ -n "${XCODE_PLUGINS_DIR}" ]; then
    echo "Using Xcode Swift Macro Plugins: ${XCODE_PLUGINS_DIR}"
    EXTRA_SWIFT_FLAGS+=(
        -Xswiftc -plugin-path -Xswiftc "${XCODE_PLUGINS_DIR}"
        -Xswiftc -load-plugin-library -Xswiftc "${XCODE_PLUGINS_DIR}/libSwiftUIMacros.dylib"
    )
fi

# 2. Compile in Release mode
echo "==> Compiling Swift Package in Release mode..."
cd "${SCRIPT_DIR}"
# The odd expansion keeps macOS's own bash 3.2 from failing on an empty list
swift build -c release ${EXTRA_SWIFT_FLAGS[@]+"${EXTRA_SWIFT_FLAGS[@]}"}

RELEASE_BIN="${BUILD_DIR}/release/FocusMac"
if [ ! -f "${RELEASE_BIN}" ]; then
    echo "Error: Binary not found at ${RELEASE_BIN}" >&2
    exit 1
fi

# 3. Create .app bundle structure
echo "==> Creating macOS Application Bundle..."
rm -rf "${APP_BUNDLE}"
mkdir -p "${APP_BUNDLE}/Contents/MacOS"
mkdir -p "${APP_BUNDLE}/Contents/Resources"

# Copy binary as 'Focus'
cp "${RELEASE_BIN}" "${APP_BUNDLE}/Contents/MacOS/Focus"
chmod +x "${APP_BUNDLE}/Contents/MacOS/Focus"

# Copy App Icons if available
if [ -f "${ROOT_DIR}/icon.icns" ]; then
    cp "${ROOT_DIR}/icon.icns" "${APP_BUNDLE}/Contents/Resources/AppIcon.icns"
    echo "Copied icon.icns -> AppIcon.icns"
fi
if [ -f "${ROOT_DIR}/icon.png" ]; then
    cp "${ROOT_DIR}/icon.png" "${APP_BUNDLE}/Contents/Resources/icon.png"
    echo "Copied icon.png -> icon.png"
fi

# Copy Python backend scripts and AI models
cp "${ROOT_DIR}/scenepack_generator.py" "${APP_BUNDLE}/Contents/Resources/"
cp "${ROOT_DIR}/scenepack_generator_backend.py" "${APP_BUNDLE}/Contents/Resources/"
cp "${ROOT_DIR}/scenepack_analysis.py" "${APP_BUNDLE}/Contents/Resources/"
if [ -d "${ROOT_DIR}/models" ]; then
    cp -r "${ROOT_DIR}/models" "${APP_BUNDLE}/Contents/Resources/"
    echo "Bundled models/ -> Resources"
fi
if [ -f "${ROOT_DIR}/CHANGELOG.md" ]; then
    cp "${ROOT_DIR}/CHANGELOG.md" "${APP_BUNDLE}/Contents/Resources/"
    echo "Bundled CHANGELOG.md -> Resources"
fi
if [ -f "${ROOT_DIR}/FocusMac/Sources/FocusMac/Resources/changelog.json" ]; then
    cp "${ROOT_DIR}/FocusMac/Sources/FocusMac/Resources/changelog.json" "${APP_BUNDLE}/Contents/Resources/"
    echo "Bundled changelog.json -> Resources"
fi
echo "Bundled Python backend scripts & changelog -> Resources"

if [ -d "${ROOT_DIR}/venv" ]; then
    ln -sfn "${ROOT_DIR}/venv" "${APP_BUNDLE}/Contents/Resources/venv"
    echo "Linked project venv -> Resources/venv"
    mkdir -p "$HOME/Library/Application Support/Focus"
    ln -sfn "${ROOT_DIR}/venv" "$HOME/Library/Application Support/Focus/venv"
    echo "Linked project venv -> ~/Library/Application Support/Focus/venv"
fi

# 4. Generate Info.plist
cat << 'EOF' > "${APP_BUNDLE}/Contents/Info.plist"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleExecutable</key>
    <string>Focus</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>com.focus.scenepack</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>Focus</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>2.4.7</string>
    <key>CFBundleVersion</key>
    <string>247</string>
    <key>LSMinimumSystemVersion</key>
    <string>13.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSSupportsAutomaticGraphicsSwitching</key>
    <true/>
    <key>NSPrincipalClass</key>
    <string>NSApplication</string>
    <key>NSRequiresAquaSystemAppearance</key>
    <false/>
</dict>
</plist>
EOF

# 5. Ad-hoc Code Signing
echo "==> Ad-hoc signing ${APP_NAME}..."
codesign --force --deep --sign - "${APP_BUNDLE}"

echo "=========================================="
echo " Successfully built: ${APP_BUNDLE}"
echo " Size: $(du -sh "${APP_BUNDLE}" | cut -f1)"
echo "=========================================="
