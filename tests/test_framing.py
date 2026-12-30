"""Unit tests for ELM327 framing, ISO-TP CAN reassembly, and graceful fallback behavior."""

from __future__ import annotations

from truthbox.transport.framing import parse_at_response, parse_obd_response


def test_parse_at_response_strips_echo_and_detects_question_mark() -> None:
    resp = parse_at_response("ATAL", "ATAL\r?\r\r")
    assert resp.error == "?"
    assert not resp.ok
    assert resp.lines == []


def test_parse_can_11bit_single_frame() -> None:
    raw = "SEARCHING...\r7E8 06 41 00 BE 3F A8 13\r\r"
    resp = parse_obd_response("0100", raw)
    assert resp.ok
    assert resp.status_messages == ["SEARCHING..."]
    assert not resp.fallback_used
    assert len(resp.messages) == 1
    msg = resp.messages[0]
    assert msg.ecu_id == "7E8"
    assert msg.iso_tp_complete is True
    assert msg.payload == bytes.fromhex("41 00 BE 3F A8 13")


def test_parse_can_11bit_multiframe_vin_reassembly() -> None:
    raw = (
        "7E8 10 14 49 02 01 31 48 47\r"
        "7E8 21 43 4D 38 32 36 33 33\r"
        "7E8 22 41 30 30 34 33 35 32\r"
    )
    resp = parse_obd_response("0902", raw)
    assert resp.ok
    assert not resp.fallback_used
    assert len(resp.messages) == 1
    msg = resp.messages[0]
    assert msg.ecu_id == "7E8"
    assert msg.iso_tp_complete is True
    assert msg.expected_length == 20
    assert msg.payload[:3] == b"\x49\x02\x01"
    assert msg.payload[3:].decode("ascii") == "1HGCM82633A004352"


def test_parse_can_29bit_headers_and_interleaved_multi_ecu() -> None:
    raw = (
        "18DAF110 10 0A 46 21 80 0A 00 12\r"
        "18DAF118 02 46 00\r"
        "18DAF110 21 00 00 00 64 00 00 00\r"
    )
    resp = parse_obd_response("0621", raw)
    assert resp.ok
    assert not resp.fallback_used
    assert len(resp.messages) == 2
    assert resp.messages[0].ecu_id == "18DAF110"
    assert resp.messages[0].payload == bytes.fromhex("46 21 80 0A 00 12 00 00 00 64")
    assert resp.messages[1].ecu_id == "18DAF118"
    assert resp.messages[1].payload == bytes.fromhex("46 00")


def test_parse_out_of_order_isotp_consecutive_frames() -> None:
    raw = (
        "7E8 10 14 49 02 01 31 48 47\r"
        "7E8 22 41 30 30 34 33 35 32\r"
        "7E8 21 43 4D 38 32 36 33 33\r"
    )
    resp = parse_obd_response("0902", raw)
    assert resp.ok
    assert not resp.fallback_used
    assert resp.messages[0].payload[3:].decode("ascii") == "1HGCM82633A004352"
    assert any("reordered" in w.lower() for w in resp.warnings)


def test_parse_truncated_isotp_falls_back_gracefully_with_raw_hex() -> None:
    raw = (
        "7E8 10 14 49 02 01 31 48 47\r"
        "7E8 21 43 4D 38 32 36 33 33\r"
    )
    resp = parse_obd_response("0902", raw)
    assert resp.error is None
    assert resp.fallback_used is True
    assert len(resp.messages) == 1
    msg = resp.messages[0]
    assert msg.iso_tp_complete is False
    assert msg.expected_length == 20
    assert len(msg.payload) == 13
    assert len(resp.raw_hex_lines) == 2
    assert any("incomplete" in w.lower() for w in resp.warnings)


def test_parse_ath0_indexed_multiline_and_unspaced_can() -> None:
    raw_ath0 = (
        "014\r"
        "0: 49 02 01 31 48 47\r"
        "1: 43 4D 38 32 36 33 33\r"
        "2: 41 30 30 34 33 35 32\r"
    )
    resp_ath0 = parse_obd_response("0902", raw_ath0)
    assert resp_ath0.ok
    assert not resp_ath0.fallback_used
    assert resp_ath0.messages[0].payload[3:].decode("ascii") == "1HGCM82633A004352"

    # Unspaced 11-bit CAN frame (when a clone ignores ATS1)
    resp_unspaced = parse_obd_response("0131", "7E80441313778\r")
    assert resp_unspaced.ok
    assert resp_unspaced.messages[0].ecu_id == "7E8"
    assert resp_unspaced.messages[0].payload == bytes.fromhex("41 31 37 78")


def test_parse_legacy_j1850_header_stripping_and_no_data() -> None:
    legacy = parse_obd_response("0100", "48 6B 10 41 00 BE 3F A8 13 C4\r")
    assert legacy.ok
    assert legacy.messages[0].ecu_id == "486B10"
    assert legacy.messages[0].payload == bytes.fromhex("41 00 BE 3F A8 13")

    no_data = parse_obd_response("0906", "NO DATA\r")
    assert no_data.is_no_data
    assert not no_data.ok
    assert no_data.messages == []
