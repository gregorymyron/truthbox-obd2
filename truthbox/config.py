"""Runtime configuration and Termux/MicroSD path defaults for Truth Box."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# Standard baud rates used by ELM327 / STN1110 / FTDI / CH340 USB OTG & BT adapters.
DEFAULT_BAUDRATES: tuple[int, ...] = (38400, 115200, 9600, 500000)

# Standard Wi-Fi ELM327 adapter defaults.
DEFAULT_TCP_HOST = "192.168.0.10"
DEFAULT_TCP_PORT = 35000

# Local web UI bind defaults (single-user Termux appliance).
DEFAULT_WEB_HOST = "127.0.0.1"
DEFAULT_WEB_PORT = 8080


def resolve_default_report_dir() -> Path:
    """Resolve the default report output directory, preferring Termux MicroSD storage."""
    env_override = os.environ.get("TRUTHBOX_REPORT_DIR")
    if env_override:
        return Path(env_override).expanduser()

    home = Path.home()
    termux_candidates = (
        home / "storage" / "external-1" / "TruthBox",
        home / "storage" / "shared" / "TruthBox",
    )
    for candidate in termux_candidates:
        if candidate.parent.exists():
            return candidate

    return Path.cwd() / "reports"


@dataclass(slots=True)
class TransportConfig:
    """Low-level ELM327 link settings."""

    target: str = f"tcp://{DEFAULT_TCP_HOST}:{DEFAULT_TCP_PORT}"
    baudrate: int | None = 38400  # None triggers auto-baud probing on serial links
    connect_timeout: float = 4.0
    command_timeout: float = 5.0
    reset_timeout: float = 3.0
    search_timeout: float = 10.0
    protocol: str = "0"  # "0" = ATSP0 (automatic protocol detection)
    use_headers: bool = True  # ATH1 enables ECU IDs + raw ISO-TP PCI bytes
    allow_long_messages: bool = True  # ATAL (gracefully ignored if clone returns '?')
    elm_timeout_hex: str = "64"  # ATST 64 -> 100 * 4ms = 400ms ECU response timeout
    mock_profile: str = "clean"


@dataclass(slots=True)
class AppConfig:
    """Top-level Truth Box runtime settings."""

    transport: TransportConfig = field(default_factory=TransportConfig)
    report_dir: Path = field(default_factory=resolve_default_report_dir)
    web_host: str = DEFAULT_WEB_HOST
    web_port: int = DEFAULT_WEB_PORT
