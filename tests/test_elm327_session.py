"""Unit tests for ELM327Session initialization, mock vehicle profiles, and clone fallback recovery."""

from __future__ import annotations

import pytest

from truthbox.config import TransportConfig
from truthbox.transport import (
    ELM327Session,
    MockELM327Transport,
    SerialELM327Transport,
    TCPELM327Transport,
    create_transport,
)


def test_create_transport_uri_parsing() -> None:
    assert isinstance(create_transport(TransportConfig(target="mock")), MockELM327Transport)
    assert isinstance(create_transport(TransportConfig(target="mock://suspect")), MockELM327Transport)

    tcp = create_transport(TransportConfig(target="tcp://192.168.0.10:35000"))
    assert isinstance(tcp, TCPELM327Transport)
    assert tcp.host == "192.168.0.10"
    assert tcp.port == 35000

    tcp_short = create_transport(TransportConfig(target="127.0.0.1:40000"))
    assert isinstance(tcp_short, TCPELM327Transport)
    assert tcp_short.port == 40000

    ser = create_transport(TransportConfig(target="serial:///dev/ttyUSB0?baudrate=auto"))
    assert isinstance(ser, SerialELM327Transport)
    assert ser.port == "/dev/ttyUSB0"
    assert ser.active_baudrate is None

    ser_path = create_transport(TransportConfig(target="/dev/rfcomm0", baudrate=115200))
    assert isinstance(ser_path, SerialELM327Transport)
    assert ser_path.port == "/dev/rfcomm0"
    assert ser_path.active_baudrate == 115200


@pytest.mark.parametrize("profile", ["clean", "suspect", "fail"])
def test_mock_session_init_and_multiframe_queries(profile: str) -> None:
    cfg = TransportConfig(target=f"mock://{profile}")
    with ELM327Session.from_config(cfg) as session:
        assert session.info.ecu_connected is True
        assert session.info.headers_enabled is True
        assert session.info.allow_long_supported is True
        assert session.info.voltage is not None
        assert session.info.protocol_number == "A6"

        vin_resp = session.send_obd("0902")
        assert vin_resp.ok
        assert not vin_resp.fallback_used
        assert vin_resp.primary_payload is not None
        assert len(vin_resp.primary_payload[3:].decode("ascii")) == 17

        m06_resp = session.send_obd("06A3")
        assert m06_resp.ok
        assert not m06_resp.fallback_used
        assert m06_resp.primary_payload is not None
        assert len(m06_resp.primary_payload) == 19


def test_flaky_clone_handles_atal_rejection_ath0_recovery_and_raw_fallback() -> None:
    cfg = TransportConfig(target="mock://flaky_clone")
    with ELM327Session.from_config(cfg) as session:
        assert session.info.identifier == "ELM327 v2.1"
        assert session.info.allow_long_supported is False
        assert any("ATAL" in w for w in session.info.warnings)

        # 0902 drops last frame under ATH1, should auto-recover cleanly via ATH0 fallback!
        vin_resp = session.send_obd("0902")
        assert vin_resp.ok
        assert not vin_resp.fallback_used
        assert vin_resp.primary_payload is not None
        assert vin_resp.primary_payload[3:].decode("ascii") == "1FA6P8CF5H5209876"
        assert any("ATH0 fallback" in w for w in vin_resp.warnings)

        # 06A3 drops last frame under BOTH ATH1 and ATH0 -> must preserve raw hex & warn cleanly.
        m06_resp = session.send_obd("06A3")
        assert m06_resp.error is None
        assert m06_resp.fallback_used is True
        assert len(m06_resp.raw_hex_lines) == 2
        assert m06_resp.messages[0].iso_tp_complete is False
        assert any("ATH0 fallback retry" in w for w in m06_resp.warnings)
