#!/usr/bin/env python3
"""Verify the native card captures and compute the review contrast table.

QA-only. It reads the PNGs produced by
``python -m clipper.updater_ui --capture ...`` and checks the exact writer
contract: RGBA, expected dimensions per scale, real transparent corners, and a
non-flat image. It also recomputes WCAG contrast from the candidate's own token
constants so the review table cannot drift from the shipped colours.

The contrast findings do not fail the job by default; they are review input.
Use --strict-contrast when the design gate has decided the floors are hard.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import traceback
import zlib
from pathlib import Path

from clipper import updater_ui as ui

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MIN_UNIQUE_COLORS = 24


def _read_png(path: Path) -> tuple[int, int, bytes]:
    data = path.read_bytes()
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError(f"{path.name}: not a PNG")

    position = len(PNG_SIGNATURE)
    width = height = bit_depth = color_type = None
    idat = bytearray()
    while position + 12 <= len(data):
        length = struct.unpack(">I", data[position : position + 4])[0]
        tag = data[position + 4 : position + 8]
        chunk = data[position + 8 : position + 8 + length]
        expected_crc = struct.unpack(
            ">I", data[position + 8 + length : position + 12 + length]
        )[0]
        if (zlib.crc32(tag + chunk) & 0xFFFFFFFF) != expected_crc:
            raise ValueError(f"{path.name}: CRC mismatch in {tag!r}")
        if tag == b"IHDR":
            (
                width,
                height,
                bit_depth,
                color_type,
                compression,
                filtering,
                interlace,
            ) = struct.unpack(">IIBBBBB", chunk)
            if (bit_depth, color_type, compression, filtering, interlace) != (
                8,
                6,
                0,
                0,
                0,
            ):
                raise ValueError(
                    f"{path.name}: expected 8-bit RGBA/no-interlace, got "
                    f"depth={bit_depth} color={color_type} compression={compression} "
                    f"filter={filtering} interlace={interlace}"
                )
        elif tag == b"IDAT":
            idat.extend(chunk)
        elif tag == b"IEND":
            break
        position += 12 + length

    if width is None or height is None:
        raise ValueError(f"{path.name}: missing IHDR")
    raw = zlib.decompress(bytes(idat))
    stride = width * 4
    expected = height * (stride + 1)
    if len(raw) != expected:
        raise ValueError(
            f"{path.name}: decompressed size {len(raw)} != expected {expected}"
        )

    pixels = bytearray(height * stride)
    for row in range(height):
        source = row * (stride + 1)
        if raw[source] != 0:
            raise ValueError(
                f"{path.name}: row {row} uses PNG filter {raw[source]}; "
                "the shipped writer must emit filter 0"
            )
        pixels[row * stride : (row + 1) * stride] = raw[
            source + 1 : source + 1 + stride
        ]
    return width, height, bytes(pixels)


def _count_color(pixels: bytes, color: int) -> int:
    red = (color >> 16) & 0xFF
    green = (color >> 8) & 0xFF
    blue = color & 0xFF
    return sum(
        1
        for index in range(0, len(pixels), 4)
        if pixels[index] == red
        and pixels[index + 1] == green
        and pixels[index + 2] == blue
        and pixels[index + 3] == 255
    )


def _unique_colors(pixels: bytes) -> int:
    return len(
        {
            pixels[index] | (pixels[index + 1] << 8) | (pixels[index + 2] << 16)
            for index in range(0, len(pixels), 4)
        }
    )


def _luminance(rgb: int) -> float:
    channels = []
    for shift in (16, 8, 0):
        value = ((rgb >> shift) & 0xFF) / 255.0
        channels.append(
            value / 12.92
            if value <= 0.04045
            else ((value + 0.055) / 1.055) ** 2.4
        )
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast(foreground: int, background: int) -> float:
    first = _luminance(foreground)
    second = _luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def _hex(value: int) -> str:
    return f"#{value:06x}"


def _contrast_pairs() -> list[tuple[str, int, int, float]]:
    # Literal hover fills come from _draw_button; everything else is the
    # candidate's own token, so a token change changes this report.
    return [
        ("wordmark on card", ui.C_TEXT, ui.C_APP, 4.5),
        ("headline on card", ui.C_TEXT, ui.C_APP, 4.5),
        ("caption on card", ui.C_SECONDARY, ui.C_APP, 4.5),
        ("version on card", ui.C_MUTED, ui.C_APP, 4.5),
        ("unresolved headline on card", ui.C_DANGER, ui.C_APP, 4.5),
        ("primary label", ui.C_ON_ACCENT, ui.C_ACCENT, 4.5),
        ("primary label hover", ui.C_ON_ACCENT, ui.C_ACCENT_HOVER, 4.5),
        ("primary label pressed", ui.C_ON_ACCENT, ui.C_ACCENT_PRESSED, 4.5),
        ("secondary label", ui.C_TEXT, ui.C_SURFACE, 4.5),
        ("secondary label hover", ui.C_TEXT, ui.C_SURFACE_HOVER, 4.5),
        ("secondary label pressed", ui.C_TEXT, ui.C_INSET, 4.5),
        ("primary focus ring", ui.C_FOCUS_ON_ACCENT, ui.C_ACCENT, 3.0),
        ("secondary focus ring", ui.C_FOCUS_ON_SURFACE, ui.C_SURFACE, 3.0),
        ("progress bar on track", ui.C_ACCENT, ui.C_INSET, 3.0),
        ("secondary boundary", ui.C_CONTROL_BORDER, ui.C_SURFACE, 3.0),
    ]


def _contrast_report() -> dict:
    pairs = []
    below = []
    for role, foreground, background, floor in _contrast_pairs():
        ratio = round(_contrast(foreground, background), 2)
        item = {
            "role": role,
            "fg": _hex(foreground),
            "bg": _hex(background),
            "ratio": ratio,
            "floor": floor,
            "passes": ratio >= floor,
        }
        pairs.append(item)
        if ratio < floor:
            below.append(item)
    return {
        "status": "pass" if not below else "findings",
        "pairs": pairs,
        "below_floor": below,
    }


def _parse_scales(value: str) -> list[float]:
    scales = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        scale = float(part)
        if scale <= 0:
            raise argparse.ArgumentTypeError("scales must be positive")
        scales.append(scale)
    if not scales:
        raise argparse.ArgumentTypeError("at least one scale is required")
    return scales


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", required=True, help="capture directory")
    parser.add_argument("--scales", default="1.0,1.5")
    parser.add_argument("--version", default="0.9.13")
    parser.add_argument("--out", default="")
    parser.add_argument("--strict-contrast", action="store_true")
    args = parser.parse_args(argv)

    out = Path(args.out) if args.out else Path(args.dir) / "capture-verification.json"
    report: dict = {
        "status": "starting",
        "version": args.version,
        "scales": [],
        "captures": [],
        "expected_count": None,
        "contrast": {},
        "warnings": [],
        "error": None,
    }

    try:
        scales = _parse_scales(args.scales)
        report["scales"] = scales
        folder = Path(args.dir).resolve()
        if not folder.is_dir():
            raise FileNotFoundError(f"capture directory not found: {folder}")

        scenarios = ui.capture_scenarios(args.version)
        expected = {
            f"{name}@{int(round(scale * 100))}.png": (name, scale)
            for scale in scales
            for name in scenarios
        }
        report["expected_count"] = len(expected)
        actual = {path.name for path in folder.glob("*.png")}
        missing = sorted(set(expected) - actual)
        extra = sorted(actual - set(expected))
        if missing:
            raise AssertionError(f"missing captures: {missing}")
        if extra:
            report["warnings"].append(f"unexpected PNG files ignored: {extra}")

        for filename, (state, scale) in sorted(expected.items()):
            path = folder / filename
            width, height, pixels = _read_png(path)
            wanted_width, wanted_height = ui.card_size(scale)
            if (width, height) != (wanted_width, wanted_height):
                raise AssertionError(
                    f"{filename}: {width}x{height} != {wanted_width}x{wanted_height}"
                )
            alpha = pixels[3::4]
            transparent = sum(1 for value in alpha if value == 0)
            opaque = sum(1 for value in alpha if value == 255)
            if transparent == 0:
                raise AssertionError(f"{filename}: no transparent corner pixels")
            if opaque == 0:
                raise AssertionError(f"{filename}: no opaque pixels")
            centre = (height // 2 * width + width // 2) * 4
            if pixels[centre + 3] != 255:
                raise AssertionError(f"{filename}: centre alpha is not opaque")
            unique = _unique_colors(pixels)
            if unique < MIN_UNIQUE_COLORS:
                raise AssertionError(
                    f"{filename}: only {unique} unique colours; capture looks flat"
                )
            app_pixels = _count_color(pixels, ui.C_APP)
            accent_pixels = _count_color(pixels, ui.C_ACCENT)
            # The card fill and the accent fill are structural, not decoration:
            # if GDI brushes silently fail, text/border still render over black.
            if app_pixels < (width * height) // 12:
                raise AssertionError(
                    f"{filename}: card fill colour {ui.C_APP:#08x} is missing "
                    f"({app_pixels} opaque pixels); fills likely failed"
                )
            if state in {
                "working-determinate",
                "working-indeterminate",
                "failure-safe",
                "failure-restored",
            } and accent_pixels < 200:
                raise AssertionError(
                    f"{filename}: accent fill {ui.C_ACCENT:#08x} is missing "
                    f"({accent_pixels} opaque pixels)"
                )
            report["captures"].append(
                {
                    "file": filename,
                    "state": state,
                    "scale": scale,
                    "width": width,
                    "height": height,
                    "transparent_pixels": transparent,
                    "opaque_pixels": opaque,
                    "unique_colors": unique,
                    "app_fill_pixels": app_pixels,
                    "accent_fill_pixels": accent_pixels,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )

        report["contrast"] = _contrast_report()
        report["status"] = "ok"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(
            f"verified {len(report['captures'])} captures at "
            f"{', '.join(str(scale) for scale in scales)}; "
            f"contrast {report['contrast']['status']}"
        )
        if args.strict_contrast and report["contrast"]["below_floor"]:
            return 2
        return 0
    except Exception:
        report["status"] = "error"
        report["error"] = traceback.format_exc()
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        finally:
            print(report["error"], file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
