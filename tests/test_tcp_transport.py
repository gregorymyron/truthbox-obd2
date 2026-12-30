"""Integration test exercising TCPELM327Transport over a real loopback TCP socket."""

from __future__ import annotations

import socket
import threading

from truthbox.config import TransportConfig
from truthbox.transport import ELM327Session, MockELM327Transport


def test_tcp_transport_loopback_elm327_exchange() -> None:
    """Spin up a lightweight TCP server backed by MockELM327Transport and connect over TCP."""
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_sock.bind(("127.0.0.1", 0))
    host, port = server_sock.getsockname()
    server_sock.listen(1)

    stop_event = threading.Event()

    def _serve_once() -> None:
        mock = MockELM327Transport(profile="suspect", latency_ms=0.0)
        mock.open()
        try:
            server_sock.settimeout(3.0)
            conn, _ = server_sock.accept()
            with conn:
                conn.settimeout(2.0)
                buf = bytearray()
                while not stop_event.is_set():
                    try:
                        chunk = conn.recv(1024)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    buf.extend(chunk)
                    while b"\r" in buf:
                        idx = buf.index(b"\r")
                        cmd_bytes = bytes(buf[: idx + 1])
                        del buf[: idx + 1]
                        mock.write_raw(cmd_bytes)
                        reply = mock.read_until_prompt(timeout=1.0)
                        conn.sendall(reply)
        finally:
            mock.close()
            server_sock.close()

    thread = threading.Thread(target=_serve_once, daemon=True)
    thread.start()

    try:
        cfg = TransportConfig(target=f"tcp://{host}:{port}", connect_timeout=2.0)
        with ELM327Session.from_config(cfg) as session:
            assert session.info.ecu_connected is True
            assert session.info.voltage == 13.8

            # Verify suspect profile permanent DTC P0420 (4A 01 04 20) over real TCP sockets.
            perm = session.send_obd("0A")
            assert perm.ok
            assert perm.primary_payload == bytes.fromhex("4A 01 04 20")

            # Verify multi-frame Mode 09 VIN over real TCP sockets.
            vin = session.send_obd("0902")
            assert vin.ok
            assert vin.primary_payload is not None
            assert vin.primary_payload[3:].decode("ascii") == "JT2BG22K8W0123456"
    finally:
        stop_event.set()
        thread.join(timeout=2.0)
