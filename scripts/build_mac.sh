#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-.venv/bin/python}"
PYINSTALLER="${PYINSTALLER:-.venv/bin/pyinstaller}"

"$PYTHON" scripts/make_icons.py

rm -rf build dist

"$PYINSTALLER" \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
  --name "PXL Print & Cut" \
  --icon "assets/icon.icns" \
  --osx-bundle-identifier "com.pxlbuilt.printcut" \
  --add-data "app/static:app/static" \
  --hidden-import "uvicorn.logging" \
  --hidden-import "uvicorn.loops" \
  --hidden-import "uvicorn.loops.auto" \
  --hidden-import "uvicorn.protocols" \
  --hidden-import "uvicorn.protocols.http" \
  --hidden-import "uvicorn.protocols.http.auto" \
  --hidden-import "uvicorn.protocols.websockets" \
  --hidden-import "uvicorn.protocols.websockets.auto" \
  --hidden-import "uvicorn.lifespan" \
  --hidden-import "uvicorn.lifespan.on" \
  --hidden-import "zeroconf._utils.ipaddress" \
  --hidden-import "zeroconf._handlers.answers" \
  --collect-submodules "webview" \
  desktop.py

APP_PATH="$ROOT/dist/PXL Print & Cut.app"
PLIST="$APP_PATH/Contents/Info.plist"
APP_VER="$("$PYTHON" -c "from app.version import APP_VERSION; print(APP_VERSION)")"

# Set bundle version and macOS Local Network / Bonjour permissions
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $APP_VER" "$PLIST" 2>/dev/null || \
  /usr/libexec/PlistBuddy -c "Add :CFBundleShortVersionString string $APP_VER" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $APP_VER" "$PLIST" 2>/dev/null || \
  /usr/libexec/PlistBuddy -c "Add :CFBundleVersion string $APP_VER" "$PLIST"
/usr/libexec/PlistBuddy -c "Add :NSLocalNetworkUsageDescription string 'PXL Print & Cut connects to your local Wi-Fi printer and Siser Romeo/Juliet cutter.'" "$PLIST" 2>/dev/null || \
  /usr/libexec/PlistBuddy -c "Set :NSLocalNetworkUsageDescription 'PXL Print & Cut connects to your local Wi-Fi printer and Siser Romeo/Juliet cutter.'" "$PLIST"
/usr/libexec/PlistBuddy -c "Add :NSBonjourServices array" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :NSBonjourServices:0 string '_ipp._tcp'" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :NSBonjourServices:1 string '_ipps._tcp'" "$PLIST" 2>/dev/null || true

# Ad-hoc re-sign after Info.plist edit so macOS accepts the bundle locally
codesign --force --deep --sign - "$APP_PATH"

# Build drag-to-Applications DMG
ARCH="$(uname -m)"
DMG_STAGING="$ROOT/build/dmg_root"
DMG_OUT="$ROOT/dist/PXL-Print-Cut-macOS-${ARCH}.dmg"
rm -rf "$DMG_STAGING" "$DMG_OUT"
mkdir -p "$DMG_STAGING"
cp -R "$APP_PATH" "$DMG_STAGING/"
ln -s /Applications "$DMG_STAGING/Applications"
hdiutil create -volname "PXL Print & Cut" -srcfolder "$DMG_STAGING" -ov -format UDZO "$DMG_OUT"

echo "Built app: $APP_PATH"
echo "Built dmg: $DMG_OUT"
