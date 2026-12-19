#!/usr/bin/env bash
# Build "AniSub Studio.app" with PyInstaller and wrap it into a drag-to-install DMG.
#
#   ./scripts/build_mac.sh                      -> dist/AniSub-Studio-macOS.dmg
#   DMG_NAME=AniSub-Studio-macOS-Intel.dmg ./scripts/build_mac.sh
#
# Requirements: Python 3.11+ with `pip install -r requirements-dev.txt`.
# Optional:     `brew install create-dmg` for the styled DMG window (falls back to hdiutil).
set -euo pipefail

cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-python3}"
APP_NAME="AniSub Studio"
DMG_NAME="${DMG_NAME:-AniSub-Studio-macOS.dmg}"
APP="dist/${APP_NAME}.app"
DMG="dist/${DMG_NAME}"

echo "==> Building ${APP_NAME}.app ($(uname -m))"
rm -rf build "dist/${APP_NAME}" "${APP}" "${DMG}"
"${PYTHON}" -m PyInstaller --noconfirm --clean anisub.spec

# Ad-hoc signature: required for the app to launch at all on Apple Silicon. It is not a
# Developer ID signature, so Gatekeeper still shows the first-launch prompt (see README).
echo "==> Ad-hoc signing"
codesign --force --deep --sign - "${APP}"

echo "==> Creating ${DMG_NAME}"
STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT
cp -R "${APP}" "${STAGE}/"

if command -v create-dmg >/dev/null 2>&1; then
  # create-dmg can return non-zero on headless CI when Finder styling fails even though the
  # image was written, so judge success by the file.
  create-dmg \
    --volname "${APP_NAME}" \
    --volicon "assets/icon.icns" \
    --window-pos 200 120 --window-size 560 360 \
    --icon-size 110 \
    --icon "${APP_NAME}.app" 150 175 \
    --app-drop-link 410 175 \
    --hide-extension "${APP_NAME}.app" \
    --no-internet-enable \
    "${DMG}" "${STAGE}" || true
fi

if [ ! -f "${DMG}" ]; then
  echo "==> create-dmg unavailable or failed; using hdiutil"
  ln -s /Applications "${STAGE}/Applications"
  hdiutil create -volname "${APP_NAME}" -srcfolder "${STAGE}" -ov -format UDZO "${DMG}"
fi

echo "==> Done: ${DMG} ($(du -h "${DMG}" | cut -f1))"
