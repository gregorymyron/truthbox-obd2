"""Mode $03 (Active), $07 (Pending), and $0A (Permanent) DTC decoders (SAE J2012)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from truthbox.transport.base import ELMResponse

_SYSTEM_PREFIX = ("P", "C", "B", "U")

# Standard SAE J2012 generic OBD-II descriptions for high-frequency pre-purchase codes.
# Intentionally generic SAE only (no custom OEM UDS database).
GENERIC_DTC_DESCRIPTIONS: dict[str, str] = {
    "P0010": "Intake Camshaft Position Actuator Circuit (Bank 1)",
    "P0011": "Intake Camshaft Position Timing Over-Advanced (Bank 1)",
    "P0012": "Intake Camshaft Position Timing Over-Retarded (Bank 1)",
    "P0016": "Crankshaft/Camshaft Position Correlation (Bank 1 Sensor A)",
    "P0101": "Mass Air Flow (MAF) Circuit Range/Performance",
    "P0113": "Intake Air Temperature Sensor 1 Circuit High",
    "P0118": "Engine Coolant Temperature Circuit High",
    "P0128": "Coolant Thermostat Below Regulating Temperature",
    "P0130": "O2 Sensor Circuit (Bank 1 Sensor 1)",
    "P0131": "O2 Sensor Circuit Low Voltage (Bank 1 Sensor 1)",
    "P0133": "O2 Sensor Circuit Slow Response (Bank 1 Sensor 1)",
    "P0134": "O2 Sensor Circuit No Activity Detected (Bank 1 Sensor 1)",
    "P0135": "O2 Sensor Heater Circuit (Bank 1 Sensor 1)",
    "P0138": "O2 Sensor Circuit High Voltage (Bank 1 Sensor 2)",
    "P0141": "O2 Sensor Heater Circuit (Bank 1 Sensor 2)",
    "P0171": "System Too Lean (Bank 1)",
    "P0172": "System Too Rich (Bank 1)",
    "P0174": "System Too Lean (Bank 2)",
    "P0175": "System Too Rich (Bank 2)",
    "P0300": "Random / Multiple Cylinder Misfire Detected",
    "P0301": "Cylinder 1 Misfire Detected",
    "P0302": "Cylinder 2 Misfire Detected",
    "P0303": "Cylinder 3 Misfire Detected",
    "P0304": "Cylinder 4 Misfire Detected",
    "P0305": "Cylinder 5 Misfire Detected",
    "P0306": "Cylinder 6 Misfire Detected",
    "P0307": "Cylinder 7 Misfire Detected",
    "P0308": "Cylinder 8 Misfire Detected",
    "P0325": "Knock Sensor 1 Circuit (Bank 1)",
    "P0335": "Crankshaft Position Sensor A Circuit",
    "P0340": "Camshaft Position Sensor A Circuit (Bank 1)",
    "P0401": "Exhaust Gas Recirculation (EGR) Flow Insufficient",
    "P0420": "Catalyst System Efficiency Below Threshold (Bank 1)",
    "P0430": "Catalyst System Efficiency Below Threshold (Bank 2)",
    "P0440": "Evaporative Emission System Malfunction",
    "P0442": "Evaporative Emission System Leak Detected (Small Leak)",
    "P0446": "Evaporative Emission System Vent Control Circuit",
    "P0455": "Evaporative Emission System Leak Detected (Large Leak)",
    "P0456": "Evaporative Emission System Leak Detected (Very Small Leak)",
    "P0505": "Idle Air Control System Malfunction",
    "P0507": "Idle Air Control System RPM Higher Than Expected",
    "P0562": "System Voltage Low",
    "P0563": "System Voltage High",
    "P0606": "ECM / PCM Processor Fault",
    "P0700": "Transmission Control System Malfunction (MIL Request)",
    "P0715": "Input/Turbine Speed Sensor Circuit",
    "P0730": "Incorrect Gear Ratio",
    "P0741": "Torque Converter Clutch Circuit Performance / Stuck Off",
    "U0100": "Lost Communication With ECM / PCM",
    "U0101": "Lost Communication With TCM",
    "U0121": "Lost Communication With ABS Control Module",
}


@dataclass(slots=True)
class DTCRecord:
    """Single decoded OBD-II Diagnostic Trouble Code."""

    code: str
    category: str  # "active", "pending", or "permanent"
    ecu_id: str | None
    description: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def decode_dtc_pair(high: int, low: int) -> str | None:
    """Decode a 2-byte SAE J2012 DTC pair into a 5-character code (or None if 00 00)."""
    if high == 0 and low == 0:
        return None
    prefix = _SYSTEM_PREFIX[(high >> 6) & 0x03]
    second = (high >> 4) & 0x03
    third = high & 0x0F
    fourth = (low >> 4) & 0x0F
    fifth = low & 0x0F
    return f"{prefix}{second:X}{third:X}{fourth:X}{fifth:X}"


def describe_dtc(code: str) -> str:
    """Return a concise generic SAE J2012 description if known."""
    norm = code.upper().strip()
    if norm in GENERIC_DTC_DESCRIPTIONS:
        return GENERIC_DTC_DESCRIPTIONS[norm]
    if norm.startswith(("P1", "P3", "B1", "C1", "U1")):
        return "Manufacturer-Specific Code (check OEM service manual)"
    return "Generic OBD-II Fault Code"


def parse_dtcs(response: ELMResponse, response_mode_byte: int, category: str) -> list[DTCRecord]:
    """Parse Mode $03 (0x43), $07 (0x47), or $0A (0x4A) responses across all replying ECUs.

    Handles both CAN (where byte 1 is DTC count: `43 <count> <hi> <lo>...`) and legacy
    ISO-9141/J1850/KWP2000 (where DTC pairs immediately follow `43`: `43 <hi> <lo>...`).
    """
    records: list[DTCRecord] = []
    seen: set[tuple[str | None, str]] = set()

    for msg in response.messages:
        payload = msg.payload
        if not payload or payload[0] != response_mode_byte:
            continue

        body = payload[1:]
        if not body:
            continue

        # Detect CAN count-prefixed layout vs legacy unprefixed layout:
        # CAN 11-bit/29-bit responses (and count==0 responses like `43 00`) start with a 1-byte count.
        # Under CAN: len(body) == 1 + 2*N (odd length) or body == b"\x00".
        # Under legacy (non-CAN): len(body) == 2*N (even length, e.g. 6 bytes = 3 pairs).
        is_can_ecu = bool(msg.ecu_id and len(msg.ecu_id) in (3, 8))
        if len(body) == 1 and body[0] == 0:
            continue

        if is_can_ecu or (len(body) % 2 == 1):
            dtc_count = body[0]
            pair_bytes = body[1:]
            if dtc_count == 0:
                continue
            max_pairs = min(dtc_count, len(pair_bytes) // 2)
        else:
            pair_bytes = body
            max_pairs = len(pair_bytes) // 2

        for idx in range(max_pairs):
            hi = pair_bytes[idx * 2]
            lo = pair_bytes[idx * 2 + 1]
            code = decode_dtc_pair(hi, lo)
            if not code:
                continue
            key = (msg.ecu_id, code)
            if key in seen:
                continue
            seen.add(key)
            records.append(
                DTCRecord(
                    code=code,
                    category=category,
                    ecu_id=msg.ecu_id,
                    description=describe_dtc(code),
                )
            )

    return records
