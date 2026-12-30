"""Mode $09 OBD-II parsers: VIN (PID 02), Calibration IDs (PID 04), and CVNs (PID 06)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from truthbox.transport.base import ELMResponse

_VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")


@dataclass(slots=True)
class Mode09Info:
    """Vehicle identification and ECU calibration integrity metadata."""

    vin: str | None = None
    vin_valid: bool = False
    vin_ecu: str | None = None
    calibration_ids: list[dict[str, str | None]] = field(default_factory=list)
    cvns: list[dict[str, str | None]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    raw_responses: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _strip_mode09_prefix(payload: bytes, pid: int) -> bytes | None:
    """Strip `49 <PID>` and optional CAN message-count byte."""
    if len(payload) < 3 or payload[0] != 0x49 or payload[1] != pid:
        return None
    return payload[2:]


def parse_vin(response: ELMResponse) -> tuple[str | None, bool, str | None, list[str]]:
    """Decode Mode $09 PID 02 (17-character ASCII VIN)."""
    warnings = list(response.warnings)
    for msg in response.messages:
        body = _strip_mode09_prefix(msg.payload, 0x02)
        if body is None:
            continue
        # CAN Format: `49 02 01 <17 ASCII bytes>`; some ECUs omit count byte or pad with NULs.
        candidate_bytes = body[1:] if len(body) >= 18 and body[0] <= 0x05 else body
        cleaned = "".join(
            chr(b) for b in candidate_bytes if 0x20 <= b <= 0x7E
        ).strip().upper()

        # Trim to 17 chars if ECU appended trailing spaces/padding.
        if len(cleaned) >= 17:
            vin = cleaned[:17]
            valid = bool(_VIN_RE.match(vin))
            if not valid:
                warnings.append(f"Decoded VIN {vin!r} contains non-standard VIN characters.")
            return vin, valid, msg.ecu_id, warnings

        if cleaned:
            warnings.append(f"Incomplete VIN decoded ({len(cleaned)} chars): {cleaned!r}")
            return cleaned, False, msg.ecu_id, warnings

    return None, False, None, warnings


def parse_calids(response: ELMResponse) -> tuple[list[dict[str, str | None]], list[str]]:
    """Decode Mode $09 PID 04 (Calibration IDs — 16-byte NUL-padded ASCII strings)."""
    warnings = list(response.warnings)
    results: list[dict[str, str | None]] = []

    for msg in response.messages:
        body = _strip_mode09_prefix(msg.payload, 0x04)
        if body is None:
            continue

        # CAN format: first byte is count (N), followed by N * 16-byte ASCII chunks.
        if len(body) >= 17 and (len(body) - 1) % 16 == 0:
            count = body[0]
            raw_chunks = body[1:]
            num = min(count, len(raw_chunks) // 16) if count > 0 else len(raw_chunks) // 16
        elif len(body) >= 16:
            # Some ECUs omit count or pad unevenly; split on 16-byte boundaries.
            raw_chunks = body[1:] if body[0] <= 0x08 and len(body) > 16 else body
            num = max(1, len(raw_chunks) // 16)
        else:
            raw_chunks = body
            num = 1

        for idx in range(num):
            chunk = raw_chunks[idx * 16 : (idx + 1) * 16] if len(raw_chunks) >= 16 else raw_chunks
            calid = "".join(chr(b) for b in chunk if 0x20 <= b <= 0x7E).strip()
            if calid:
                results.append({"ecu_id": msg.ecu_id, "calid": calid})

    return results, warnings


def parse_cvns(response: ELMResponse) -> tuple[list[dict[str, str | None]], list[str]]:
    """Decode Mode $09 PID 06 (Calibration Verification Numbers — 4-byte hex checksums)."""
    warnings = list(response.warnings)
    results: list[dict[str, str | None]] = []

    for msg in response.messages:
        body = _strip_mode09_prefix(msg.payload, 0x06)
        if body is None:
            continue

        if len(body) >= 5 and (len(body) - 1) % 4 == 0:
            count = body[0]
            raw_chunks = body[1:]
            num = min(count, len(raw_chunks) // 4) if count > 0 else len(raw_chunks) // 4
        elif len(body) >= 4:
            raw_chunks = body[1:] if body[0] <= 0x08 and len(body) >= 5 else body
            num = len(raw_chunks) // 4
        else:
            warnings.append(f"Short Mode $09 PID 06 CVN payload from ECU {msg.ecu_id}: {msg.payload_hex}")
            continue

        for idx in range(num):
            chunk = raw_chunks[idx * 4 : (idx + 1) * 4]
            cvn_hex = "".join(f"{b:02X}" for b in chunk)
            results.append({"ecu_id": msg.ecu_id, "cvn": cvn_hex})

    return results, warnings
