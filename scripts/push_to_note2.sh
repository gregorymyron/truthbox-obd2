#!/usr/bin/env bash
# Package Truth Box (source + pure-Python wheels) for 100% offline USB-ADB deployment
# onto a stripped LineageOS Samsung Galaxy Note II (n7100, no GApps).
#
# Usage (from PC):
#   ./scripts/push_to_note2.sh              # Build offline bundle + push via ADB if connected
#   ./scripts/push_to_note2.sh --no-wheels  # Source-only bundle (Note II has Wi-Fi for pip)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
OUT_DIR="${PROJECT_DIR}/dist"
BUNDLE="${OUT_DIR}/truthbox-note2-bundle.tar.gz"
INCLUDE_WHEELS=1

for arg in "$@"; do
    case "$arg" in
        --no-wheels) INCLUDE_WHEELS=0 ;;
    esac
done

mkdir -p "${OUT_DIR}"
STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT

mkdir -p "${STAGE}/truthbox"
cp -R "${PROJECT_DIR}/truthbox" \
      "${PROJECT_DIR}/termux" \
      "${PROJECT_DIR}/requirements.txt" \
      "${PROJECT_DIR}/pyproject.toml" \
      "${PROJECT_DIR}/README.md" \
      "${STAGE}/truthbox/"

# Clean any __pycache__ from staged copy.
find "${STAGE}/truthbox" -type d -name "__pycache__" -exec rm -rf {} +

if [ "${INCLUDE_WHEELS}" -eq 1 ]; then
    echo "[1/3] Downloading pure-Python wheels (ARMv7/any compatible, zero C/Rust builds)..."
    mkdir -p "${STAGE}/truthbox/wheels"
    python3 -m pip download \
        --only-binary=:all: \
        --platform any \
        --python-version 3.11 \
        --dest "${STAGE}/truthbox/wheels" \
        -r "${PROJECT_DIR}/requirements.txt" 2>/dev/null || \
    python3 -m pip download \
        --dest "${STAGE}/truthbox/wheels" \
        -r "${PROJECT_DIR}/requirements.txt"
else
    echo "[1/3] Skipping wheel bundle (--no-wheels)."
fi

echo "[2/3] Creating bundle: ${BUNDLE}"
tar -czf "${BUNDLE}" -C "${STAGE}" truthbox
ls -lh "${BUNDLE}"

echo "[3/3] Checking for Note II over ADB..."
if command -v adb >/dev/null 2>&1 && adb get-state >/dev/null 2>&1; then
    adb push "${BUNDLE}" /sdcard/Download/truthbox-note2-bundle.tar.gz
    echo ""
    echo "Pushed to /sdcard/Download/truthbox-note2-bundle.tar.gz on your Note II!"
else
    echo "No ADB device connected right now. Copy ${BUNDLE} onto the Note II (USB / MicroSD)."
fi

cat <<'EOF'

Next — open Termux on the Note II and run this ONE line:
  termux-setup-storage && tar -xzf ~/storage/downloads/truthbox-note2-bundle.tar.gz -C ~ && bash ~/truthbox/termux/install_note2.sh

Then launch the 720x1280 Truth Box Web UI anytime:
  ~/truthbox/termux/start_truthbox.sh
EOF
