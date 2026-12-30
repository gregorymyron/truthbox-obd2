"""Mode $06 CAN (ISO 15765-4) onboard monitoring test parser with raw hex fallback logging.

Focuses on high-value pre-purchase monitors:
- O2 sensors (OBDMID 0x01..0x08)
- Catalyst monitors (OBDMID 0x21..0x22)
- EVAP monitors (OBDMID 0x3A..0x3D)
- Misfire monitors (OBDMID 0xA1 general, 0xA2..0xAD per-cylinder)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from truthbox.transport.base import ELMResponse

# Standard ISO 15765-4 OBDMID labels relevant to pre-purchase inspection.
OBDMID_NAMES: dict[int, str] = {
    0x01: "O2 Sensor Bank 1 Sensor 1",
    0x02: "O2 Sensor Bank 1 Sensor 2",
    0x03: "O2 Sensor Bank 1 Sensor 3",
    0x05: "O2 Sensor Bank 2 Sensor 1",
    0x06: "O2 Sensor Bank 2 Sensor 2",
    0x21: "Catalyst Monitor Bank 1",
    0x22: "Catalyst Monitor Bank 2",
    0x3A: "EVAP Monitor (Cap Off)",
    0x3B: "EVAP Monitor (0.090 in)",
    0x3C: "EVAP Monitor (0.040 in)",
    0x3D: "EVAP Monitor (0.020 in)",
    0xA1: "Misfire Monitor General Data",
    0xA2: "Misfire Cylinder 1",
    0xA3: "Misfire Cylinder 2",
    0xA4: "Misfire Cylinder 3",
    0xA5: "Misfire Cylinder 4",
    0xA6: "Misfire Cylinder 5",
    0xA7: "Misfire Cylinder 6",
    0xA8: "Misfire Cylinder 7",
    0xA9: "Misfire Cylinder 8",
    0xAA: "Misfire Cylinder 9",
    0xAB: "Misfire Cylinder 10",
    0xAC: "Misfire Cylinder 11",
    0xAD: "Misfire Cylinder 12",
}

# Standard SAE J1979 Test IDs (TIDs).
TID_NAMES: dict[int, str] = {
    0x01: "Rich-to-Lean Sensor Threshold Voltage",
    0x02: "Lean-to-Rich Sensor Threshold Voltage",
    0x03: "Low Sensor Voltage for Switch Time",
    0x04: "High Sensor Voltage for Switch Time",
    0x05: "Rich-to-Lean Switch Time",
    0x06: "Lean-to-Rich Switch Time",
    0x07: "Minimum Sensor Voltage for Test Cycle",
    0x08: "Maximum Sensor Voltage for Test Cycle",
    0x09: "Time Between Sensor Transitions",
    0x0A: "Sensor Period",
    0x0B: "EWMA Misfire Counts (Last 10 Cycles)",
    0x0C: "Misfire Counts (Current / Last Cycle)",
}

# Subset of SAE J1979 Unit & Scaling IDs (UAID): uaid -> (multiplier, offset, unit, signed).
UAID_SCALING: dict[int, tuple[float, float, str, bool]] = {
    0x01: (1.0, 0.0, "raw", False),
    0x02: (0.1, 0.0, "raw", False),
    0x03: (0.01, 0.0, "raw", False),
    0x04: (0.001, 0.0, "raw", False),
    0x05: (0.0000305, 0.0, "raw", False),
    0x06: (0.000305, 0.0, "raw", False),
    0x07: (0.25, 0.0, "rpm", False),
    0x0A: (0.122, 0.0, "mV", False),
    0x0B: (0.001, 0.0, "V", False),
    0x0C: (0.01, 0.0, "V", False),
    0x0D: (0.00390625, 0.0, "mA", False),
    0x10: (1.0, 0.0, "ms", False),
    0x11: (100.0, 0.0, "ms", False),
    0x12: (1.0, 0.0, "s", False),
    0x24: (1.0, 0.0, "counts", False),
    0x29: (0.25, 0.0, "Pa", False),
    0x2C: (0.01, 0.0, "g", False),
    0x81: (1.0, 0.0, "raw", True),
    0x82: (0.1, 0.0, "raw", True),
    0x83: (0.01, 0.0, "raw", True),
    0x84: (0.001, 0.0, "raw", True),
    0x8A: (0.122, 0.0, "mV", True),
    0x8B: (0.001, 0.0, "V", True),
    0x8C: (0.01, 0.0, "V", True),
    0x90: (1.0, 0.0, "ms", True),
    0x96: (0.1, 0.0, "°C", True),
    0xFC: (0.01, 0.0, "%", True),
}

# Target OBDMIDs to probe during a pre-purchase Truth Box scan.
TARGET_MODE06_MIDS: tuple[int, ...] = (
    0x01, 0x02, 0x05, 0x06,  # O2 sensors
    0x21, 0x22,              # Catalysts
    0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0xA6, 0xA7, 0xA8, 0xA9,  # Misfire general + cyl 1..8
)


@dataclass(slots=True)
class Mode06TestResult:
    """Single decoded CAN ISO 15765-4 Mode $06 test record (9 bytes per record)."""

    ecu_id: str | None
    obdmid: int
    obdmid_name: str
    tid: int
    tid_name: str
    uaid: int
    value: float
    min_limit: float
    max_limit: float
    unit: str
    passed: bool
    raw_value: int
    raw_min: int
    raw_max: int
    raw_hex: str

    @property
    def is_misfire(self) -> bool:
        return 0xA1 <= self.obdmid <= 0xAD

    @property
    def is_catalyst(self) -> bool:
        return self.obdmid in (0x21, 0x22)

    @property
    def is_o2(self) -> bool:
        return 0x01 <= self.obdmid <= 0x08

    @property
    def borderline(self) -> bool:
        """True when passing but >= 85% of the upper threshold (e.g. aging catalyst)."""
        if not self.passed:
            return False
        if self.max_limit > self.min_limit and self.max_limit > 0:
            ratio = (self.value - self.min_limit) / (self.max_limit - self.min_limit)
            return ratio >= 0.85
        return False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["obdmid_hex"] = f"0x{self.obdmid:02X}"
        d["tid_hex"] = f"0x{self.tid:02X}"
        d["uaid_hex"] = f"0x{self.uaid:02X}"
        d["borderline"] = self.borderline
        return d


@dataclass(slots=True)
class Mode06RawFallback:
    """Preserved raw hex record when a Mode $06 reply is incomplete or non-standard."""

    command: str
    obdmid_hex: str
    reason: str
    raw_hex_lines: list[str] = field(default_factory=list)
    partial_payload_hex: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Mode06Report:
    """Aggregated Mode $06 scan results + raw hex fallback log."""

    supported_mids: list[str] = field(default_factory=list)
    tests: list[Mode06TestResult] = field(default_factory=list)
    raw_fallbacks: list[Mode06RawFallback] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def failed_tests(self) -> list[Mode06TestResult]:
        return [t for t in self.tests if not t.passed]

    @property
    def misfire_tests(self) -> list[Mode06TestResult]:
        return [t for t in self.tests if t.is_misfire]

    @property
    def nonzero_misfires(self) -> list[Mode06TestResult]:
        return [t for t in self.tests if t.is_misfire and t.value > 0]

    @property
    def catalyst_tests(self) -> list[Mode06TestResult]:
        return [t for t in self.tests if t.is_catalyst]

    @property
    def o2_tests(self) -> list[Mode06TestResult]:
        return [t for t in self.tests if t.is_o2]

    def to_dict(self) -> dict[str, Any]:
        return {
            "supported_mids": list(self.supported_mids),
            "tests": [t.to_dict() for t in self.tests],
            "failed_count": len(self.failed_tests),
            "raw_fallbacks": [f.to_dict() for f in self.raw_fallbacks],
            "warnings": list(self.warnings),
        }


def _decode_u16(hi: int, lo: int, signed: bool) -> int:
    raw = (hi << 8) | lo
    if signed and raw >= 0x8000:
        return raw - 0x10000
    return raw


def _scale_value(raw: int, uaid: int) -> tuple[float, str]:
    mult, offset, unit, _ = UAID_SCALING.get(uaid, (1.0, 0.0, f"UAID 0x{uaid:02X}", False))
    scaled = raw * mult + offset
    # Keep integer counts clean and decimals tidy.
    if mult == 1.0 and offset == 0.0:
        return float(int(round(scaled))), unit
    return round(scaled, 4), unit


def parse_supported_mode06_mids(response: ELMResponse, base_mid: int) -> set[int]:
    """Decode Mode $06 availability bitmaps (`0600`, `0620`, `06A0`, etc.)."""
    for msg in response.messages:
        p = msg.payload
        if len(p) >= 6 and p[0] == 0x46 and p[1] == base_mid:
            bitmap = int.from_bytes(p[2:6], "big")
            supported: set[int] = set()
            for offset in range(1, 33):
                if bitmap & (1 << (32 - offset)):
                    supported.add(base_mid + offset)
            return supported
    return set()


def parse_mode06_response(
    response: ELMResponse,
    requested_mid: int,
) -> tuple[list[Mode06TestResult], list[Mode06RawFallback]]:
    """Parse a CAN ISO 15765-4 Mode $06 response into test results + any raw fallbacks.

    CAN Mode $06 payload format after `0x46`:
    Repeated 9-byte records: [OBDMID, TID, UAID, VAL_HI, VAL_LO, MIN_HI, MIN_LO, MAX_HI, MAX_LO]
    """
    tests: list[Mode06TestResult] = []
    fallbacks: list[Mode06RawFallback] = []
    mid_hex = f"0x{requested_mid:02X}"

    if response.is_no_data:
        return tests, fallbacks

    if response.error and not response.messages:
        fallbacks.append(
            Mode06RawFallback(
                command=response.command,
                obdmid_hex=mid_hex,
                reason=f"Adapter error: {response.error}",
                raw_hex_lines=list(response.raw_hex_lines or response.lines),
            )
        )
        return tests, fallbacks

    for msg in response.messages:
        payload = msg.payload
        if msg.fallback_used or not msg.iso_tp_complete:
            fallbacks.append(
                Mode06RawFallback(
                    command=response.command,
                    obdmid_hex=mid_hex,
                    reason="; ".join(msg.warnings) or "Incomplete ISO-TP multi-frame Mode $06 response",
                    raw_hex_lines=list(msg.raw_frames or response.raw_hex_lines),
                    partial_payload_hex=msg.payload_hex,
                )
            )
            # Still attempt to decode any complete leading 9-byte records from partial payload!

        if not payload or payload[0] != 0x46:
            if not (msg.fallback_used or not msg.iso_tp_complete):
                fallbacks.append(
                    Mode06RawFallback(
                        command=response.command,
                        obdmid_hex=mid_hex,
                        reason="Unexpected Mode $06 header byte (expected 0x46)",
                        raw_hex_lines=list(msg.raw_frames or response.raw_hex_lines),
                        partial_payload_hex=msg.payload_hex,
                    )
                )
            continue

        body = payload[1:]
        if len(body) < 9:
            fallbacks.append(
                Mode06RawFallback(
                    command=response.command,
                    obdmid_hex=mid_hex,
                    reason=f"Non-CAN or short Mode $06 payload ({len(body)} bytes, expected multiples of 9)",
                    raw_hex_lines=list(msg.raw_frames or response.raw_hex_lines),
                    partial_payload_hex=msg.payload_hex,
                )
            )
            continue

        # Parse every complete 9-byte CAN Mode $06 record.
        num_records = len(body) // 9
        trailing = len(body) % 9
        if trailing != 0 and not (msg.fallback_used or not msg.iso_tp_complete):
            fallbacks.append(
                Mode06RawFallback(
                    command=response.command,
                    obdmid_hex=mid_hex,
                    reason=f"Trailing {trailing} unaligned byte(s) after {num_records} Mode $06 record(s)",
                    raw_hex_lines=list(msg.raw_frames or response.raw_hex_lines),
                    partial_payload_hex=msg.payload_hex,
                )
            )

        for i in range(num_records):
            rec = body[i * 9 : (i + 1) * 9]
            obdmid, tid, uaid = rec[0], rec[1], rec[2]
            signed = UAID_SCALING.get(uaid, (1.0, 0.0, "", False))[3]
            raw_val = _decode_u16(rec[3], rec[4], signed)
            raw_min = _decode_u16(rec[5], rec[6], signed)
            raw_max = _decode_u16(rec[7], rec[8], signed)

            val, unit = _scale_value(raw_val, uaid)
            min_v, _ = _scale_value(raw_min, uaid)
            max_v, _ = _scale_value(raw_max, uaid)

            passed = min_v <= val <= max_v
            tid_name = TID_NAMES.get(tid, f"Manufacturer Test 0x{tid:02X}")
            mid_name = OBDMID_NAMES.get(obdmid, f"OBDMID 0x{obdmid:02X}")

            tests.append(
                Mode06TestResult(
                    ecu_id=msg.ecu_id,
                    obdmid=obdmid,
                    obdmid_name=mid_name,
                    tid=tid,
                    tid_name=tid_name,
                    uaid=uaid,
                    value=val,
                    min_limit=min_v,
                    max_limit=max_v,
                    unit=unit,
                    passed=passed,
                    raw_value=raw_val,
                    raw_min=raw_min,
                    raw_max=raw_max,
                    raw_hex=" ".join(f"{b:02X}" for b in rec),
                )
            )

    return tests, fallbacks
