"""Protocol-accurate ELM327 simulator (`--mock`) returning realistic raw AT + CAN ISO-TP hex.

Profiles:
- `clean`: Healthy used vehicle — all readiness monitors complete, high distance since clear,
  no DTCs, zero misfires, healthy voltage, valid VIN / CALID / CVN.
- `suspect`: Recently wiped CEL ("sketchy flip") — MIL off, 0 active/pending DTCs,
  5 readiness monitors incomplete, only 18 km / 2 warm-ups / 35 min since DTC clear,
  and permanent DTC P0420 lingering in Mode $0A.
- `fail`: Active MIL ON, active P0302 + P0420, pending P0171, permanent P0302, elevated
  Cylinder 2 Mode $06 misfire counts, failing catalyst monitor, low voltage (11.7V).
- `flaky_clone`: Buggy ELM327 v2.1 clone — rejects `ATAL` with `?`, drops an ISO-TP
  consecutive frame under `ATH1` on `0902` (recoverable via `ATH0`), and drops a frame
  under both `ATH1` and `ATH0` on `06A3` (exercising graceful raw hex fallback logging).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from truthbox.transport.base import ELM327ConnectionError, ELM327Transport


def _encode_can_isotp_frames(ecu_id: str, payload: bytes, spaced: bool = True) -> list[str]:
    """Encode an arbitrary OBD payload into authentic CAN 11-bit ISO-TP frames (ATH1 format)."""
    sep = " " if spaced else ""

    def fmt(items: list[int]) -> str:
        return sep.join(f"{b:02X}" for b in items)

    if len(payload) <= 7:
        frame_bytes = [len(payload), *payload]
        return [f"{ecu_id}{sep}{fmt(frame_bytes)}"]

    # First Frame (FF): 0x10 | hi_nibble, lo_byte, first 6 payload bytes
    total_len = len(payload)
    ff_bytes = [0x10 | ((total_len >> 8) & 0x0F), total_len & 0xFF, *payload[:6]]
    lines = [f"{ecu_id}{sep}{fmt(ff_bytes)}"]

    offset = 6
    seq = 1
    while offset < total_len:
        chunk = list(payload[offset : offset + 7])
        # Pad 8-byte CAN frame with 0x00 like real ECUs.
        while len(chunk) < 7:
            chunk.append(0x00)
        cf_bytes = [0x20 | (seq & 0x0F), *chunk]
        lines.append(f"{ecu_id}{sep}{fmt(cf_bytes)}")
        offset += 7
        seq = (seq + 1) & 0x0F

    return lines


def _encode_ath0_lines(payload: bytes, spaced: bool = True) -> list[str]:
    """Encode an OBD payload into ELM327 `ATH0` format (single-line or `014` + `0:` multiline)."""
    sep = " " if spaced else ""

    def fmt(items: bytes | list[int]) -> str:
        return sep.join(f"{b:02X}" for b in items)

    if len(payload) <= 7:
        return [fmt(payload)]

    lines = [f"{len(payload):03X}"]
    lines.append(f"0: {fmt(payload[:6])}")
    offset = 6
    idx = 1
    while offset < len(payload):
        chunk = list(payload[offset : offset + 7])
        while len(chunk) < 7:
            chunk.append(0x00)
        lines.append(f"{idx:X}: {fmt(chunk)}")
        offset += 7
        idx += 1
    return lines


@dataclass(frozen=True, slots=True)
class MockVehicleProfile:
    """Raw OBD-II payload map for a simulated vehicle."""

    name: str
    adapter_id: str
    voltage_str: str
    protocol_name: str
    protocol_number: str
    supports_atal: bool
    payloads: dict[str, list[tuple[str, bytes]]]
    drop_last_frame_ath1: frozenset[str] = frozenset()
    drop_last_frame_always: frozenset[str] = frozenset()


def _vin_payload(vin: str) -> bytes:
    raw_vin = vin.encode("ascii")
    if len(raw_vin) != 17:
        raise ValueError(f"VIN must be 17 ASCII chars, got {len(raw_vin)}")
    return bytes([0x49, 0x02, 0x01]) + raw_vin


def _calid_payload(calid: str) -> bytes:
    encoded = calid.encode("ascii")[:16].ljust(16, b"\x00")
    return bytes([0x49, 0x04, 0x01]) + encoded


def _build_profiles() -> dict[str, MockVehicleProfile]:
    base_supported = {
        "0100": [("7E8", bytes.fromhex("41 00 BE 3F A8 13"))],
        "0120": [("7E8", bytes.fromhex("41 20 80 07 B0 11"))],
        "0140": [("7E8", bytes.fromhex("41 40 FA D0 00 00"))],
        "0600": [("7E8", bytes.fromhex("46 00 C0 00 00 01"))],
        "0620": [("7E8", bytes.fromhex("46 20 80 00 00 01"))],
        "06A0": [("7E8", bytes.fromhex("46 A0 F8 00 00 00"))],
        "0900": [("7E8", bytes.fromhex("49 00 55 40 00 00"))],
    }

    clean_payloads = {
        **base_supported,
        # Mode 01: MIL off, 0 DTCs, all supported monitors complete
        "0101": [("7E8", bytes.fromhex("41 01 00 07 E5 00"))],
        "0106": [("7E8", bytes.fromhex("41 06 81"))],          # STFT B1: +0.8%
        "0107": [("7E8", bytes.fromhex("41 07 7E"))],          # LTFT B1: -1.6%
        "010C": [("7E8", bytes.fromhex("41 0C 0B B8"))],       # 750 RPM
        "0130": [("7E8", bytes.fromhex("41 30 FF"))],          # 255 warm-ups since clear
        "0131": [("7E8", bytes.fromhex("41 31 37 78"))],       # 14,200 km since clear
        "0142": [("7E8", bytes.fromhex("41 42 37 28"))],       # 14.120 V
        "014E": [("7E8", bytes.fromhex("41 4E FF FF"))],       # 65,535 min since clear
        # Modes 03 / 07 / 0A: Zero DTCs across ECM + TCM
        "03": [("7E8", bytes.fromhex("43 00")), ("7E9", bytes.fromhex("43 00"))],
        "07": [("7E8", bytes.fromhex("47 00"))],
        "0A": [("7E8", bytes.fromhex("4A 00"))],
        # Mode 06: Healthy O2, Catalyst, and Misfire counters (all 0)
        "0601": [("7E8", bytes.fromhex("46 01 01 0A 00 8F 00 32 00 FA"))],
        "0621": [("7E8", bytes.fromhex("46 21 80 0A 00 12 00 00 00 64"))],
        "06A1": [("7E8", bytes.fromhex("46 A1 0B 24 00 00 00 00 00 32"))],
        "06A2": [("7E8", bytes.fromhex("46 A2 0B 24 00 00 00 00 00 32 A2 0C 24 00 00 00 00 00 32"))],
        "06A3": [("7E8", bytes.fromhex("46 A3 0B 24 00 00 00 00 00 32 A3 0C 24 00 00 00 00 00 32"))],
        "06A4": [("7E8", bytes.fromhex("46 A4 0B 24 00 00 00 00 00 32 A4 0C 24 00 00 00 00 00 32"))],
        "06A5": [("7E8", bytes.fromhex("46 A5 0B 24 00 00 00 00 00 32 A5 0C 24 00 00 00 00 00 32"))],
        # Mode 09: VIN, CALID, CVN
        "0902": [("7E8", _vin_payload("1HGCM82633A004352"))],
        "0904": [("7E8", _calid_payload("37805-RAA-A560"))],
        "0906": [("7E8", bytes.fromhex("49 06 01 A4 7C 21 9B"))],
    }

    suspect_payloads = {
        **clean_payloads,
        # MIL off, 0 active DTCs, but 5 non-continuous monitors incomplete (freshly cleared!)
        "0101": [("7E8", bytes.fromhex("41 01 00 07 E5 E5"))],
        "0106": [("7E8", bytes.fromhex("41 06 85"))],          # STFT B1: +3.9%
        "0107": [("7E8", bytes.fromhex("41 07 8A"))],          # LTFT B1: +7.8%
        "0130": [("7E8", bytes.fromhex("41 30 02"))],          # Only 2 warm-ups since clear
        "0131": [("7E8", bytes.fromhex("41 31 00 12"))],       # Only 18 km since clear
        "0142": [("7E8", bytes.fromhex("41 42 36 1A"))],       # 13.850 V
        "014E": [("7E8", bytes.fromhex("41 4E 00 23"))],       # Only 35 min since clear
        # Active & pending cleared, but Permanent DTC P0420 still caught in Mode 0A!
        "03": [("7E8", bytes.fromhex("43 00"))],
        "07": [("7E8", bytes.fromhex("47 00"))],
        "0A": [("7E8", bytes.fromhex("4A 01 04 20"))],
        # Catalyst monitor borderline
        "0621": [("7E8", bytes.fromhex("46 21 80 0A 00 5E 00 00 00 64"))],
        "0902": [("7E8", _vin_payload("JT2BG22K8W0123456"))],
        "0904": [("7E8", _calid_payload("89663-06412"))],
        "0906": [("7E8", bytes.fromhex("49 06 01 5B E2 10 44"))],
    }

    fail_payloads = {
        **clean_payloads,
        # MIL ON (0x80 | 2 DTCs = 0x82), Catalyst & O2 incomplete
        "0101": [("7E8", bytes.fromhex("41 01 82 07 E5 21"))],
        "0106": [("7E8", bytes.fromhex("41 06 9A"))],          # STFT B1: +20.3% (lean!)
        "0107": [("7E8", bytes.fromhex("41 07 A0"))],          # LTFT B1: +25.0% (lean!)
        "0130": [("7E8", bytes.fromhex("41 30 14"))],          # 20 warm-ups
        "0131": [("7E8", bytes.fromhex("41 31 02 80"))],       # 640 km
        "0142": [("7E8", bytes.fromhex("41 42 2D C8"))],       # 11.720 V (weak battery/alt)
        "014E": [("7E8", bytes.fromhex("41 4E 05 8C"))],       # 1,420 min
        # Active P0302 + P0420 (ECM) and P0700 (TCM 7E9), Pending P0171, Permanent P0302
        "03": [
            ("7E8", bytes.fromhex("43 02 03 02 04 20")),
            ("7E9", bytes.fromhex("43 01 07 00")),
        ],
        "07": [("7E8", bytes.fromhex("47 01 01 71"))],
        "0A": [("7E8", bytes.fromhex("4A 01 03 02"))],
        # Catalyst FAIL (0x008C = 140 > max 0x0064 = 100), Cyl 2 Misfire FAIL (42 EWMA, 67 current)
        "0621": [("7E8", bytes.fromhex("46 21 80 0A 00 8C 00 00 00 64"))],
        "06A3": [("7E8", bytes.fromhex("46 A3 0B 24 00 2A 00 00 00 32 A3 0C 24 00 43 00 00 00 32"))],
        "0902": [("7E8", _vin_payload("1FA6P8CF5H5209876"))],
        "0904": [("7E8", _calid_payload("FR3A-14C204-BD"))],
        "0906": [("7E8", bytes.fromhex("49 06 01 C9 01 88 FE"))],
    }

    return {
        "clean": MockVehicleProfile(
            name="clean",
            adapter_id="ELM327 v1.5",
            voltage_str="14.1V",
            protocol_name="AUTO, ISO 15765-4 (CAN 11/500)",
            protocol_number="A6",
            supports_atal=True,
            payloads=clean_payloads,
        ),
        "suspect": MockVehicleProfile(
            name="suspect",
            adapter_id="ELM327 v1.5",
            voltage_str="13.8V",
            protocol_name="AUTO, ISO 15765-4 (CAN 11/500)",
            protocol_number="A6",
            supports_atal=True,
            payloads=suspect_payloads,
        ),
        "fail": MockVehicleProfile(
            name="fail",
            adapter_id="ELM327 v1.5",
            voltage_str="11.7V",
            protocol_name="AUTO, ISO 15765-4 (CAN 11/500)",
            protocol_number="A6",
            supports_atal=True,
            payloads=fail_payloads,
        ),
        "flaky_clone": MockVehicleProfile(
            name="flaky_clone",
            adapter_id="ELM327 v2.1",
            voltage_str="12.5V",
            protocol_name="AUTO, ISO 15765-4 (CAN 11/500)",
            protocol_number="A6",
            supports_atal=False,
            payloads=fail_payloads,
            drop_last_frame_ath1=frozenset({"0902"}),
            drop_last_frame_always=frozenset({"06A3"}),
        ),
    }


MOCK_PROFILES: dict[str, MockVehicleProfile] = _build_profiles()


class MockELM327Transport(ELM327Transport):
    """In-memory ELM327 simulator returning raw CR-delimited AT and ISO-TP hex responses."""

    def __init__(self, profile: str = "clean", latency_ms: float = 2.0) -> None:
        if profile not in MOCK_PROFILES:
            available = ", ".join(sorted(MOCK_PROFILES))
            raise ValueError(f"Unknown mock profile {profile!r}. Choose from: {available}")
        self.profile = MOCK_PROFILES[profile]
        self.latency_ms = latency_ms
        self._open = False
        self._rx_buffer = bytearray()

        # Simulated ELM327 state flags
        self._echo = True
        self._linefeeds = True
        self._spaces = True
        self._headers = False
        self._protocol = "0"
        self._protocol_locked = False

    @property
    def description(self) -> str:
        return f"mock://{self.profile.name}"

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        self._open = True
        self._rx_buffer.clear()

    def close(self) -> None:
        self._open = False
        self._rx_buffer.clear()

    def flush_input(self) -> None:
        self._rx_buffer.clear()

    def write_raw(self, data: bytes) -> None:
        if not self._open:
            raise ELM327ConnectionError("Mock transport is not open")

        if self.latency_ms > 0:
            time.sleep(self.latency_ms / 1000.0)

        cmd_raw = data.decode("ascii", errors="ignore").strip()
        response_lines = self._handle_command(cmd_raw)

        eol = "\r\n" if self._linefeeds else "\r"
        wire_parts: list[str] = []
        if self._echo and cmd_raw:
            wire_parts.append(cmd_raw)
        wire_parts.extend(response_lines)

        wire = eol.join(wire_parts) + eol + ">"
        self._rx_buffer.extend(wire.encode("ascii"))

    def read_until_prompt(self, timeout: float) -> bytes:
        if not self._open:
            raise ELM327ConnectionError("Mock transport is not open")
        out = bytes(self._rx_buffer)
        self._rx_buffer.clear()
        return out

    def _handle_command(self, cmd_raw: str) -> list[str]:
        cmd = cmd_raw.upper().replace(" ", "")
        if not cmd:
            return ["?"]

        # --- AT commands ---
        if cmd.startswith("AT"):
            return self._handle_at(cmd)

        # --- Raw hex OBD-II commands ---
        out_lines: list[str] = []
        if not self._protocol_locked:
            out_lines.append("SEARCHING...")
            self._protocol_locked = True

        ecu_entries = self.profile.payloads.get(cmd)
        if not ecu_entries:
            out_lines.append("NO DATA")
            return out_lines

        for ecu_id, payload in ecu_entries:
            if self._headers:
                frames = _encode_can_isotp_frames(ecu_id, payload, spaced=self._spaces)
                if (
                    cmd in self.profile.drop_last_frame_ath1
                    or cmd in self.profile.drop_last_frame_always
                ) and len(frames) > 1:
                    frames = frames[:-1]
            else:
                frames = _encode_ath0_lines(payload, spaced=self._spaces)
                if cmd in self.profile.drop_last_frame_always and len(frames) > 2:
                    frames = frames[:-1]
            out_lines.extend(frames)

        return out_lines

    def _handle_at(self, cmd: str) -> list[str]:
        if cmd == "ATZ":
            self._echo = True
            self._linefeeds = True
            self._spaces = True
            self._headers = False
            self._protocol = "0"
            self._protocol_locked = False
            return ["", self.profile.adapter_id]
        if cmd == "ATI":
            return [self.profile.adapter_id]
        if cmd == "ATE0":
            self._echo = False
            return ["OK"]
        if cmd == "ATE1":
            self._echo = True
            return ["OK"]
        if cmd == "ATL0":
            self._linefeeds = False
            return ["OK"]
        if cmd == "ATL1":
            self._linefeeds = True
            return ["OK"]
        if cmd == "ATS0":
            self._spaces = False
            return ["OK"]
        if cmd == "ATS1":
            self._spaces = True
            return ["OK"]
        if cmd == "ATH0":
            self._headers = False
            return ["OK"]
        if cmd == "ATH1":
            self._headers = True
            return ["OK"]
        if cmd == "ATAL":
            return ["OK"] if self.profile.supports_atal else ["?"]
        if cmd.startswith("ATST"):
            return ["OK"]
        if cmd.startswith("ATSP"):
            self._protocol = cmd[4:] or "0"
            self._protocol_locked = False
            return ["OK"]
        if cmd == "ATRV":
            return [self.profile.voltage_str]
        if cmd == "ATDP":
            return [self.profile.protocol_name]
        if cmd == "ATDPN":
            return [self.profile.protocol_number]
        if cmd in ("ATCAF0", "ATCAF1", "ATAT0", "ATAT1", "ATAT2"):
            return ["OK"]
        return ["?"]
