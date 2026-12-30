"""Raw TCP socket transport for Wi-Fi ELM327 adapters and Termux USB-to-TCP bridges."""

from __future__ import annotations

import select
import socket
import time

from truthbox.config import DEFAULT_TCP_HOST, DEFAULT_TCP_PORT
from truthbox.transport.base import (
    ELM327ConnectionError,
    ELM327TimeoutError,
    ELM327Transport,
)


class TCPELM327Transport(ELM327Transport):
    """Low-latency TCP client for Wi-Fi ELM327 dongles (default 192.168.0.10:35000)."""

    def __init__(
        self,
        host: str = DEFAULT_TCP_HOST,
        port: int = DEFAULT_TCP_PORT,
        connect_timeout: float = 4.0,
    ) -> None:
        self.host = host
        self.port = port
        self.connect_timeout = connect_timeout
        self._sock: socket.socket | None = None

    @property
    def description(self) -> str:
        return f"tcp://{self.host}:{self.port}"

    @property
    def is_open(self) -> bool:
        return self._sock is not None

    def open(self) -> None:
        if self._sock is not None:
            return
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.connect_timeout)
            # Disable Nagle's algorithm so 4-byte OBD commands leave immediately.
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            self._sock = sock
        except OSError as exc:
            raise ELM327ConnectionError(
                f"Failed to connect to Wi-Fi ELM327 at {self.host}:{self.port}: {exc}"
            ) from exc

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            finally:
                self._sock = None

    def flush_input(self) -> None:
        if self._sock is None:
            return
        try:
            while True:
                readable, _, _ = select.select([self._sock], [], [], 0.0)
                if not readable:
                    break
                data = self._sock.recv(4096)
                if not data:
                    self.close()
                    raise ELM327ConnectionError(
                        f"Remote ELM327 closed TCP connection ({self.description})"
                    )
        except OSError as exc:
            raise ELM327ConnectionError(f"TCP flush failed ({self.description}): {exc}") from exc

    def write_raw(self, data: bytes) -> None:
        if self._sock is None:
            raise ELM327ConnectionError(f"TCP socket is not open ({self.description})")
        try:
            self._sock.settimeout(self.connect_timeout)
            self._sock.sendall(data)
        except OSError as exc:
            raise ELM327ConnectionError(f"TCP write failed ({self.description}): {exc}") from exc

    def read_until_prompt(self, timeout: float) -> bytes:
        if self._sock is None:
            raise ELM327ConnectionError(f"TCP socket is not open ({self.description})")

        buf = bytearray()
        deadline = time.monotonic() + timeout

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ELM327TimeoutError(
                    f"Timed out after {timeout:.2f}s waiting for '>' on {self.description}",
                    partial_raw=bytes(buf),
                )

            try:
                self._sock.settimeout(min(remaining, 0.25))
                chunk = self._sock.recv(4096)
            except socket.timeout:
                continue
            except OSError as exc:
                raise ELM327ConnectionError(
                    f"TCP read failed ({self.description}): {exc}"
                ) from exc

            if not chunk:
                self.close()
                raise ELM327ConnectionError(
                    f"Remote ELM327 closed TCP connection while awaiting '>' ({self.description})"
                )

            buf.extend(chunk)
            if self.PROMPT_BYTE in chunk:
                return bytes(buf)
