"""ELM327 response framing, error detection, and ISO-TP (ISO 15765-4) reassembly.

Handles real-world ELM327 output formats:
1. CAN 11-bit (`7E8`) and 29-bit (`18DAF110`) with headers ON (`ATH1`) + ISO-TP PCI bytes
   (Single Frame `0x`, First Frame `1x yy`, Consecutive Frame `2n`), including interleaved
   multi-ECU replies and out-of-order consecutive frames.
2. ELM327 auto-formatted multiline output (`ATH0`: byte-count line `014` + `0: ...`, `1: ...`).
3. Legacy non-CAN protocols (J1850 / ISO 9141-2 / KWP2000) with or without headers.
4. Graceful fallback on malformed, truncated, or clone-corrupted multi-frame responses:
   never raises; preserves raw hex lines and sets `fallback_used=True` with clear warnings.
"""

from __future__ import annotations

import re
from collections import OrderedDict

from truthbox.transport.base import ECUMessage, ELMResponse

# Informational status lines emitted by ELM327 before actual ECU data.
_STATUS_PREFIXES: tuple[str, ...] = (
    "SEARCHING...",
    "BUS INIT:",
)

# Canonical ELM327 error tokens (checked case-insensitively).
_ERROR_TOKENS: tuple[str, ...] = (
    "UNABLE TO CONNECT",
    "NO DATA",
    "CAN ERROR",
    "BUS INIT: ERROR",
    "BUS INIT: ...ERROR",
    "BUS ERROR",
    "BUFFER FULL",
    "DATA ERROR",
    "FB ERROR",
    "LV RESET",
    "LP ALERT",
    "ACT ALERT",
    "STOPPED",
    "?",
)

# Matches an indexed multiline frame from ELM327 (`0: 49 02 01 ...` or `7E8 0: 49 02 ...`).
_INDEXED_LINE_RE = re.compile(
    r"^(?:(?P<ecu>[0-9A-F]{3}|[0-9A-F]{8})\s+)?(?P<idx>[0-9A-F]+):\s*(?P<hex>[0-9A-F\s]+)$"
)

# Matches a standalone hex byte-count line preceding `0:` multiline frames (e.g., `014`, `00A`).
_BYTE_COUNT_RE = re.compile(r"^[0-9A-F]{3}$")

# Matches purely hex tokens (spaced or unspaced).
_PURE_HEX_RE = re.compile(r"^[0-9A-F]+(?:\s+[0-9A-F]+)*$")

# Matches ELM327 ERRxx codes (e.g., ERR94).
_ERR_CODE_RE = re.compile(r"^ERR[0-9A-F]{2}$")


def normalize_lines(raw_text: str, sent_command: str) -> list[str]:
    """Split ELM327 response text into cleaned, non-empty lines with echo removed."""
    raw_lines = re.split(r"[\r\n]+", raw_text)
    cleaned: list[str] = []
    cmd_norm = sent_command.strip().upper().replace(" ", "")
    echo_stripped = False

    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        # Strip echoed command on the first matching line (e.g., before ATE0 takes effect).
        if not echo_stripped and cmd_norm and stripped.upper().replace(" ", "") == cmd_norm:
            echo_stripped = True
            continue
        cleaned.append(stripped)

    return cleaned


def _detect_error_token(line: str) -> str | None:
    """Return a canonical ELM327 error string if the line represents an adapter error."""
    upper = line.upper().strip()
    if upper in ("?", "NO DATA", "STOPPED", "CAN ERROR", "BUS ERROR", "BUFFER FULL",
                 "UNABLE TO CONNECT", "FB ERROR", "LV RESET", "LP ALERT", "ACT ALERT"):
        return upper
    if upper.startswith("BUS INIT:") and "ERROR" in upper:
        return "BUS INIT: ERROR"
    if _ERR_CODE_RE.match(upper):
        return upper
    for token in _ERROR_TOKENS:
        if token != "?" and token in upper:
            return token
    return None


def _is_status_line(line: str) -> bool:
    upper = line.upper().strip()
    if upper == "SEARCHING...":
        return True
    if upper.startswith("BUS INIT:") and "ERROR" not in upper:
        return True
    return False


def parse_at_response(command: str, raw_text: str, elapsed_ms: float = 0.0) -> ELMResponse:
    """Parse an AT command response (no hex OBD-II framing expected)."""
    lines = normalize_lines(raw_text, command)
    status_messages: list[str] = []
    data_lines: list[str] = []
    error: str | None = None

    for line in lines:
        if _is_status_line(line):
            status_messages.append(line)
            continue
        err = _detect_error_token(line)
        if err is not None:
            error = err
            continue
        data_lines.append(line)

    return ELMResponse(
        command=command,
        raw_text=raw_text,
        lines=data_lines,
        status_messages=status_messages,
        error=error,
        elapsed_ms=elapsed_ms,
    )


def _split_can_header_and_bytes(line: str) -> tuple[str | None, bytes | None, bool]:
    """Attempt to split a hex line into (ecu_id, payload_bytes, is_can).

    Supports:
    - Spaced 11-bit CAN:   `7E8 06 41 00 BE 3E B8 13`
    - Spaced 29-bit CAN:   `18DAF110 06 41 00 BE 3E B8 13` or `18 DA F1 10 06 41 ...`
    - Unspaced 11-bit CAN: `7E8064100BE3EB813` (3-char header + even hex bytes)
    - Unspaced 29-bit CAN: `18DAF110064100BE3EB813` (8-char `18DAF1xx` header + even hex bytes)
    - Headerless hex:      `41 00 BE 3E B8 13`
    """
    upper = line.upper().strip()
    tokens = upper.split()

    if len(tokens) >= 2:
        first = tokens[0]
        rest = tokens[1:]
        # Spaced 11-bit CAN ID (3 hex digits, e.g., 7E8..7EF) or 29-bit CAN ID (8 hex digits).
        if len(first) in (3, 8) and all(len(t) == 2 for t in rest):
            try:
                return first, bytes(int(t, 16) for t in rest), True
            except ValueError:
                return None, None, False

        # Spaced 29-bit CAN ID printed as 4 separate bytes: `18 DA F1 10 <PCI> ...`
        if (
            len(tokens) >= 6
            and all(len(t) == 2 for t in tokens)
            and tokens[0] == "18"
            and tokens[1] == "DA"
            and tokens[2] == "F1"
        ):
            try:
                ecu_id = "".join(tokens[:4])
                return ecu_id, bytes(int(t, 16) for t in tokens[4:]), True
            except ValueError:
                return None, None, False

        # All 2-character hex bytes (headerless CAN/OBD or legacy J1850/ISO9141 with 3-byte hdr).
        if all(len(t) == 2 for t in tokens):
            try:
                return None, bytes(int(t, 16) for t in tokens), False
            except ValueError:
                return None, None, False

    elif len(tokens) == 1:
        compact = tokens[0]
        # Unspaced 11-bit CAN: odd length >= 5, first 3 chars are ECU ID (e.g., 7E8...).
        if len(compact) >= 5 and len(compact) % 2 == 1:
            ecu_id = compact[:3]
            body = compact[3:]
            try:
                return ecu_id, bytes.fromhex(body), True
            except ValueError:
                return None, None, False
        # Unspaced 29-bit CAN starting with 18DAF1: 8-char header + even bytes.
        if len(compact) >= 10 and len(compact) % 2 == 0 and compact.startswith("18DAF1"):
            ecu_id = compact[:8]
            body = compact[8:]
            try:
                return ecu_id, bytes.fromhex(body), True
            except ValueError:
                return None, None, False
        # Unspaced headerless even hex bytes.
        if len(compact) >= 2 and len(compact) % 2 == 0:
            try:
                return None, bytes.fromhex(compact), False
            except ValueError:
                return None, None, False

    return None, None, False


def _reassemble_can_isotp_for_ecu(
    ecu_id: str, frames: list[tuple[bytes, str]]
) -> list[ECUMessage]:
    """Reassemble ISO 15765-2 (ISO-TP) single and multi-frame CAN messages for one ECU.

    Falls back gracefully to raw frame bytes if PCI bytes are corrupt, frames are missing,
    or the adapter produces non-standard clone framing.
    """
    results: list[ECUMessage] = []
    idx = 0
    total_frames = len(frames)

    while idx < total_frames:
        data, raw_line = frames[idx]
        if not data:
            idx += 1
            continue

        pci_byte = data[0]
        pci_type = (pci_byte & 0xF0) >> 4

        # --- Single Frame (SF): PCI = 0x0L ---
        if pci_type == 0x0:
            sf_len = pci_byte & 0x0F
            avail = len(data) - 1
            if 1 <= sf_len <= avail:
                results.append(
                    ECUMessage(
                        ecu_id=ecu_id,
                        payload=data[1 : 1 + sf_len],
                        raw_frames=[raw_line],
                        iso_tp_complete=True,
                        expected_length=sf_len,
                        fallback_used=False,
                    )
                )
            else:
                results.append(
                    ECUMessage(
                        ecu_id=ecu_id,
                        payload=data[1:] if avail > 0 else data,
                        raw_frames=[raw_line],
                        iso_tp_complete=False,
                        expected_length=sf_len if sf_len > 0 else None,
                        fallback_used=True,
                        warnings=[
                            f"ECU {ecu_id}: invalid ISO-TP single-frame length "
                            f"({sf_len} vs {avail} available bytes); preserved raw hex."
                        ],
                    )
                )
            idx += 1
            continue

        # --- First Frame (FF): PCI = 0x1H 0xLL ---
        if pci_type == 0x1:
            if len(data) < 3:
                results.append(
                    ECUMessage(
                        ecu_id=ecu_id,
                        payload=data,
                        raw_frames=[raw_line],
                        iso_tp_complete=False,
                        expected_length=None,
                        fallback_used=True,
                        warnings=[f"ECU {ecu_id}: truncated ISO-TP first frame; preserved raw hex."],
                    )
                )
                idx += 1
                continue

            expected_len = ((pci_byte & 0x0F) << 8) | data[1]
            assembled = bytearray(data[2:])
            used_raw = [raw_line]
            warnings: list[str] = []
            idx += 1

            # Gather consecutive frames (PCI 0x2N) until next SF/FF or end of ECU frames.
            cf_queue: list[tuple[int, bytes, str]] = []
            while idx < total_frames:
                next_data, next_raw = frames[idx]
                if not next_data:
                    idx += 1
                    continue
                next_type = (next_data[0] & 0xF0) >> 4
                if next_type == 0x2:
                    seq = next_data[0] & 0x0F
                    cf_queue.append((seq, next_data[1:], next_raw))
                    idx += 1
                elif next_type == 0x3:
                    # Flow Control echoed on bus; skip with note.
                    warnings.append(f"ECU {ecu_id}: ignored echoed ISO-TP Flow Control frame.")
                    idx += 1
                else:
                    break

            expected_seq = 1
            reordered = False
            pending = list(cf_queue)

            while pending and len(assembled) < expected_len:
                if pending[0][0] == expected_seq:
                    _, chunk, cf_raw = pending.pop(0)
                    assembled.extend(chunk)
                    used_raw.append(cf_raw)
                    expected_seq = (expected_seq + 1) & 0x0F
                else:
                    # Try to find the expected sequence nibble if adapter delivered out of order.
                    match_pos = next(
                        (i for i, item in enumerate(pending) if item[0] == expected_seq),
                        None,
                    )
                    if match_pos is not None:
                        reordered = True
                        _, chunk, cf_raw = pending.pop(match_pos)
                        assembled.extend(chunk)
                        used_raw.append(cf_raw)
                        expected_seq = (expected_seq + 1) & 0x0F
                    else:
                        # Missing sequence frame -> append remaining in arrival order as raw fallback.
                        warnings.append(
                            f"ECU {ecu_id}: missing ISO-TP consecutive frame seq 0x{expected_seq:X}."
                        )
                        for _, chunk, cf_raw in pending:
                            assembled.extend(chunk)
                            used_raw.append(cf_raw)
                        pending.clear()
                        break

            if reordered:
                warnings.append(f"ECU {ecu_id}: reordered out-of-sequence ISO-TP frames.")

            # Include any trailing unused raw CF lines for forensic logging.
            for _, _, leftover_raw in pending:
                used_raw.append(leftover_raw)

            if len(assembled) >= expected_len and expected_len > 0 and not any(
                "missing ISO-TP" in w for w in warnings
            ):
                results.append(
                    ECUMessage(
                        ecu_id=ecu_id,
                        payload=bytes(assembled[:expected_len]),
                        raw_frames=used_raw,
                        iso_tp_complete=True,
                        expected_length=expected_len,
                        fallback_used=False,
                        warnings=warnings,
                    )
                )
            else:
                warnings.append(
                    f"ECU {ecu_id}: ISO-TP multi-frame incomplete "
                    f"(expected {expected_len} bytes, assembled {len(assembled)} bytes); "
                    f"raw hex preserved."
                )
                results.append(
                    ECUMessage(
                        ecu_id=ecu_id,
                        payload=bytes(assembled),
                        raw_frames=used_raw,
                        iso_tp_complete=False,
                        expected_length=expected_len,
                        fallback_used=True,
                        warnings=warnings,
                    )
                )
            continue

        # --- Unexpected PCI (orphan CF `2x`, Flow Control `3x`, or clone without PCI bytes) ---
        results.append(
            ECUMessage(
                ecu_id=ecu_id,
                payload=data,
                raw_frames=[raw_line],
                iso_tp_complete=False,
                expected_length=None,
                fallback_used=True,
                warnings=[
                    f"ECU {ecu_id}: unrecognized ISO-TP PCI byte 0x{pci_byte:02X}; "
                    f"preserved raw frame bytes."
                ],
            )
        )
        idx += 1

    return results


def _parse_indexed_multiline(lines: list[str]) -> tuple[list[ECUMessage], list[str]]:
    """Parse ELM327 `ATH0` auto-formatted multiline output (`014` + `0: ...`, `1: ...`)."""
    expected_len: int | None = None
    grouped: OrderedDict[str | None, list[tuple[int, bytes, str]]] = OrderedDict()
    remaining_lines: list[str] = []

    for line in lines:
        upper = line.upper().strip()
        if _BYTE_COUNT_RE.match(upper) and not grouped:
            # 3-char hex length header (e.g., `014` = 20 bytes).
            # Only treat as byte-count when followed by indexed lines; verified below.
            expected_len = int(upper, 16)
            continue

        match = _INDEXED_LINE_RE.match(upper)
        if match:
            ecu_id = match.group("ecu")
            seq_idx = int(match.group("idx"), 16)
            hex_tokens = match.group("hex").split()
            try:
                if all(len(t) == 2 for t in hex_tokens):
                    chunk = bytes(int(t, 16) for t in hex_tokens)
                else:
                    chunk = bytes.fromhex("".join(hex_tokens))
            except ValueError:
                remaining_lines.append(line)
                continue
            grouped.setdefault(ecu_id, []).append((seq_idx, chunk, line))
        else:
            remaining_lines.append(line)

    messages: list[ECUMessage] = []
    for ecu_id, items in grouped.items():
        items_sorted = sorted(items, key=lambda x: x[0])
        seq_numbers = [x[0] for x in items_sorted]
        expected_seqs = list(range(len(items_sorted)))
        assembled = bytearray()
        raw_frames: list[str] = []
        warnings: list[str] = []

        for _, chunk, raw_line in items_sorted:
            assembled.extend(chunk)
            raw_frames.append(raw_line)

        complete = seq_numbers == expected_seqs
        if not complete:
            warnings.append(
                f"Indexed multiline sequence gap (got {seq_numbers}); raw hex preserved."
            )

        if expected_len is not None:
            if len(assembled) < expected_len:
                complete = False
                warnings.append(
                    f"Indexed multiline truncated: expected {expected_len} bytes, "
                    f"got {len(assembled)}; raw hex preserved."
                )
            else:
                assembled = assembled[:expected_len]

        messages.append(
            ECUMessage(
                ecu_id=ecu_id,
                payload=bytes(assembled),
                raw_frames=raw_frames,
                iso_tp_complete=complete,
                expected_length=expected_len,
                fallback_used=not complete,
                warnings=warnings,
            )
        )

    return messages, remaining_lines


def _strip_legacy_header_if_present(data: bytes) -> tuple[str | None, bytes]:
    """Handle legacy J1850 / ISO 9141-2 / KWP2000 responses with 3-byte header + 1-byte CRC.

    Example: `48 6B 10 41 00 BE 3E B8 13 <chk>` -> ecu_id=`486B10`, payload=`41 00 BE 3E B8 13`.
    """
    if len(data) >= 6 and (
        (data[0] in (0x48, 0x41) and data[1] == 0x6B)
        or ((data[0] & 0xC0) == 0x80 and data[1] == 0xF1)
    ):
        ecu_id = "".join(f"{b:02X}" for b in data[:3])
        return ecu_id, data[3:-1]
    return None, data


def parse_obd_response(command: str, raw_text: str, elapsed_ms: float = 0.0) -> ELMResponse:
    """Parse a raw hex OBD-II response from ELM327 into structured ECU messages.

    Never raises on malformed frames; preserves raw hex lines and records warnings when
    falling back from ISO-TP reassembly.
    """
    lines = normalize_lines(raw_text, command)
    status_messages: list[str] = []
    candidate_lines: list[str] = []
    raw_hex_lines: list[str] = []
    warnings: list[str] = []
    error: str | None = None

    for line in lines:
        if _is_status_line(line):
            status_messages.append(line)
            continue

        # Some clones append `<DATA ERROR` to an otherwise valid hex frame line.
        upper = line.upper()
        if "<DATA ERROR" in upper:
            prefix = line[: upper.index("<DATA ERROR")].strip()
            warnings.append(f"Adapter flagged <DATA ERROR on line: {line}")
            if prefix:
                candidate_lines.append(prefix)
            else:
                error = "DATA ERROR"
            continue

        err = _detect_error_token(line)
        if err is not None:
            # Keep the first fatal/primary error, unless data lines were also captured.
            if error is None:
                error = err
            continue

        candidate_lines.append(line)

    messages: list[ECUMessage] = []

    # 1) Check for ELM327 ATH0 auto-formatted indexed multiline frames (`0: ...`, `1: ...`).
    if any(_INDEXED_LINE_RE.match(ln.upper()) for ln in candidate_lines):
        indexed_msgs, leftover = _parse_indexed_multiline(candidate_lines)
        messages.extend(indexed_msgs)
        for msg in indexed_msgs:
            raw_hex_lines.extend(msg.raw_frames)
        candidate_lines = leftover

    # 2) Parse remaining CAN (with ATH1 headers) or headerless/legacy hex lines.
    can_by_ecu: OrderedDict[str, list[tuple[bytes, str]]] = OrderedDict()
    non_can_lines: list[tuple[bytes, str]] = []

    for line in candidate_lines:
        upper = line.upper().strip()
        if not _PURE_HEX_RE.match(upper):
            warnings.append(f"Ignored non-hex line in OBD response: {line!r}")
            continue

        raw_hex_lines.append(upper)
        ecu_id, payload_bytes, is_can = _split_can_header_and_bytes(upper)
        if payload_bytes is None:
            warnings.append(f"Could not tokenize hex line: {upper!r}")
            continue

        if is_can and ecu_id is not None:
            can_by_ecu.setdefault(ecu_id, []).append((payload_bytes, upper))
        else:
            non_can_lines.append((payload_bytes, upper))

    # Reassemble ISO-TP per CAN ECU.
    for ecu_id, frames in can_by_ecu.items():
        messages.extend(_reassemble_can_isotp_for_ecu(ecu_id, frames))

    # Handle headerless or legacy J1850 / ISO 9141-2 / KWP2000 frames.
    if non_can_lines:
        legacy_by_ecu: OrderedDict[str | None, list[tuple[bytes, str]]] = OrderedDict()
        for data, raw_line in non_can_lines:
            ecu_id, stripped = _strip_legacy_header_if_present(data)
            legacy_by_ecu.setdefault(ecu_id, []).append((stripped, raw_line))

        for ecu_id, items in legacy_by_ecu.items():
            for payload, raw_line in items:
                messages.append(
                    ECUMessage(
                        ecu_id=ecu_id,
                        payload=payload,
                        raw_frames=[raw_line],
                        iso_tp_complete=True,
                        expected_length=len(payload),
                        fallback_used=False,
                    )
                )

    # Propagate per-message fallback flags & warnings up to ELMResponse.
    fallback_used = any(m.fallback_used for m in messages)
    for m in messages:
        warnings.extend(m.warnings)

    # If the adapter reported DATA ERROR or BUFFER FULL alongside partial data, mark fallback.
    if error in ("DATA ERROR", "BUFFER FULL") and messages:
        fallback_used = True
        warnings.append(f"Adapter reported {error} alongside partial hex data; preserved raw hex.")

    return ELMResponse(
        command=command,
        raw_text=raw_text,
        lines=candidate_lines if not raw_hex_lines else list(raw_hex_lines),
        status_messages=status_messages,
        error=error,
        messages=messages,
        raw_hex_lines=raw_hex_lines,
        fallback_used=fallback_used,
        warnings=warnings,
        elapsed_ms=elapsed_ms,
    )
