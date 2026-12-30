"""Pre-purchase Truth Box verdict engine (PASS / SUSPECT / FAIL) and ScanReport schema."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from truthbox.obd.dtc import DTCRecord
from truthbox.obd.mode01 import Mode01Snapshot
from truthbox.obd.mode06 import Mode06Report
from truthbox.obd.mode09 import Mode09Info
from truthbox.transport.base import AdapterInfo

VERDICT_PASS = "PASS"
VERDICT_SUSPECT = "SUSPECT"
VERDICT_FAIL = "FAIL"


@dataclass(slots=True)
class Finding:
    """Actionable diagnostic finding contributing to PASS / SUSPECT / FAIL."""

    severity: str  # "fail", "suspect", or "info"
    category: str  # "mil", "dtc", "wiped_cel", "readiness", "mode06", "fuel_trim", "voltage", "vin", "transport"
    title: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ScanReport:
    """Complete pre-purchase Truth Box scan artifact."""

    scan_id: str
    timestamp_utc: str
    timestamp_local: str
    verdict: str  # PASS | SUSPECT | FAIL
    headline: str
    wiped_cel_suspected: bool
    duration_ms: float
    adapter: AdapterInfo
    mode01: Mode01Snapshot
    dtcs_active: list[DTCRecord] = field(default_factory=list)
    dtcs_pending: list[DTCRecord] = field(default_factory=list)
    dtcs_permanent: list[DTCRecord] = field(default_factory=list)
    mode06: Mode06Report = field(default_factory=Mode06Report)
    mode09: Mode09Info = field(default_factory=Mode09Info)
    findings: list[Finding] = field(default_factory=list)
    raw_log: list[dict[str, Any]] = field(default_factory=list)
    saved_files: dict[str, str] = field(default_factory=dict)

    @property
    def fail_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "fail"]

    @property
    def suspect_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "suspect"]

    @property
    def info_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "info"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "scan_id": self.scan_id,
            "timestamp_utc": self.timestamp_utc,
            "timestamp_local": self.timestamp_local,
            "verdict": self.verdict,
            "headline": self.headline,
            "wiped_cel_suspected": self.wiped_cel_suspected,
            "duration_ms": round(self.duration_ms, 1),
            "adapter": self.adapter.to_dict(),
            "findings": [f.to_dict() for f in self.findings],
            "mode01": self.mode01.to_dict(),
            "dtcs": {
                "active": [d.to_dict() for d in self.dtcs_active],
                "pending": [d.to_dict() for d in self.dtcs_pending],
                "permanent": [d.to_dict() for d in self.dtcs_permanent],
            },
            "mode06": self.mode06.to_dict(),
            "mode09": self.mode09.to_dict(),
            "raw_log": self.raw_log,
            "saved_files": dict(self.saved_files),
        }


def evaluate_verdict(
    adapter: AdapterInfo,
    mode01: Mode01Snapshot,
    dtcs_active: list[DTCRecord],
    dtcs_pending: list[DTCRecord],
    dtcs_permanent: list[DTCRecord],
    mode06: Mode06Report,
    mode09: Mode09Info,
) -> tuple[str, str, bool, list[Finding]]:
    """Apply pre-purchase inspection heuristics and return (verdict, headline, wiped_cel, findings)."""
    findings: list[Finding] = []
    wiped_signals = 0

    if not adapter.ecu_connected:
        findings.append(
            Finding(
                severity="fail",
                category="transport",
                title="No ECU Communication",
                detail="Adapter could not lock onto the vehicle ECU (Mode $01 PID 00 failed). Check ignition KOEO/KOER and OBD-II fuse.",
            )
        )

    # 1. Mode $01 Readiness & MIL
    readiness = mode01.readiness
    if readiness is None:
        findings.append(
            Finding(
                severity="suspect",
                category="readiness",
                title="Readiness Monitors Unavailable",
                detail="ECU did not return Mode $01 PID 01 readiness status.",
            )
        )
    else:
        if readiness.mil_on:
            findings.append(
                Finding(
                    severity="fail",
                    category="mil",
                    title="Check Engine Light (MIL) Is ON",
                    detail=f"ECU commands MIL illuminated with {readiness.dtc_count} confirmed emission DTC(s).",
                )
            )
        if readiness.incomplete_count > 0:
            names = ", ".join(readiness.incomplete_names)
            if readiness.incomplete_count >= 2:
                wiped_signals += 1
                findings.append(
                    Finding(
                        severity="suspect",
                        category="readiness",
                        title=f"{readiness.incomplete_count} Readiness Monitors Incomplete",
                        detail=f"Not ready: {names}. Multiple incomplete monitors strongly indicate a recent battery disconnect or code clear.",
                    )
                )
            else:
                findings.append(
                    Finding(
                        severity="suspect",
                        category="readiness",
                        title="1 Readiness Monitor Incomplete",
                        detail=f"Not ready: {names}. Usually passes emissions in most states, but verify why it has not completed.",
                    )
                )
        else:
            findings.append(
                Finding(
                    severity="info",
                    category="readiness",
                    title=f"All {readiness.supported_count} Readiness Monitors Complete",
                    detail="Every supported continuous and non-continuous emissions monitor has passed since last reset.",
                )
            )

    # 2. Wiped-CEL Forensics (PID 31 distance, PID 30 warm-ups, PID 4E time)
    dist_km = mode01.distance_since_clear_km
    warmups = mode01.warmups_since_clear
    mins = mode01.time_since_clear_min

    if dist_km is not None and dist_km < 150:
        wiped_signals += 1
        findings.append(
            Finding(
                severity="suspect",
                category="wiped_cel",
                title=f"Codes Cleared Recently ({dist_km} km / {mode01.distance_since_clear_mi} mi ago)",
                detail="Distance since DTCs cleared (PID 31) is under 150 km (~93 mi). Drive-cycle faults may not have re-tripped yet.",
            )
        )
    if warmups is not None and warmups < 5:
        wiped_signals += 1
        findings.append(
            Finding(
                severity="suspect",
                category="wiped_cel",
                title=f"Only {warmups} Warm-Up Cycle(s) Since Reset",
                detail="Warm-ups since DTCs cleared (PID 30) is below 5 — too few trips to trust a clean dash.",
            )
        )
    if mins is not None and mins < 120:
        wiped_signals += 1
        findings.append(
            Finding(
                severity="suspect",
                category="wiped_cel",
                title=f"Only {mins} Min Engine Run Time Since Reset",
                detail="Time since DTCs cleared (PID 4E) is under 2 hours.",
            )
        )

    # 3. DTCs: Active ($03), Pending ($07), Permanent ($0A)
    if dtcs_active:
        codes = ", ".join(d.code for d in dtcs_active)
        findings.append(
            Finding(
                severity="fail",
                category="dtc",
                title=f"{len(dtcs_active)} Active Fault Code(s): {codes}",
                detail="; ".join(f"{d.code} ({d.description})" for d in dtcs_active),
            )
        )

    if dtcs_pending:
        codes = ", ".join(d.code for d in dtcs_pending)
        findings.append(
            Finding(
                severity="suspect",
                category="dtc",
                title=f"{len(dtcs_pending)} Pending Fault Code(s): {codes}",
                detail="Pending faults have failed at least one drive cycle and may trigger the CEL soon: "
                + "; ".join(f"{d.code} ({d.description})" for d in dtcs_pending),
            )
        )

    if dtcs_permanent:
        codes = ", ".join(d.code for d in dtcs_permanent)
        if not dtcs_active:
            wiped_signals += 2
            findings.append(
                Finding(
                    severity="suspect",
                    category="wiped_cel",
                    title=f"Permanent DTC(s) Caught After Clear: {codes}",
                    detail="Mode $0A Permanent DTCs CANNOT be erased by a scan tool! Presence with 0 active codes is a classic sign of a wiped Check Engine Light: "
                    + "; ".join(f"{d.code} ({d.description})" for d in dtcs_permanent),
                )
            )
        else:
            findings.append(
                Finding(
                    severity="suspect",
                    category="dtc",
                    title=f"{len(dtcs_permanent)} Permanent DTC(s): {codes}",
                    detail="; ".join(f"{d.code} ({d.description})" for d in dtcs_permanent),
                )
            )

    # 4. Mode $06 Misfire / Catalyst / O2 Tests + Fallback logging
    failed_m06 = mode06.failed_tests
    if failed_m06:
        summary = "; ".join(
            f"{t.obdmid_name} [{t.tid_name}]: {t.value} {t.unit} (limit {t.min_limit}..{t.max_limit})"
            for t in failed_m06[:4]
        )
        findings.append(
            Finding(
                severity="fail",
                category="mode06",
                title=f"{len(failed_m06)} Mode $06 Monitor Test(s) FAILED",
                detail=summary,
            )
        )

    # Passing but non-zero misfire counters
    passing_misfires = [t for t in mode06.nonzero_misfires if t.passed]
    if passing_misfires:
        summary = ", ".join(f"{t.obdmid_name}={int(t.value)}" for t in passing_misfires[:4])
        findings.append(
            Finding(
                severity="suspect",
                category="mode06",
                title="Non-Zero Mode $06 Misfire Counts Detected",
                detail=f"Below MIL threshold but active misfires logged: {summary}. Inspect plugs/coils/compression.",
            )
        )

    # Passing but borderline catalyst / O2 tests (>= 85% of failure limit)
    borderline = [t for t in mode06.tests if t.borderline and (t.is_catalyst or t.is_o2)]
    if borderline:
        summary = "; ".join(
            f"{t.obdmid_name}: {t.value}/{t.max_limit} {t.unit}" for t in borderline[:3]
        )
        findings.append(
            Finding(
                severity="suspect",
                category="mode06",
                title="Borderline Catalyst / O2 Monitor Margin",
                detail=f"Passing for now, but close to failing threshold: {summary}.",
            )
        )

    if mode06.raw_fallbacks:
        mids = ", ".join(sorted({fb.obdmid_hex for fb in mode06.raw_fallbacks}))
        findings.append(
            Finding(
                severity="suspect",
                category="transport",
                title=f"Mode $06 ISO-TP Fallback on {len(mode06.raw_fallbacks)} Query(s)",
                detail=f"Adapter returned incomplete/non-standard frames for {mids}; raw hex preserved in report.",
            )
        )

    # 5. Battery / Charging Voltage
    volts = mode01.effective_voltage
    rpm = mode01.rpm
    if volts is not None:
        if volts < 11.8:
            findings.append(
                Finding(
                    severity="fail",
                    category="voltage",
                    title=f"Critically Low Battery Voltage ({volts:.2f} V)",
                    detail="Voltage below 11.8 V indicates a dying battery, parasitic draw, or failing alternator.",
                )
            )
        elif volts > 15.2:
            findings.append(
                Finding(
                    severity="fail",
                    category="voltage",
                    title=f"Overcharging Voltage ({volts:.2f} V)",
                    detail="Voltage above 15.2 V indicates a failing voltage regulator / alternator.",
                )
            )
        elif rpm is not None and rpm > 400 and volts < 13.2:
            findings.append(
                Finding(
                    severity="suspect",
                    category="voltage",
                    title=f"Weak Alternator Output ({volts:.2f} V at {rpm:.0f} RPM)",
                    detail="Engine is running but system voltage is below 13.2 V.",
                )
            )
        elif volts < 12.2:
            findings.append(
                Finding(
                    severity="suspect",
                    category="voltage",
                    title=f"Low Resting Battery Voltage ({volts:.2f} V)",
                    detail="Battery is partially discharged (< 12.2 V). Load-test before buying.",
                )
            )

    # 6. Fuel Trims (Bank 1 & Bank 2)
    for label, ltft, stft in (
        ("Bank 1", mode01.ltft_b1_pct, mode01.stft_b1_pct),
        ("Bank 2", mode01.ltft_b2_pct, mode01.stft_b2_pct),
    ):
        if ltft is not None and abs(ltft) >= 20.0:
            findings.append(
                Finding(
                    severity="fail",
                    category="fuel_trim",
                    title=f"Severe {label} Long-Term Fuel Trim ({ltft:+.1f}%)",
                    detail="LTFT beyond ±20% signals a major vacuum leak, MAF/fuel-delivery fault, or injector issue.",
                )
            )
        elif ltft is not None and abs(ltft) >= 10.0:
            findings.append(
                Finding(
                    severity="suspect",
                    category="fuel_trim",
                    title=f"Elevated {label} Long-Term Fuel Trim ({ltft:+.1f}%)",
                    detail="LTFT between ±10% and ±20% suggests early vacuum leak, MAF drift, or fuel pressure wear.",
                )
            )
        if ltft is not None and stft is not None and abs(ltft + stft) >= 25.0:
            findings.append(
                Finding(
                    severity="fail",
                    category="fuel_trim",
                    title=f"Extreme Combined {label} Fuel Trim ({ltft + stft:+.1f}%)",
                    detail=f"STFT ({stft:+.1f}%) + LTFT ({ltft:+.1f}%) exceeds ±25% correction.",
                )
            )

    # 7. Mode $09 VIN Sanity
    if mode09.vin and not mode09.vin_valid:
        findings.append(
            Finding(
                severity="suspect",
                category="vin",
                title=f"Non-Standard ECU VIN ({mode09.vin})",
                detail="Verify ECU VIN against the dashboard plate and door-jamb sticker (possible ECU swap).",
            )
        )
    elif not mode09.vin:
        findings.append(
            Finding(
                severity="info",
                category="vin",
                title="ECU VIN Not Reported (Mode $09 PID 02)",
                detail="Some pre-2005 vehicles do not support Mode $09 VIN reporting.",
            )
        )

    wiped_cel_suspected = wiped_signals >= 2 or (
        bool(dtcs_permanent) and not dtcs_active
    )

    has_fail = any(f.severity == "fail" for f in findings)
    has_suspect = any(f.severity == "suspect" for f in findings)

    if has_fail:
        verdict = VERDICT_FAIL
        fail_count = sum(1 for f in findings if f.severity == "fail")
        headline = f"DO NOT BUY BLIND — {fail_count} critical fault(s) detected"
    elif has_suspect:
        verdict = VERDICT_SUSPECT
        if wiped_cel_suspected:
            headline = "SUSPECT — Signs of recently cleared Check Engine Light!"
        else:
            sus_count = sum(1 for f in findings if f.severity == "suspect")
            headline = f"CAUTION — {sus_count} warning sign(s) require inspection"
    else:
        verdict = VERDICT_PASS
        headline = "CLEAN — Readiness complete, no DTCs, no wiped-CEL signs"

    return verdict, headline, wiped_cel_suspected, findings
