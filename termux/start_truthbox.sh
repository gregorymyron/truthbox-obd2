#!/data/data/com.termux/files/usr/bin/bash
# Termux launcher for Truth Box on Samsung Galaxy Note II (n7100).
#
# Usage:
#   ./termux/start_truthbox.sh                         # Start Web UI on 127.0.0.1:8080 + open browser
#   ./termux/start_truthbox.sh serve --mock            # Start Web UI in mock simulator mode
#   ./termux/start_truthbox.sh scan --target /dev/ttyUSB0
#   ./termux/start_truthbox.sh scan --mock --mock-profile suspect
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VENV_PY="${HOME}/.truthbox-venv/bin/python"

if [ -x "${VENV_PY}" ]; then
    PYTHON_BIN="${VENV_PY}"
else
    PYTHON_BIN="python3"
fi

# Prefer external MicroSD storage exposed by `termux-setup-storage` if present.
if [ -z "${TRUTHBOX_REPORT_DIR:-}" ]; then
    TRUTHBOX_REPORT_DIR="${PROJECT_DIR}/reports"
    for cand in "${HOME}/storage/external-1/TruthBox" "${HOME}/storage/shared/TruthBox"; do
        if [ -d "$(dirname "$cand")" ] && mkdir -p "$cand" 2>/dev/null; then
            TRUTHBOX_REPORT_DIR="$cand"
            break
        fi
    done
    export TRUTHBOX_REPORT_DIR
fi
mkdir -p "${TRUTHBOX_REPORT_DIR}"

if command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock || true
    trap 'termux-wake-unlock >/dev/null 2>&1 || true' EXIT
fi

cd "${PROJECT_DIR}"

# Default action with no args: start the Note II local Web UI and open browser.
AUTO_OPEN=1
ARGS=()
if [ "$#" -eq 0 ]; then
    ARGS=("serve")
else
    for a in "$@"; do
        if [ "$a" = "--no-open" ]; then
            AUTO_OPEN=0
        else
            ARGS+=("$a")
        fi
    done
    # If user passed flags like `--mock` without a subcommand, default to `serve`.
    case "${ARGS[0]:-}" in
        scan|serve|probe|raw|-h|--help|--version) ;;
        *) ARGS=("serve" "${ARGS[@]}") ;;
    esac
fi

if [ "${ARGS[0]}" = "serve" ] && [ "${AUTO_OPEN}" -eq 1 ]; then
    (
        sleep 1.5
        URL="http://127.0.0.1:8080"
        if command -v termux-open-url >/dev/null 2>&1; then
            termux-open-url "${URL}" >/dev/null 2>&1 || true
        elif command -v am >/dev/null 2>&1; then
            am start -a android.intent.action.VIEW -d "${URL}" >/dev/null 2>&1 || true
        fi
    ) &
fi

export PYTHONSAFEPATH=1
exec "${PYTHON_BIN}" -m truthbox.cli "${ARGS[@]}"
