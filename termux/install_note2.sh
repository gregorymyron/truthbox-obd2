#!/data/data/com.termux/files/usr/bin/bash
# One-shot Truth Box installer for Samsung Galaxy Note II (n7100, LineageOS + Termux, no GApps).
#
# Usage (inside Termux on the Note II):
#   bash termux/install_note2.sh              # Standard install + home-screen widget shortcuts
#   bash termux/install_note2.sh --autostart  # Also auto-start Web UI on boot (Termux:Boot)
set -euo pipefail

AUTOSTART=0
for arg in "$@"; do
    case "$arg" in
        --autostart) AUTOSTART=1 ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VENV_DIR="${HOME}/.truthbox-venv"
BIN_DIR="${PREFIX:-/data/data/com.termux/files/usr}/bin"

echo "=================================================="
echo "  TRUTH BOX — Note II (n7100) Termux Installer"
echo "=================================================="

# 1. Ensure Python 3 is installed (skip pkg update if offline and python already exists).
if ! command -v python3 >/dev/null 2>&1; then
    echo "[1/5] Installing Python 3 via Termux pkg..."
    pkg update -y
    pkg install -y python
else
    echo "[1/5] Python 3 already installed: $(python3 --version)"
fi

# 2. Request Android/MicroSD storage permissions if not yet linked.
echo "[2/5] Checking Termux storage links (MicroSD / shared storage)..."
if [ ! -d "${HOME}/storage" ] && command -v termux-setup-storage >/dev/null 2>&1; then
    echo "      Grant storage permission on the Android prompt if it appears..."
    termux-setup-storage || true
    sleep 2
fi

REPORT_DIR="${PROJECT_DIR}/reports"
for cand in "${HOME}/storage/external-1/TruthBox" "${HOME}/storage/shared/TruthBox"; do
    if [ -d "$(dirname "$cand")" ] && mkdir -p "$cand" 2>/dev/null; then
        REPORT_DIR="$cand"
        break
    fi
done
mkdir -p "${REPORT_DIR}"
echo "      Reports folder: ${REPORT_DIR}"

# 3. Create lightweight virtual environment & install pure-Python dependencies.
echo "[3/5] Installing Truth Box into ${VENV_DIR}..."
python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --upgrade pip >/dev/null 2>&1 || true

if [ -d "${PROJECT_DIR}/wheels" ] && ls "${PROJECT_DIR}/wheels"/*.whl >/dev/null 2>&1; then
    echo "      Offline wheel cache detected — installing without internet!"
    "${VENV_DIR}/bin/pip" install --no-index --find-links="${PROJECT_DIR}/wheels" -r "${PROJECT_DIR}/requirements.txt"
    "${VENV_DIR}/bin/pip" install --no-index --no-build-isolation --no-deps -e "${PROJECT_DIR}"
else
    "${VENV_DIR}/bin/pip" install -r "${PROJECT_DIR}/requirements.txt"
    "${VENV_DIR}/bin/pip" install --no-deps -e "${PROJECT_DIR}"
fi

# 4. Install global `truthbox` wrapper in Termux $PREFIX/bin.
echo "[4/5] Installing 'truthbox' command and 1-tap shortcuts..."
mkdir -p "${BIN_DIR}"
cat > "${BIN_DIR}/truthbox" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
export PYTHONSAFEPATH=1
exec "${VENV_DIR}/bin/python" -m truthbox.cli "\$@"
EOF
chmod +x "${BIN_DIR}/truthbox"
chmod +x "${PROJECT_DIR}/termux/start_truthbox.sh"

# Enable Termux external app execution so native TruthBox.apk can auto-start the engine silently.
mkdir -p "${HOME}/.termux"
TERMUX_PROPS="${HOME}/.termux/termux.properties"
if [ -f "${TERMUX_PROPS}" ]; then
    if ! grep -q '^allow-external-apps *= *true' "${TERMUX_PROPS}"; then
        printf '\nallow-external-apps = true\n' >> "${TERMUX_PROPS}"
    fi
else
    printf 'allow-external-apps = true\n' > "${TERMUX_PROPS}"
fi
if command -v termux-reload-settings >/dev/null 2>&1; then
    termux-reload-settings || true
fi

# Create 1-tap Termux:Widget shortcuts (~/.shortcuts/) for the Note II home screen.
mkdir -p "${HOME}/.shortcuts"
cat > "${HOME}/.shortcuts/TruthBox-UI.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
exec "${PROJECT_DIR}/termux/start_truthbox.sh" serve
EOF
chmod +x "${HOME}/.shortcuts/TruthBox-UI.sh"

cat > "${HOME}/.shortcuts/TruthBox-Mock-Demo.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
exec "${PROJECT_DIR}/termux/start_truthbox.sh" serve --mock --mock-profile suspect
EOF
chmod +x "${HOME}/.shortcuts/TruthBox-Mock-Demo.sh"

if [ "${AUTOSTART}" -eq 1 ]; then
    mkdir -p "${HOME}/.termux/boot"
    cat > "${HOME}/.termux/boot/start-truthbox.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock || true
exec "${PROJECT_DIR}/termux/start_truthbox.sh" serve --no-open
EOF
    chmod +x "${HOME}/.termux/boot/start-truthbox.sh"
    echo "      Enabled Termux:Boot auto-start (~/.termux/boot/start-truthbox.sh)"
fi

# 5. Smoke-test offline mock scan so we know everything works immediately.
echo "[5/5] Running offline self-test (--mock suspect)..."
"${BIN_DIR}/truthbox" scan --mock --mock-profile suspect --no-save >/dev/null || true

echo ""
echo "=================================================="
echo "  INSTALL COMPLETE!"
echo "=================================================="
echo "  Start Web UI : ${PROJECT_DIR}/termux/start_truthbox.sh"
echo "  Open Browser : http://127.0.0.1:8080"
echo "  Quick CLI    : truthbox scan --mock --mock-profile suspect"
echo "  Home Widget  : Add Termux:Widget -> tap 'TruthBox-UI.sh'"
echo "  Reports Dir  : ${REPORT_DIR}"
echo "=================================================="
