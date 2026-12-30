"""Core transport abstractions, response dataclasses, and exceptions for ELM327 links."""

from __future__ import annotations

import abc
import time
from dataclasses import asdict, dataclass, field
from typing import Any


class ELM327Error(Exception):
    """Base exception for all ELM327 transport and protocol failures."""


class ELM327ConnectionError(ELM327Error):
    """Raised when the serial port or TCP socket cannot be opened or drops mid-session."""


class ELM327TimeoutError(ELM327Error):
    """Raised when the adapter does not return a '>' prompt before the deadline."""

    def __init__(self, message: str, partial_raw: bytes = b"") -> None:
        super().__init__(message)
        self.partial_raw = partial_raw


class ELM327ProtocolError(ELM327Error):
    """Raised when ELM327 initialization or protocol negotiation fails unrecoverably."""


@dataclass(slots=True)
class ECUMessage:
    """Single ECU response payload (reassembled via ISO-TP or preserved via raw fallback)."""

    ecu_id: str | None
    payload: bytes
    raw_frames: list[str] = field(default_factory=list)
    iso_tp_complete: bool = True
    expected_length: int | None = None
    fallback_used: bool = False
    warnings: list[str] = field(default_factory=list)

    @property
    def payload_hex(self) -> str:
        """Space-delimited uppercase hex representation of the payload."""
        return " ".join(f"{b:02X}" for b in self.payload)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ecu_id": self.ecu_id,
            "payload_hex": self.payload_hex,
            "raw_frames": list(self.raw_frames),
            "iso_tp_complete": self.iso_tp_complete,
            "expected_length": self.expected_length,
            "fallback_used": self.fallback_used,
            "warnings": list(self.warnings),
        }


@dataclass(slots=True)
class ELMResponse:
    """Parsed response to a single AT or raw hex OBD-II command."""

    command: str
    raw_text: str
    lines: list[str] = field(default_factory=list)
    status_messages: list[str] = field(default_factory=list)
    error: str | None = None
    messages: list[ECUMessage] = field(default_factory=list)
    raw_hex_lines: list[str] = field(default_factory=list)
    fallback_used: bool = False
    warnings: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        """True when no adapter error occurred and at least one line/message was received."""
        return self.error is None and (bool(self.messages) or bool(self.lines))

    @property
    def is_no_data(self) -> bool:
        return self.error == "NO DATA"

    @property
    def primary_payload(self) -> bytes | None:
        """Convenience accessor for the first ECU message payload, if any."""
        return self.messages[0].payload if self.messages else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "raw_text": self.raw_text,
            "lines": list(self.lines),
            "status_messages": list(self.status_messages),
            "error": self.error,
            "messages": [m.to_dict() for m in self.messages],
            "raw_hex_lines": list(self.raw_hex_lines),
            "fallback_used": self.fallback_used,
            "warnings": list(self.warnings),
            "elapsed_ms": round(self.elapsed_ms, 2),
        }


@dataclass(slots=True)
class AdapterInfo:
    """Metadata gathered during ELM327 initialization."""

    identifier: str = "UNKNOWN"
    transport_desc: str = ""
    voltage: float | None = None
    voltage_raw: str | None = None
    protocol_name: str | None = None
    protocol_number: str | None = None
    ecu_connected: bool = False
    headers_enabled: bool = False
    allow_long_supported: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ELM327Transport(abc.ABC):
    """Abstract byte-level transport for communicating with an ELM327 adapter."""

    PROMPT_BYTE = b">"

    @property
    @abc.abstractmethod
    def description(self) -> str:
        """Human-readable transport identifier (e.g. tcp://192.168.0.10:35000)."""

    @property
    @abc.abstractmethod
    def is_open(self) -> bool:
        """Whether the underlying link is currently open."""

    @abc.abstractmethod
    def open(self) -> None:
        """Establish the connection to the ELM327 adapter."""

    @abc.abstractmethod
    def close(self) -> None:
        """Close the connection cleanly."""

    @abc.abstractmethod
    def flush_input(self) -> None:
        """Discard any unread stale bytes waiting in the receive buffer."""

    @abc.abstractmethod
    def write_raw(self, data: bytes) -> None:
        """Transmit raw bytes to the adapter."""

    @abc.abstractmethod
    def read_until_prompt(self, timeout: float) -> bytes:
        """Read bytes until the ELM327 '>' prompt is received or timeout expires."""

    def exchange(self, command: str, timeout: float) -> tuple[str, float]:
        """Send an ASCII command terminated with CR ('\\r') and read until '>'.

        Returns:
            A tuple of (decoded_raw_response_without_prompt, elapsed_ms).
        """
        if not self.is_open:
            raise ELM327ConnectionError(f"Transport is not open: {self.description}")

        self.flush_input()
        wire_cmd = command.strip().encode("ascii", errors="ignore") + b"\r"

        start = time.monotonic()
        self.write_raw(wire_cmd)
        raw_bytes = self.read_until_prompt(timeout=timeout)
        elapsed_ms = (time.monotonic() - start) * 1000.0

        # Strip NULs (common on CH340/PL2303 USB adapters after reset) and trailing prompt.
        cleaned = raw_bytes.replace(b"\x00", b"")
        prompt_idx = cleaned.rfind(self.PROMPT_BYTE)
        if prompt_idx != -1:
            cleaned = cleaned[:prompt_idx]

        decoded = cleaned.decode("ascii", errors="replace")
        return decoded, elapsed_ms

    def __enter__(self) -> ELM327Transport:
        self.open()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()
