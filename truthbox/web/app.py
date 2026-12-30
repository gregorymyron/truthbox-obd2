"""Lightweight offline Flask web UI tailored for Samsung Galaxy Note II (720x1280) in Termux."""

from __future__ import annotations

import glob
import json
import re
import threading
from pathlib import Path
from typing import Any

from flask import Flask, Response, abort, jsonify, render_template, request

from truthbox import __version__
from truthbox.analyzer import ScanReport, run_truthbox_scan
from truthbox.config import AppConfig, TransportConfig
from truthbox.reporting import list_saved_reports, save_report_bundle
from truthbox.transport import ELM327Error, MOCK_PROFILES

_SAFE_STEM_RE = re.compile(r"^[A-Za-z0-9_-]{3,80}$")


def detect_serial_ports() -> list[str]:
    """Discover likely USB OTG / Bluetooth RFCOMM serial ports on Android/Linux."""
    ports: list[str] = []
    for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/rfcomm*"):
        ports.extend(sorted(glob.glob(pattern)))
    return ports


class _ScanState:
    """Thread-safe holder for active scan progress and most recent ScanReport."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.status: str = "idle"  # idle | running | done | error
        self.progress: int = 0
        self.message: str = "Ready — plug into OBD-II port and tap RUN SCAN."
        self.error: str | None = None
        self.last_report: dict[str, Any] | None = None

    def try_start(self, target: str) -> bool:
        with self._lock:
            if self.status == "running":
                return False
            self.status = "running"
            self.progress = 2
            self.message = f"Starting Truth Box scan ({target})..."
            self.error = None
            return True

    def update_progress(self, pct: int, msg: str) -> None:
        with self._lock:
            self.progress = max(0, min(100, int(pct)))
            self.message = msg

    def finish_ok(self, report: ScanReport) -> None:
        with self._lock:
            self.status = "done"
            self.progress = 100
            self.message = f"Scan complete — {report.verdict}"
            self.error = None
            self.last_report = report.to_dict()

    def finish_error(self, err_msg: str) -> None:
        with self._lock:
            self.status = "error"
            self.progress = 0
            self.message = "Scan failed"
            self.error = err_msg

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self.status,
                "progress": self.progress,
                "message": self.message,
                "error": self.error,
                "last_report": self.last_report,
            }


def create_app(app_config: AppConfig | None = None) -> Flask:
    """Flask application factory for the Truth Box local appliance."""
    cfg = app_config or AppConfig()
    report_dir = Path(cfg.report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)

    template_dir = Path(__file__).resolve().parent / "templates"
    app = Flask(__name__, template_folder=str(template_dir))
    app.config["JSON_SORT_KEYS"] = False

    state = _ScanState()

    @app.get("/")
    def index() -> str:
        return render_template(
            "index.html",
            version=__version__,
            default_target=cfg.transport.target,
            default_baudrate=cfg.transport.baudrate or "auto",
            default_protocol=cfg.transport.protocol,
            report_dir=str(report_dir),
            mock_profiles=sorted(MOCK_PROFILES),
        )

    @app.get("/api/ports")
    def api_ports() -> Response:
        return jsonify({"ports": detect_serial_ports()})

    @app.get("/api/status")
    def api_status() -> Response:
        snap = state.snapshot()
        snap["report_dir"] = str(report_dir)
        snap["ports"] = detect_serial_ports()
        return jsonify(snap)

    @app.post("/api/scan")
    def api_scan() -> tuple[Response, int] | Response:
        body = request.get_json(silent=True) or {}
        target = str(body.get("target") or cfg.transport.target).strip()
        protocol = str(body.get("protocol") or cfg.transport.protocol).strip() or "0"
        raw_baud = str(body.get("baudrate", cfg.transport.baudrate or "38400")).strip().lower()
        try:
            baudrate = None if raw_baud == "auto" else int(raw_baud)
        except ValueError:
            return jsonify({"error": f"Invalid baudrate: {raw_baud!r}"}), 400

        if not state.try_start(target):
            return jsonify({"error": "A scan is already running."}), 409

        t_cfg = TransportConfig(
            target=target,
            baudrate=baudrate,
            protocol=protocol,
            connect_timeout=cfg.transport.connect_timeout,
            command_timeout=cfg.transport.command_timeout,
            reset_timeout=cfg.transport.reset_timeout,
            search_timeout=cfg.transport.search_timeout,
            use_headers=cfg.transport.use_headers,
            allow_long_messages=cfg.transport.allow_long_messages,
            elm_timeout_hex=cfg.transport.elm_timeout_hex,
            mock_profile=cfg.transport.mock_profile,
        )

        def _worker() -> None:
            try:
                report = run_truthbox_scan(t_cfg, progress_cb=state.update_progress)
                save_report_bundle(report, report_dir)
                state.finish_ok(report)
            except ELM327Error as exc:
                state.finish_error(str(exc))
            except Exception as exc:  # pragma: no cover - defensive catch for background thread
                state.finish_error(f"Unexpected scanner error: {exc}")

        thread = threading.Thread(target=_worker, name="truthbox-scan", daemon=True)
        thread.start()
        return jsonify({"started": True, "target": target}), 202

    @app.get("/api/reports")
    def api_reports() -> Response:
        return jsonify(
            {
                "report_dir": str(report_dir),
                "reports": list_saved_reports(report_dir),
            }
        )

    @app.get("/api/reports/<stem>.<ext>")
    def api_report_file(stem: str, ext: str) -> Response:
        if not _SAFE_STEM_RE.match(stem) or ext not in ("json", "md", "html"):
            abort(404)
        target_path = (report_dir / f"{stem}.{ext}").resolve()
        if target_path.parent != report_dir.resolve() or not target_path.exists():
            abort(404)

        text = target_path.read_text(encoding="utf-8")
        if ext == "json":
            return Response(text, mimetype="application/json")
        if ext == "md":
            return Response(text, mimetype="text/markdown; charset=utf-8")
        return Response(text, mimetype="text/html; charset=utf-8")

    return app
