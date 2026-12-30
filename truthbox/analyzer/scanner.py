"""Automated Truth Box pre-purchase OBD-II scanner orchestrator."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

from truthbox.analyzer.verdict import ScanReport, evaluate_verdict
from truthbox.config import TransportConfig
from truthbox.obd import (
    TARGET_MODE06_MIDS,
    Mode01Snapshot,
    Mode06Report,
    Mode09Info,
    parse_calids,
    parse_control_module_voltage,
    parse_coolant_temp_c,
    parse_cvns,
    parse_dtcs,
    parse_fuel_trim_pct,
    parse_mode06_response,
    parse_readiness,
    parse_rpm,
    parse_supported_mode06_mids,
    parse_supported_pids,
    parse_uint8_pid,
    parse_uint16_pid,
    parse_vin,
)
from truthbox.transport import ELM327Session, ELMResponse

ProgressCallback = Callable[[int, str], None]


def _emit(cb: ProgressCallback | None, pct: int, message: str) -> None:
    if cb is not None:
        try:
            cb(pct, message)
        except Exception:
            pass


def run_truthbox_scan(
    config: TransportConfig,
    progress_cb: ProgressCallback | None = None,
) -> ScanReport:
    """Execute the full automated Truth Box pre-purchase scan across Modes $01/$03/$07/$0A/$06/$09."""
    t_start = time.monotonic()
    now_local = datetime.now().astimezone()
    now_utc = now_local.astimezone(timezone.utc)
    scan_id = now_local.strftime("%Y%m%d_%H%M%S")

    raw_log: list[dict[str, Any]] = []

    def query(session: ELM327Session, cmd: str) -> ELMResponse:
        resp = session.send_obd(cmd)
        raw_log.append(
            {
                "cmd": resp.command,
                "error": resp.error,
                "fallback_used": resp.fallback_used,
                "elapsed_ms": round(resp.elapsed_ms, 1),
                "raw_hex_lines": list(resp.raw_hex_lines),
                "messages": [
                    {"ecu_id": m.ecu_id, "payload_hex": m.payload_hex}
                    for m in resp.messages
                ],
                "warnings": list(resp.warnings),
            }
        )
        return resp

    _emit(progress_cb, 5, f"Connecting to {config.target}...")

    with ELM327Session.from_config(config) as session:
        adapter_info = session.info
        mode01 = Mode01Snapshot(adapter_voltage=adapter_info.voltage)
        dtcs_active = []
        dtcs_pending = []
        dtcs_permanent = []
        mode06 = Mode06Report()
        mode09 = Mode09Info()

        if adapter_info.ecu_connected:
            # --- 1. Mode $01 PID Discovery + Readiness & Cleared-DTC Forensics ---
            _emit(progress_cb, 15, "Mode $01: Checking supported PIDs & readiness monitors...")
            supported_m01: set[int] = set()
            for base_pid in (0x00, 0x20, 0x40):
                r_sup = query(session, f"01{base_pid:02X}")
                pids = parse_supported_pids(r_sup, base_pid)
                supported_m01.update(pids)
                if (base_pid + 0x20) not in pids:
                    break
            mode01.supported_pids = [f"0x{p:02X}" for p in sorted(supported_m01)]

            r_0101 = query(session, "0101")
            mode01.raw_responses["0101"] = r_0101.to_dict()
            mode01.readiness = parse_readiness(r_0101)

            def should_query_m01(pid: int, always: bool = False) -> bool:
                return always or not supported_m01 or pid in supported_m01

            _emit(progress_cb, 28, "Mode $01: Reading wiped-CEL counters, voltage & fuel trims...")
            if should_query_m01(0x30, always=True):
                r = query(session, "0130")
                mode01.warmups_since_clear = parse_uint8_pid(r, 0x30)
            if should_query_m01(0x31, always=True):
                r = query(session, "0131")
                mode01.distance_since_clear_km = parse_uint16_pid(r, 0x31)
            if should_query_m01(0x4E, always=True):
                r = query(session, "014E")
                mode01.time_since_clear_min = parse_uint16_pid(r, 0x4E)
            if should_query_m01(0x42, always=True):
                r = query(session, "0142")
                mode01.control_module_voltage = parse_control_module_voltage(r)
            if should_query_m01(0x0C):
                mode01.rpm = parse_rpm(query(session, "010C"))
            if should_query_m01(0x05):
                mode01.coolant_temp_c = parse_coolant_temp_c(query(session, "0105"))
            if should_query_m01(0x06):
                mode01.stft_b1_pct = parse_fuel_trim_pct(query(session, "0106"), 0x06)
            if should_query_m01(0x07):
                mode01.ltft_b1_pct = parse_fuel_trim_pct(query(session, "0107"), 0x07)
            if should_query_m01(0x08):
                mode01.stft_b2_pct = parse_fuel_trim_pct(query(session, "0108"), 0x08)
            if should_query_m01(0x09):
                mode01.ltft_b2_pct = parse_fuel_trim_pct(query(session, "0109"), 0x09)

            # --- 2. Modes $03 / $07 / $0A DTCs ---
            _emit(progress_cb, 45, "Modes $03/$07/$0A: Scanning active, pending & permanent DTCs...")
            dtcs_active = parse_dtcs(query(session, "03"), 0x43, "active")
            dtcs_pending = parse_dtcs(query(session, "07"), 0x47, "pending")
            dtcs_permanent = parse_dtcs(query(session, "0A"), 0x4A, "permanent")

            # --- 3. Mode $06 CAN Misfire / O2 / Catalyst Monitors ---
            _emit(progress_cb, 60, "Mode $06: Discovering onboard misfire, O2 & catalyst monitors...")
            supported_m06: set[int] = set()
            for base_mid in (0x00, 0x20, 0xA0):
                r_m06_sup = query(session, f"06{base_mid:02X}")
                supported_m06.update(parse_supported_mode06_mids(r_m06_sup, base_mid))
            mode06.supported_mids = [f"0x{m:02X}" for m in sorted(supported_m06)]

            if supported_m06:
                mids_to_query = [m for m in TARGET_MODE06_MIDS if m in supported_m06]
            else:
                # Fallback when vehicle omits availability bitmaps: probe high-value O2/Cat/Misfire MIDs.
                mids_to_query = [0x01, 0x21, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5]

            total_mids = max(1, len(mids_to_query))
            for idx, mid in enumerate(mids_to_query, start=1):
                pct = 62 + int((idx / total_mids) * 20)
                _emit(progress_cb, pct, f"Mode $06: Querying monitor 0x{mid:02X}...")
                r_mid = query(session, f"06{mid:02X}")
                tests, fallbacks = parse_mode06_response(r_mid, mid)
                mode06.tests.extend(tests)
                mode06.raw_fallbacks.extend(fallbacks)
                mode06.warnings.extend(r_mid.warnings)

            # --- 4. Mode $09 VIN / Calibration IDs / CVNs ---
            _emit(progress_cb, 86, "Mode $09: Reading VIN, Calibration IDs & CVNs...")
            r_vin = query(session, "0902")
            mode09.raw_responses["0902"] = r_vin.to_dict()
            vin, vin_valid, vin_ecu, vin_warn = parse_vin(r_vin)
            mode09.vin = vin
            mode09.vin_valid = vin_valid
            mode09.vin_ecu = vin_ecu
            mode09.warnings.extend(vin_warn)

            r_cal = query(session, "0904")
            mode09.raw_responses["0904"] = r_cal.to_dict()
            cals, cal_warn = parse_calids(r_cal)
            mode09.calibration_ids = cals
            mode09.warnings.extend(cal_warn)

            r_cvn = query(session, "0906")
            mode09.raw_responses["0906"] = r_cvn.to_dict()
            cvns, cvn_warn = parse_cvns(r_cvn)
            mode09.cvns = cvns
            mode09.warnings.extend(cvn_warn)

    _emit(progress_cb, 95, "Evaluating Truth Box pre-purchase verdict...")
    verdict, headline, wiped_cel, findings = evaluate_verdict(
        adapter=adapter_info,
        mode01=mode01,
        dtcs_active=dtcs_active,
        dtcs_pending=dtcs_pending,
        dtcs_permanent=dtcs_permanent,
        mode06=mode06,
        mode09=mode09,
    )

    duration_ms = (time.monotonic() - t_start) * 1000.0
    _emit(progress_cb, 100, f"Scan complete: {verdict}")

    return ScanReport(
        scan_id=scan_id,
        timestamp_utc=now_utc.isoformat(timespec="seconds"),
        timestamp_local=now_local.isoformat(timespec="seconds"),
        verdict=verdict,
        headline=headline,
        wiped_cel_suspected=wiped_cel,
        duration_ms=duration_ms,
        adapter=adapter_info,
        mode01=mode01,
        dtcs_active=dtcs_active,
        dtcs_pending=dtcs_pending,
        dtcs_permanent=dtcs_permanent,
        mode06=mode06,
        mode09=mode09,
        findings=findings,
        raw_log=raw_log,
    )
