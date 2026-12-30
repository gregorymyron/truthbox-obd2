"""pyserial transport for USB OTG (CH340/FTDI/CP2102) and Bluetooth RFCOMM ELM327 adapters."""

from __future__ import annotations

import time
from typing import Iterable

import serial

from truthbox.config import DEFAULT_BAUDRATES
from truthbox.transport.base import (
    ELM327ConnectionError,
    ELM327Error,
    ELM327TimeoutError,
    ELM327Transport,
)


class SerialELM327Transport(ELM327Transport):
    """Raw serial transport using pyserial with optional auto-baud probing."""

    def __init__(
        self,
        port: str,
        baudrate: int | None = 38400,
        connect_timeout: float = 3.0,
        probe_baudrates: Iterable[int] = DEFAULT_BAUDRATES,
    ) -> None:
        self.port = port
        self._requested_baudrate = baudrate
        self.active_baudrate: int | None = baudrate
        self.connect_timeout = connect_timeout
        self._probe_baudrates = tuple(probe_baudrates)
        self._serial: serial.Serial | None = None

    @property
    def description(self) -> str:
        baud = self.active_baudrate if self.active_baudrate is not None else "auto"
        return f"serial://{self.port}@{baud}"

    @property
    def is_open(self) -> bool:
        return self._serial is not None and bool(self._serial.is_open)

    def _open_port(self, baudrate: int) -> serial.Serial:
        try:
            ser = serial.Serial(
                port=self.port,
                baudrate=baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.1,  # Short read slice so deadline checks remain responsive
                write_timeout=self.connect_timeout,
                xonxoff=False,
                rtscts=False,
                dsrdtr=False,
            )
            ser.reset_input_buffer()
            ser.reset_output_buffer()
            return ser
        except serial.SerialException as exc:
            raise ELM327ConnectionError(
                f"Failed to open serial port {self.port} at {baudrate} baud: {exc}"
            ) from exc

    def _probe_baudrate(self) -> tuple[serial.Serial, int]:
        """Try common ELM327/STN baud rates using ATI until a valid '>' prompt responds."""
        last_error: Exception | None = None
        for candidate in self._probe_baudrates:
            ser: serial.Serial | None = None
            try:
                ser = self._open_port(candidate)
                self._serial = ser
                # Wake up adapter and ask for ID (non-destructive compared to ATZ).
                ser.write(b"\r")
                time.sleep(0.05)
                ser.reset_input_buffer()
                ser.write(b"ATI\r")
                raw = self.read_until_prompt(timeout=min(1.2, self.connect_timeout))
                text = raw.decode("ascii", errors="ignore").upper()
                if ">" in text or "ELM" in text or "STN" in text or "OBD" in text:
                    return ser, candidate
                ser.close()
            except (ELM327Error, serial.SerialException) as exc:
                last_error = exc
                if ser is not None:
                    try:
                        ser.close()
                    except serial.SerialException:
                        pass
            finally:
                if self._serial is ser and not (ser and ser.is_open):
                    self._serial = None

        raise ELM327ConnectionError(
            f"Auto-baud probe failed on {self.port} across {self._probe_baudrates}: {last_error}"
        )

    def open(self) -> None:
        if self.is_open:
            return
        if self._requested_baudrate is None:
            ser, detected = self._probe_baudrate()
            self._serial = ser
            self.active_baudrate = detected
        else:
            self._serial = self._open_port(self._requested_baudrate)
            self.active_baudrate = self._requested_baudrate

    def close(self) -> None:
        if self._serial is not None:
            try:
                if self._serial.is_open:
                    self._serial.close()
            except serial.SerialException:
                pass
            finally:
                self._serial = None

    def flush_input(self) -> None:
        if not self.is_open or self._serial is None:
            return
        try:
            self._serial.reset_input_buffer()
            while self._serial.in_waiting > 0:
                self._serial.read(self._serial.in_waiting)
        except serial.SerialException as exc:
            raise ELM327ConnectionError(f"Serial flush failed on {self.port}: {exc}") from exc

    def write_raw(self, data: bytes) -> None:
        if not self.is_open or self._serial is None:
            raise ELM327ConnectionError(f"Serial port {self.port} is not open")
        try:
            self._serial.write(data)
            self._serial.flush()
        except serial.SerialException as exc:
            raise ELM327ConnectionError(f"Serial write failed on {self.port}: {exc}") from exc

    def read_until_prompt(self, timeout: float) -> bytes:
        if not self.is_open or self._serial is None:
            raise ELM327ConnectionError(f"Serial port {self.port} is not open")

        buf = bytearray()
        deadline = time.monotonic() + timeout

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ELM327TimeoutError(
                    f"Timed out after {timeout:.2f}s waiting for '>' on {self.port}",
                    partial_raw=bytes(buf),
                )

            try:
                waiting = self._serial.in_waiting
                chunk = self._serial.read(waiting if waiting > 0 else 1)
            except serial.SerialException as exc:
                raise ELM327ConnectionError(
                    f"Serial read failed on {self.port}: {exc}"
                ) from exc

            if chunk:
                buf.extend(chunk)
                if self.PROMPT_BYTE in chunk:
                    return bytes(buf)
