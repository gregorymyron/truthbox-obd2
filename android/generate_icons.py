#!/usr/bin/env python3
"""Generate crisp OBD-II Truth Box PNG launcher icons for Android mipmap densities (pure stdlib)."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path


def _write_png(path: Path, width: int, height: int, rgba: bytearray) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        raw.extend(rgba[y * stride : (y + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def _render_icon(size: int) -> bytearray:
    buf = bytearray(size * size * 4)
    rad = size * 0.22
    pad = size * 0.06

    def set_px(x: int, y: int, r: int, g: int, b: int, a: int = 255) -> None:
        if 0 <= x < size and 0 <= y < size:
            idx = (y * size + x) * 4
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b
            buf[idx + 3] = a

    for y in range(size):
        ny = y / float(size)
        for x in range(size):
            nx = x / float(size)
            # Rounded-square SDF
            cx = max(pad + rad, min(size - pad - rad, x + 0.5))
            cy = max(pad + rad, min(size - pad - rad, y + 0.5))
            dist = math.hypot(x + 0.5 - cx, y + 0.5 - cy)
            if dist > rad:
                continue

            # Subtle dark navy gradient background
            bg_r = int(10 + 12 * (1.0 - ny))
            bg_g = int(16 + 18 * (1.0 - ny))
            bg_b = int(28 + 26 * (1.0 - ny))
            r, g, b = bg_r, bg_g, bg_b

            # Outer glowing cyan border ring
            if rad - dist < max(2.0, size * 0.032):
                r, g, b = 56, 189, 248

            # Stylized OBD-II J1962 trapezoidal connector outline (centered upper-mid)
            # Top edge y=0.28..0.62, wider on top (0.18..0.82), narrower on bottom (0.24..0.76)
            if 0.27 <= ny <= 0.63:
                t = (ny - 0.27) / 0.36
                left = 0.17 + 0.06 * t
                right = 0.83 - 0.06 * t
                border = 0.042
                if left <= nx <= right:
                    in_frame = (
                        ny <= 0.27 + border
                        or ny >= 0.63 - border
                        or nx <= left + border
                        or nx >= right - border
                    )
                    if in_frame:
                        r, g, b = 56, 189, 248
                    else:
                        # Connector inner dark recess
                        r, g, b = 6, 10, 18
                        # Center divider notch at top/bottom
                        if 0.47 <= nx <= 0.53 and (ny <= 0.36 or ny >= 0.55):
                            r, g, b = 38, 125, 175
                        # Two rows of 8 glowing pins
                        for row_y in (0.39, 0.51):
                            if abs(ny - row_y) <= 0.026:
                                for col in range(8):
                                    px_c = 0.255 + col * 0.07
                                    if abs(nx - px_c) <= 0.017:
                                        r, g, b = 224, 242, 254

            # Bottom emerald status bar ("TRUTH" diagnostic pulse)
            if 0.72 <= ny <= 0.80 and 0.22 <= nx <= 0.78:
                r, g, b = 34, 197, 94

            set_px(x, y, r, g, b, 255)

    return buf


def main() -> None:
    res_dir = Path(__file__).resolve().parent / "res"
    densities = {
        "mipmap-mdpi": 48,
        "mipmap-hdpi": 72,
        "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144,
    }
    for folder, px in densities.items():
        _write_png(res_dir / folder / "ic_launcher.png", px, px, _render_icon(px))
    print("Generated Truth Box launcher icons cleanly.")


if __name__ == "__main__":
    main()
