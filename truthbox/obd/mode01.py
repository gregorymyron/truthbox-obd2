"""Mode $01 OBD-II parsers: readiness monitors, cleared-DTC forensics, fuel trims, and voltage."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from truthbox.transport.base import ELMResponse

# Non-continuous readiness monitor definitions per SAE J1979 (bytes C = supported, D = incomplete).
SPARK_MONITORS: tuple[tuple[int, str], ...] = (
    (0, "Catalyst"),
    (1, "Heated Catalyst"),
    (2, "Evaporative System"),
    (3, "Secondary Air System"),
    (4, "A/C Refrigerant"),
    (5, "Oxygen Sensor"),
    (6, "Oxygen Sensor Heater"),
    (7, "EGR / VVT System"),
)

COMPRESSION_MONITORS: tuple[tuple[int, str], ...] = (
    (0, "NMHC Catalyst"),
    (1, "NOx / SCR Aftertreatment"),
    (2, "Reserved"),
    (3, "Boost Pressure"),
    (4, "Reserved"),
    (5, "Exhaust Gas Sensor"),
    (6, "PM Filter Monitoring"),
    (7, "EGR / VVT System"),
)

CONTINUOUS_MONITORS: tuple[tuple[int, str], ...] = (
    (0, "Misfire"),
    (1, "Fuel System"),
    (2, "Components"),
)


@dataclass(slots=True)
class MonitorStatus:
    """Single OBD-II emissions readiness monitor status."""

    name: str
    continuous: bool
    supported: bool
    complete: bool | None  # None when unsupported

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ReadinessSummary:
    """Decoded Mode $01 PID 01 (Monitor status since DTCs cleared)."""

    ecu_id: str | None = None
    mil_on: bool = False
    dtc_count: int = 0
    ignition_type: str = "spark"  # "spark" or "compression"
    monitors: list[MonitorStatus] = field(default_factory=list)
    supported_count: int = 0
    complete_count: int = 0
    incomplete_count: int = 0
    incomplete_names: list[str] = field(default_factory=list)
    raw_hex: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ecu_id": self.ecu_id,
            "mil_on": self.mil_on,
            "dtc_count": self.dtc_count,
            "ignition_type": self.ignition_type,
            "monitors": [m.to_dict() for m in self.monitors],
            "supported_count": self.supported_count,
            "complete_count": self.complete_count,
            "incomplete_count": self.incomplete_count,
            "incomplete_names": list(self.incomplete_names),
            "raw_hex": self.raw_hex,
            "warnings": list(self.warnings),
        }


@dataclass(slots=True)
class Mode01Snapshot:
    """Combined Mode $01 pre-purchase snapshot."""

    readiness: ReadinessSummary | None = None
    warmups_since_clear: int | None = None  # PID 30 (count, max 255)
    distance_since_clear_km: int | None = None  # PID 31 (km, max 65535)
    time_since_clear_min: int | None = None  # PID 4E (minutes, max 65535)
    control_module_voltage: float | None = None  # PID 42 (V)
    adapter_voltage: float | None = None  # ATRV (V)
    rpm: float | None = None  # PID 0C
    coolant_temp_c: int | None = None  # PID 05
    stft_b1_pct: float | None = None  # PID 06
    ltft_b1_pct: float | None = None  # PID 07
    stft_b2_pct: float | None = None  # PID 08
    ltft_b2_pct: float | None = None  # PID 09
    supported_pids: list[str] = field(default_factory=list)
    raw_responses: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def effective_voltage(self) -> float | None:
        return self.control_module_voltage if self.control_module_voltage is not None else self.adapter_voltage

    @property
    def distance_since_clear_mi(self) -> float | None:
        if self.distance_since_clear_km is None:
            return None
        return round(self.distance_since_clear_km * 0.621371, 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "readiness": self.readiness.to_dict() if self.readiness else None,
            "warmups_since_clear": self.warmups_since_clear,
            "distance_since_clear_km": self.distance_since_clear_km,
            "distance_since_clear_mi": self.distance_since_clear_mi,
            "time_since_clear_min": self.time_since_clear_min,
            "control_module_voltage": self.control_module_voltage,
            "adapter_voltage": self.adapter_voltage,
            "effective_voltage": self.effective_voltage,
            "rpm": self.rpm,
            "coolant_temp_c": self.coolant_temp_c,
            "stft_b1_pct": self.stft_b1_pct,
            "ltft_b1_pct": self.ltft_b1_pct,
            "stft_b2_pct": self.stft_b2_pct,
            "ltft_b2_pct": self.ltft_b2_pct,
            "supported_pids": list(self.supported_pids),
            "warnings": list(self.warnings),
            "raw_responses": self.raw_responses,
        }


def _find_mode01_payload(response: ELMResponse, expected_pid: int) -> tuple[str | None, bytes | None]:
    """Return (ecu_id, data_bytes_after_41_PID) from the best matching ECU message."""
    for msg in response.messages:
        p = msg.payload
        if len(p) >= 2 and p[0] == 0x41 and p[1] == expected_pid:
            return msg.ecu_id, p[2:]
    return None, None


def parse_supported_pids(response: ELMResponse, base_pid: int) -> set[int]:
    """Decode a 4-byte SAE J1979 PID support bitmap (`0100`, `0120`, `0140`, etc.)."""
    _, data = _find_mode01_payload(response, base_pid)
    if data is None or len(data) < 4:
        return set()
    bitmap = int.from_bytes(data[:4], "big")
    supported: set[int] = set()
    for offset in range(1, 33):
        if bitmap & (1 << (32 - offset)):
            supported.add(base_pid + offset)
    return supported


def parse_readiness(response: ELMResponse) -> ReadinessSummary | None:
    """Decode Mode $01 PID 01 readiness status bytes A, B, C, D."""
    ecu_id, data = _find_mode01_payload(response, 0x01)
    if data is None or len(data) < 4:
        return None

    byte_a, byte_b, byte_c, byte_d = data[0], data[1], data[2], data[3]
    mil_on = bool(byte_a & 0x80)
    dtc_count = byte_a & 0x7F
    is_compression = bool(byte_b & 0x08)

    monitors: list[MonitorStatus] = []

    # Continuous monitors: bits 0..2 of byte B = available, bits 4..6 = incomplete (1 = NOT complete).
    for bit, name in CONTINUOUS_MONITORS:
        supported = bool(byte_b & (1 << bit))
        incomplete = bool(byte_b & (1 << (bit + 4)))
        monitors.append(
            MonitorStatus(
                name=name,
                continuous=True,
                supported=supported,
                complete=(not incomplete) if supported else None,
            )
        )

    # Non-continuous monitors: byte C = available, byte D = incomplete (1 = NOT complete).
    table = COMPRESSION_MONITORS if is_compression else SPARK_MONITORS
    for bit, name in table:
        if name == "Reserved":
            continue
        supported = bool(byte_c & (1 << bit))
        incomplete = bool(byte_d & (1 << bit))
        monitors.append(
            MonitorStatus(
                name=name,
                continuous=False,
                supported=supported,
                complete=(not incomplete) if supported else None,
            )
        )

    supported_mons = [m for m in monitors if m.supported]
    incomplete_mons = [m.name for m in supported_mons if m.complete is False]
    complete_count = sum(1 for m in supported_mons if m.complete is True)

    return ReadinessSummary(
        ecu_id=ecu_id,
        mil_on=mil_on,
        dtc_count=dtc_count,
        ignition_type="compression" if is_compression else "spark",
        monitors=monitors,
        supported_count=len(supported_mons),
        complete_count=complete_count,
        incomplete_count=len(incomplete_mons),
        incomplete_names=incomplete_mons,
        raw_hex=" ".join(f"{b:02X}" for b in data[:4]),
        warnings=list(response.warnings),
    )


def parse_fuel_trim_pct(response: ELMResponse, pid: int) -> float | None:
    """Decode SAE J1979 fuel trim PIDs (06, 07, 08, 09): (A - 128) * 100 / 128."""
    _, data = _find_mode01_payload(response, pid)
    if data is None or len(data) < 1:
        return None
    return round((data[0] - 128) * 100.0 / 128.0, 1)


def parse_uint8_pid(response: ELMResponse, pid: int) -> int | None:
    """Decode a 1-byte unsigned PID (e.g. PID 30 warm-ups since clear)."""
    _, data = _find_mode01_payload(response, pid)
    if data is None or len(data) < 1:
        return None
    return int(data[0])


def parse_uint16_pid(response: ELMResponse, pid: int) -> int | None:
    """Decode a 2-byte big-endian unsigned PID (e.g. PID 31 distance, PID 4E time)."""
    _, data = _find_mode01_payload(response, pid)
    if data is None or len(data) < 2:
        return None
    return (data[0] << 8) | data[1]


def parse_control_module_voltage(response: ELMResponse) -> float | None:
    """Decode Mode $01 PID 42 control module voltage: ((A*256)+B)/1000 V."""
    val = parse_uint16_pid(response, 0x42)
    if val is None:
        return None
    return round(val / 1000.0, 2)


def parse_rpm(response: ELMResponse) -> float | None:
    """Decode Mode $01 PID 0C engine RPM: ((A*256)+B)/4."""
    val = parse_uint16_pid(response, 0x0C)
    if val is None:
        return None
    return round(val / 4.0, 1)


def parse_coolant_temp_c(response: ELMResponse) -> int | None:
    """Decode Mode $01 PID 05 engine coolant temperature: A - 40 (°C)."""
    val = parse_uint8_pid(response, 0x05)
    if val is None:
        return None
    return val - 40
