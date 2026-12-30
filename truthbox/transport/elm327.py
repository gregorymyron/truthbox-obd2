"""High-level ELM327 session manager: AT initialization, transport factory, and OBD queries."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from truthbox.config import DEFAULT_TCP_PORT, TransportConfig
from truthbox.transport.base import (
    AdapterInfo,
    ELM327ConnectionError,
    ELM327Error,
    ELM327ProtocolError,
    ELM327TimeoutError,
    ELM327Transport,
    ELMResponse,
)
from truthbox.transport.framing import parse_at_response, parse_obd_response
from truthbox.transport.mock_transport import MockELM327Transport
from truthbox.transport.serial_transport import SerialELM327Transport
from truthbox.transport.tcp_transport import TCPELM327Transport

_VOLTAGE_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*V?", re.IGNORECASE)


def create_transport(config: TransportConfig) -> ELM327Transport:
    """Instantiate the appropriate ELM327Transport from a target URI or device path.

    Accepted target formats:
    - `mock` or `mock://<profile>` -> MockELM327Transport
    - `tcp://<host>[:<port>]` or `<ip>:<port>` -> TCPELM327Transport
    - `serial://<path>[?baudrate=<int|auto>]` or `/dev/ttyUSB0` / `COM3` -> SerialELM327Transport
    """
    target = config.target.strip()
    lower = target.lower()

    if lower == "mock" or lower.startswith("mock://"):
        profile = target[7:].strip("/") if lower.startswith("mock://") else config.mock_profile
        profile = profile or config.mock_profile
        return MockELM327Transport(profile=profile)

    if lower.startswith("tcp://"):
        parsed = urlparse(target)
        host = parsed.hostname
        if not host:
            raise ELM327ConnectionError(f"Invalid TCP target URI: {target!r}")
        port = parsed.port or DEFAULT_TCP_PORT
        return TCPELM327Transport(host=host, port=port, connect_timeout=config.connect_timeout)

    if lower.startswith("serial://"):
        parsed = urlparse(target)
        # Handle both `serial:///dev/ttyUSB0` and `serial://COM3`.
        port_path = parsed.path if parsed.path else parsed.netloc
        if parsed.netloc and parsed.path:
            port_path = f"{parsed.netloc}{parsed.path}"
        if not port_path:
            raise ELM327ConnectionError(f"Invalid serial target URI: {target!r}")
        query = parse_qs(parsed.query)
        baud = config.baudrate
        if "baudrate" in query and query["baudrate"]:
            raw_baud = query["baudrate"][0].strip().lower()
            baud = None if raw_baud == "auto" else int(raw_baud)
        return SerialELM327Transport(
            port=port_path,
            baudrate=baud,
            connect_timeout=config.connect_timeout,
        )

    # Bare `host:port` shorthand (e.g. `192.168.0.10:35000`), excluding Windows COM ports.
    if ":" in target and not target.startswith("/") and not lower.startswith("com"):
        host_part, port_part = target.rsplit(":", 1)
        if port_part.isdigit():
            return TCPELM327Transport(
                host=host_part,
                port=int(port_part),
                connect_timeout=config.connect_timeout,
            )

    # Default: treat as a local serial device path (e.g. `/dev/ttyUSB0`, `/dev/rfcomm0`, `COM3`).
    return SerialELM327Transport(
        port=target,
        baudrate=config.baudrate,
        connect_timeout=config.connect_timeout,
    )


def _parse_voltage(lines: list[str]) -> tuple[float | None, str | None]:
    for line in lines:
        match = _VOLTAGE_RE.search(line)
        if match:
            try:
                return float(match.group(1)), line.strip()
            except ValueError:
                return None, line.strip()
    return None, None


class ELM327Session:
    """Manages an initialized ELM327 connection and resilient raw AT/OBD-II transactions."""

    def __init__(
        self,
        transport: ELM327Transport,
        config: TransportConfig | None = None,
    ) -> None:
        self.transport = transport
        self.config = config or TransportConfig()
        self.info = AdapterInfo(transport_desc=transport.description)
        self._headers_active = False

    @classmethod
    def from_config(cls, config: TransportConfig) -> ELM327Session:
        return cls(transport=create_transport(config), config=config)

    @property
    def is_connected(self) -> bool:
        return self.transport.is_open

    def connect(self, probe_ecu: bool = True) -> AdapterInfo:
        """Open transport, run ELM327 AT init sequence, read voltage, and optionally lock ECU."""
        self.transport.open()
        self.info = AdapterInfo(transport_desc=self.transport.description)

        # 1. Reset adapter (ATZ). Some cheap clones drop the first reset byte; retry once on timeout.
        try:
            atz = self.send_at("ATZ", timeout=self.config.reset_timeout)
        except ELM327TimeoutError:
            atz = self.send_at("ATZ", timeout=self.config.reset_timeout)

        ident = next((ln for ln in atz.lines if ln.strip()), "")
        if not ident:
            # Fallback to ATI if ATZ returned an empty banner.
            ati = self.send_at("ATI", timeout=self.config.command_timeout)
            ident = next((ln for ln in ati.lines if ln.strip()), "UNKNOWN")
        self.info.identifier = ident

        # 2. Core deterministic formatting (Echo OFF, Linefeeds OFF, Spaces ON).
        for cmd in ("ATE0", "ATL0", "ATS1"):
            resp = self.send_at(cmd)
            if resp.error:
                self.info.warnings.append(f"Adapter returned {resp.error!r} for {cmd}")

        # 3. Enable CAN/OBD headers (`ATH1`) for ECU IDs and explicit ISO-TP PCI reassembly.
        if self.config.use_headers:
            ath = self.send_at("ATH1")
            if ath.error is None:
                self._headers_active = True
                self.info.headers_enabled = True
            else:
                self._headers_active = False
                self.info.headers_enabled = False
                self.info.warnings.append(
                    f"ATH1 failed ({ath.error}); continuing with headers disabled."
                )
        else:
            self.send_at("ATH0")
            self._headers_active = False
            self.info.headers_enabled = False

        # 4. Optional clone-sensitive AT commands (non-fatal if adapter replies '?').
        if self.config.allow_long_messages:
            atal = self.send_at("ATAL")
            if atal.error is None:
                self.info.allow_long_supported = True
            else:
                self.info.allow_long_supported = False
                self.info.warnings.append(
                    "Adapter rejected ATAL (common on ELM327 v2.1 clones); continuing."
                )

        if self.config.elm_timeout_hex:
            atst = self.send_at(f"ATST{self.config.elm_timeout_hex}")
            if atst.error:
                self.info.warnings.append(
                    f"Adapter rejected ATST{self.config.elm_timeout_hex} ({atst.error})."
                )

        # 5. Set protocol (default ATSP0 = automatic detection).
        atsp = self.send_at(f"ATSP{self.config.protocol}")
        if atsp.error:
            raise ELM327ProtocolError(
                f"Failed to set OBD protocol via ATSP{self.config.protocol}: {atsp.error}"
            )

        # 6. Read battery voltage via ATRV (works even with KOEO / no ECU response).
        atrv = self.send_at("ATRV")
        volts, volts_raw = _parse_voltage(atrv.lines)
        self.info.voltage = volts
        self.info.voltage_raw = volts_raw

        # 7. Probe ECU with Mode $01 PID 00 to lock the active protocol.
        if probe_ecu:
            probe = self.send_obd(
                "0100",
                timeout=self.config.search_timeout,
                allow_retry_without_headers=False,
            )
            if probe.ok and probe.messages:
                self.info.ecu_connected = True
            else:
                self.info.ecu_connected = False
                err_desc = probe.error or "no valid hex payload"
                self.info.warnings.append(f"ECU probe (0100) did not connect: {err_desc}")

            atdp = self.send_at("ATDP")
            if atdp.lines:
                self.info.protocol_name = atdp.lines[0]
            atdpn = self.send_at("ATDPN")
            if atdpn.lines:
                self.info.protocol_number = atdpn.lines[0]

        return self.info

    def close(self) -> None:
        self.transport.close()

    def read_voltage(self) -> float | None:
        """Query current adapter pin-16 battery voltage via ATRV."""
        resp = self.send_at("ATRV")
        volts, volts_raw = _parse_voltage(resp.lines)
        self.info.voltage = volts
        self.info.voltage_raw = volts_raw
        return volts

    def send_at(self, command: str, timeout: float | None = None) -> ELMResponse:
        """Send an AT command and return a parsed ELMResponse."""
        effective_timeout = timeout if timeout is not None else self.config.command_timeout
        raw_text, elapsed_ms = self.transport.exchange(command, timeout=effective_timeout)
        return parse_at_response(command=command.strip().upper(), raw_text=raw_text, elapsed_ms=elapsed_ms)

    def send_obd(
        self,
        hex_command: str,
        timeout: float | None = None,
        allow_retry_without_headers: bool = True,
    ) -> ELMResponse:
        """Send a raw hex OBD-II command (e.g. '0101', '03', '06A3', '0902').

        If ISO-TP multi-frame parsing fails under `ATH1` (common on flaky ELM327 clones),
        gracefully attempts a single `ATH0` fallback retry and restores `ATH1`. If fallback
        also yields incomplete data, returns the response with `fallback_used=True` and
        complete raw hex lines preserved for logging.
        """
        norm_cmd = hex_command.strip().upper().replace(" ", "")
        effective_timeout = timeout if timeout is not None else self.config.command_timeout

        raw_text, elapsed_ms = self.transport.exchange(norm_cmd, timeout=effective_timeout)
        response = parse_obd_response(command=norm_cmd, raw_text=raw_text, elapsed_ms=elapsed_ms)

        if (
            allow_retry_without_headers
            and self._headers_active
            and response.fallback_used
            and response.error != "NO DATA"
        ):
            recovered = self._retry_obd_without_headers(norm_cmd, effective_timeout, response)
            if recovered is not None:
                return recovered

        return response

    def _retry_obd_without_headers(
        self,
        norm_cmd: str,
        timeout: float,
        primary: ELMResponse,
    ) -> ELMResponse | None:
        """Attempt one ATH0 fallback query when ATH1 ISO-TP reassembly failed, then restore ATH1."""
        try:
            ath0 = self.send_at("ATH0")
            if ath0.error is not None:
                return None

            raw_text, elapsed_ms = self.transport.exchange(norm_cmd, timeout=timeout)
            retry_resp = parse_obd_response(
                command=norm_cmd,
                raw_text=raw_text,
                elapsed_ms=elapsed_ms,
            )
        except ELM327Error:
            return None
        finally:
            try:
                self.send_at("ATH1")
            except ELM327Error:
                self._headers_active = False

        if retry_resp.messages and not retry_resp.fallback_used and retry_resp.error is None:
            retry_resp.warnings.insert(
                0,
                f"Recovered {norm_cmd} via ATH0 fallback after ATH1 ISO-TP failure "
                f"(original raw lines: {primary.raw_hex_lines}).",
            )
            return retry_resp

        # Both ATH1 and ATH0 were incomplete — return primary with full raw hex preserved.
        primary.warnings.append(
            f"ATH0 fallback retry for {norm_cmd} also failed/incomplete; "
            f"keeping raw ATH1 hex fallback."
        )
        return primary

    def __enter__(self) -> ELM327Session:
        self.connect()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()
