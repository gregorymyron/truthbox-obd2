"""Truth Box local Flask web UI package."""

from truthbox.web.app import create_app, detect_serial_ports

__all__ = ["create_app", "detect_serial_ports"]
