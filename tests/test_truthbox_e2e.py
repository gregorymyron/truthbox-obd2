"""End-to-end tests for Truth Box OBD-II parsers, verdict analyzer, reporters, CLI, and Flask UI."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from truthbox.analyzer import VERDICT_FAIL, VERDICT_PASS, VERDICT_SUSPECT, run_truthbox_scan
from truthbox.cli import main as cli_main
from truthbox.config import AppConfig, TransportConfig
from truthbox.obd import decode_dtc_pair, parse_dtcs
from truthbox.reporting import list_saved_reports, save_report_bundle
from truthbox.transport.base import ECUMessage, ELMResponse
from truthbox.web import create_app


def test_decode_dtc_pair_all_systems() -> None:
    assert decode_dtc_pair(0x00, 0x00) is None
    assert decode_dtc_pair(0x03, 0x02) == "P0302"
    assert decode_dtc_pair(0x04, 0x20) == "P0420"
    assert decode_dtc_pair(0x41, 0x23) == "C0123"
    assert decode_dtc_pair(0x82, 0x10) == "B0210"
    assert decode_dtc_pair(0xC1, 0x00) == "U0100"


def test_parse_dtcs_legacy_unprefixed() -> None:
    resp = ELMResponse(
        command="03",
        raw_text="43 03 02 04 20 00 00",
        messages=[ECUMessage(ecu_id="486B10", payload=bytes.fromhex("43 03 02 04 20 00 00"))],
    )
    dtcs = parse_dtcs(resp, 0x43, "active")
    assert [d.code for d in dtcs] == ["P0302", "P0420"]


def test_scan_clean_profile_passes(tmp_path: Path) -> None:
    report = run_truthbox_scan(TransportConfig(target="mock://clean"))
    assert report.verdict == VERDICT_PASS
    assert report.wiped_cel_suspected is False
    assert report.mode01.readiness is not None
    assert report.mode01.readiness.mil_on is False
    assert report.mode01.readiness.incomplete_count == 0
    assert report.mode01.distance_since_clear_km == 14200
    assert report.mode01.warmups_since_clear == 255
    assert report.mode01.time_since_clear_min == 65535
    assert report.mode01.effective_voltage == pytest.approx(14.12, abs=0.05)
    assert report.dtcs_active == []
    assert report.dtcs_pending == []
    assert report.dtcs_permanent == []
    assert report.mode09.vin == "1HGCM82633A004352"
    assert report.mode09.vin_valid is True
    assert report.mode09.calibration_ids[0]["calid"] == "37805-RAA-A560"
    assert report.mode09.cvns[0]["cvn"] == "A47C219B"
    assert len(report.mode06.tests) >= 5
    assert report.mode06.failed_tests == []

    saved = save_report_bundle(report, tmp_path)
    assert Path(saved["json"]).exists()
    assert Path(saved["markdown"]).exists()
    assert Path(saved["html"]).exists()
    assert "PASS" in Path(saved["markdown"]).read_text(encoding="utf-8")
    assert "1HGCM82633A004352" in Path(saved["html"]).read_text(encoding="utf-8")


def test_scan_suspect_profile_catches_wiped_cel() -> None:
    report = run_truthbox_scan(TransportConfig(target="mock://suspect"))
    assert report.verdict == VERDICT_SUSPECT
    assert report.wiped_cel_suspected is True
    assert report.mode01.readiness is not None
    assert report.mode01.readiness.incomplete_count == 5
    assert report.mode01.distance_since_clear_km == 18
    assert report.mode01.warmups_since_clear == 2
    assert report.mode01.time_since_clear_min == 35
    assert report.dtcs_active == []
    assert [d.code for d in report.dtcs_permanent] == ["P0420"]
    assert any(f.category == "wiped_cel" for f in report.findings)


def test_scan_fail_profile_catches_active_dtcs_misfire_cat_and_voltage() -> None:
    report = run_truthbox_scan(TransportConfig(target="mock://fail"))
    assert report.verdict == VERDICT_FAIL
    assert report.mode01.readiness is not None
    assert report.mode01.readiness.mil_on is True
    assert sorted(d.code for d in report.dtcs_active) == ["P0302", "P0420", "P0700"]
    assert [d.code for d in report.dtcs_pending] == ["P0171"]
    assert [d.code for d in report.dtcs_permanent] == ["P0302"]
    assert len(report.mode06.failed_tests) >= 2
    assert report.mode01.effective_voltage == pytest.approx(11.72, abs=0.05)


def test_scan_flaky_clone_recovers_vin_and_logs_mode06_raw_fallback() -> None:
    report = run_truthbox_scan(TransportConfig(target="mock://flaky_clone"))
    assert report.verdict == VERDICT_FAIL
    # VIN 0902 drops frame on ATH1 but recovers via ATH0 fallback!
    assert report.mode09.vin == "1FA6P8CF5H5209876"
    assert report.mode09.vin_valid is True
    # Mode 06A3 drops frame on both ATH1 and ATH0 -> graceful raw hex fallback logged.
    assert any(fb.obdmid_hex == "0xA3" for fb in report.mode06.raw_fallbacks)
    assert all(fb.raw_hex_lines for fb in report.mode06.raw_fallbacks)


def test_cli_scan_outputs_json_and_saves_reports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(
        [
            "scan",
            "--mock",
            "--mock-profile",
            "suspect",
            "--report-dir",
            str(tmp_path),
            "--json",
        ]
    )
    assert rc == 2  # Non-PASS returns exit code 2
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["verdict"] == "SUSPECT"
    assert data["wiped_cel_suspected"] is True
    saved_list = list_saved_reports(tmp_path)
    assert len(saved_list) == 1
    assert saved_list[0]["verdict"] == "SUSPECT"


def test_flask_web_ui_scan_and_reports(tmp_path: Path) -> None:
    app = create_app(
        AppConfig(
            transport=TransportConfig(target="mock://suspect"),
            report_dir=tmp_path,
        )
    )
    client = app.test_client()

    # Home page renders offline HTML
    home = client.get("/")
    assert home.status_code == 200
    assert b"TRUTH BOX" in home.data

    # Kick off scan via POST /api/scan
    resp = client.post("/api/scan", json={"target": "mock://suspect", "baudrate": "38400"})
    assert resp.status_code == 202

    # Wait briefly for background mock scan thread to finish
    deadline = time.monotonic() + 5.0
    st = {}
    while time.monotonic() < deadline:
        st = client.get("/api/status").get_json()
        if st["status"] in ("done", "error"):
            break
        time.sleep(0.05)

    assert st["status"] == "done"
    assert st["last_report"]["verdict"] == "SUSPECT"

    # Reports endpoint lists and serves JSON, MD, HTML
    reps = client.get("/api/reports").get_json()["reports"]
    assert len(reps) == 1
    stem = reps[0]["stem"]
    assert client.get(f"/api/reports/{stem}.json").status_code == 200
    assert client.get(f"/api/reports/{stem}.md").status_code == 200
    assert client.get(f"/api/reports/{stem}.html").status_code == 200

    # Path traversal blocked
    assert client.get("/api/reports/../../etc/passwd.json").status_code == 404
