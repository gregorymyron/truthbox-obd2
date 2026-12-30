#!/data/data/com.termux/files/usr/bin/bash
# One-line Termux bootstrap installer for Truth Box on Samsung Galaxy Note II (n7100).
# Usage inside Termux:
#   curl -fsSL https://raw.githubusercontent.com/gregorymyron/truthbox-obd2/main/install.sh | bash
set -euo pipefail

REPO_URL="${TRUTHBOX_REPO_URL:-https://github.com/gregorymyron/truthbox-obd2.git}"
INSTALL_DIR="${HOME}/truthbox"

echo "=================================================="
echo "  TRUTH BOX — 1-Line Note II Termux Bootstrap"
echo "=================================================="

if ! command -v git >/dev/null 2>&1 || ! command -v python3 >/dev/null 2>&1; then
    echo "Installing python & git via Termux pkg..."
    DEBIAN_FRONTEND=noninteractive pkg update -y -o Dpkg::Options::="--force-confold"
    DEBIAN_FRONTEND=noninteractive pkg install -y -o Dpkg::Options::="--force-confold" python git
fi

if [ -d "${INSTALL_DIR}/.git" ]; then
    echo "Updating existing checkout in ${INSTALL_DIR}..."
    git -C "${INSTALL_DIR}" pull --ff-only
else
    echo "Cloning ${REPO_URL} into ${INSTALL_DIR}..."
    git clone --depth=1 "${REPO_URL}" "${INSTALL_DIR}"
fi

exec bash "${INSTALL_DIR}/termux/install_note2.sh" "$@"
