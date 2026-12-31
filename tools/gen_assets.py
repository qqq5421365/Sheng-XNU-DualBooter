#!/usr/bin/env python3
"""Generate the embedded text sprites and RGB565 palette/RLE icons.

The generated header is checked in; building the selector does not need Pillow.
Regenerate only when changing labels/layout/fonts/icons:

    python3 tools/gen_assets.py

Requires Pillow and a Chinese UI font.  Microsoft YaHei is used when present
(Windows builds), otherwise Source Han Sans (macOS path).
"""
from __future__ import annotations

from pathlib import Path
import struct
from typing import Iterable

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "firmware" / "selector" / "selector_assets.h"

# (path, face index) per weight; first existing path wins.
FONT_CANDIDATES = {
    "bold": [
        (Path("C:/Windows/Fonts/msyhbd.ttc"), 0),
        (Path("/Users/apple/Library/Fonts/SourceHanSans.ttc"), 32),
    ],
    "medium": [
        (Path("C:/Windows/Fonts/msyh.ttc"), 0),
        (Path("/Users/apple/Library/Fonts/SourceHanSans.ttc"), 27),
    ],
    "regular": [
        (Path("C:/Windows/Fonts/msyh.ttc"), 0),
        (Path("/Users/apple/Library/Fonts/SourceHanSans.ttc"), 17),
    ],
}

# (C macro prefix, label, font size, weight)
SPRITES = [
    ("BOOT_MENU", "B O O T   M E N U", 30, "bold"),
    ("TITLE", "选择启动系统", 100, "bold"),
    ("SUBTITLE", "按音量键可取消自动启动", 34, "regular"),
    ("HYPEROS_NAME", "HyperOS", 62, "bold"),
    ("MACOS_NAME", "macOS", 62, "bold"),
    ("RECOVERY_NAME", "Recovery", 62, "bold"),
    ("HYPEROS_SUB", "Android 17 · 原厂系统", 29, "regular"),
    ("MACOS_SUB", "UniXNU 27.3", 29, "regular"),
    ("RECOVERY_SUB", "TWRP · 维护模式", 29, "regular"),
    ("NOW_PILL", "将启动", 25, "bold"),
    ("DIGIT_0", "0", 40, "bold"),
    ("DIGIT_1", "1", 40, "bold"),
    ("DIGIT_2", "2", 40, "bold"),
    ("DIGIT_3", "3", 40, "bold"),
    ("DIGIT_4", "4", 40, "bold"),
    ("DIGIT_5", "5", 40, "bold"),
    ("CD_SECONDS", "秒后自动启动", 38, "medium"),
    ("CD_HINT", "· 音量键可停留", 31, "regular"),
    ("FOOTER_VOL", "VOL +/-", 32, "bold"),
    ("FOOTER_SWITCH", "切换", 34, "regular"),
    ("FOOTER_POWER", "POWER", 32, "bold"),
    ("FOOTER_CONFIRM", "确认", 34, "regular"),
    ("BRAND", "U N I X N U   ·   S H E N G   D U A L B O O T   S E L E C T O R", 22, "regular"),
    ("BOOTING", "正在启动...", 46, "bold"),
]

ICONS = [
    ("HYPEROS", ROOT / "icons" / "hyperos.png", None),
    ("UNIXNU", ROOT / "icons" / "unixnu.png", None),
    ("RECOVERY", ROOT / "icons" / "recovery.png", 192),
]
ICON_SIZE = 256


def load_font(size: int, weight: str) -> ImageFont.FreeTypeFont:
    for path, index in FONT_CANDIDATES[weight]:
        if path.exists():
            return ImageFont.truetype(str(path), size=size, index=index)
    raise SystemExit(f"No UI font found for weight {weight}")


def render_sprite(text: str, size: int, weight: str) -> tuple[int, int, list[int]]:
    font = load_font(size, weight)
    probe = Image.new("L", (8, 8), 0)
    draw = ImageDraw.Draw(probe)
    bbox = draw.textbbox((0, 0), text, font=font)
    pad = 3
    width = bbox[2] - bbox[0] + pad * 2
    height = bbox[3] - bbox[1] + pad * 2
    image = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(image)
    draw.text((pad - bbox[0], pad - bbox[1]), text, font=font, fill=255)
    pixels = image.load()
    levels: list[int] = []
    for y in range(height):
        for x in range(width):
            a = pixels[x, y]
            boosted = min(255, int((a / 255.0) ** 0.78 * 255.0))
            levels.append((boosted * 3 + 127) // 255)
    return width, height, levels


def rle_encode(levels: Iterable[int]) -> bytes:
    """2bpp text RLE token: bits7..6 alpha, bits5..0 run length - 1."""
    out = bytearray()
    run_value = -1
    run_len = 0
    for value in levels:
        if value == run_value and run_len < 64:
            run_len += 1
            continue
        if run_len:
            out.append((run_value << 6) | (run_len - 1))
        run_value = value
        run_len = 1
    if run_len:
        out.append((run_value << 6) | (run_len - 1))
    return bytes(out)


def packbits_encode(data: bytes) -> bytes:
    """Byte PackBits: 0x00..0x7f literal (len+1), 0x80..0xff repeat (len+1)."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        run = 1
        while i + run < n and data[i + run] == data[i] and run < 128:
            run += 1
        if run >= 3:
            out.append(0x80 | (run - 1))
            out.append(data[i])
            i += run
            continue
        start = i
        i += 1
        while i < n and i - start < 128:
            if i + 2 < n and data[i] == data[i + 1] == data[i + 2]:
                break
            i += 1
        literal = data[start:i]
        out.append(len(literal) - 1)
        out.extend(literal)
    return bytes(out)


def packbits_decode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        ctrl = data[i]
        i += 1
        if ctrl & 0x80:
            count = (ctrl & 0x7F) + 1
            out.extend(data[i : i + 1] * count)
            i += 1
        else:
            count = ctrl + 1
            out.extend(data[i : i + count])
            i += count
    return bytes(out)


def encode_icon(path: Path, max_colors: int | None = None) -> tuple[list[int], bytes]:
    if not path.exists():
        raise SystemExit(f"icon not found: {path}")
    image = Image.open(path).convert("RGB")
    if image.size != (ICON_SIZE, ICON_SIZE):
        raise SystemExit(f"icon {path} must be {ICON_SIZE}x{ICON_SIZE}, got {image.size}")
    if max_colors is not None:
        image = image.quantize(
            colors=max_colors,
            method=Image.Quantize.MEDIANCUT,
            dither=Image.Dither.NONE,
        ).convert("RGB")
    palette: list[int] = []
    lookup: dict[int, int] = {}
    indices = bytearray()
    px = image.load()
    for y in range(ICON_SIZE):
        for x in range(ICON_SIZE):
            r, g, b = px[x, y]
            rgb565 = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
            idx = lookup.get(rgb565)
            if idx is None:
                idx = len(palette)
                if idx > 255:
                    raise SystemExit(f"icon {path} needs more than 256 RGB565 colors")
                lookup[rgb565] = idx
                palette.append(rgb565)
            indices.append(idx)
    packed = packbits_encode(bytes(indices))
    if packbits_decode(packed) != bytes(indices):
        raise SystemExit(f"internal PackBits round-trip failed for {path}")
    return palette, packed


def fmt_bytes(data: bytes) -> str:
    lines = []
    for i in range(0, len(data), 16):
        chunk = data[i : i + 16]
        lines.append("\t.byte\t" + ", ".join(f"0x{b:02x}" for b in chunk))
    return "\n".join(lines)


def main() -> None:
    blob = bytearray()
    sprite_info = []
    for macro, text, size, weight in SPRITES:
        width, height, levels = render_sprite(text, size, weight)
        encoded = rle_encode(levels)
        offset = len(blob)
        blob.extend(encoded)
        sprite_info.append((macro, width, height, offset, len(encoded)))
        print(f"{macro:12s} {width:4d}x{height:<3d} raw={width * height:6d} rle={len(encoded):5d}")

    icon_info = []
    for macro, path, max_colors in ICONS:
        palette, packed = encode_icon(path, max_colors)
        pal_off = len(blob)
        blob.extend(b"".join(struct.pack("<H", v) for v in palette))
        data_off = len(blob)
        blob.extend(packed)
        icon_info.append((macro, len(palette), pal_off, data_off, len(packed)))
        print(
            f"icon {macro:8s} {ICON_SIZE}x{ICON_SIZE} palette={len(palette):3d} "
            f"packbits={len(packed):5d} ({path.name})"
        )

    while len(blob) % 4:
        blob.append(0)

    h = []
    h.append("/* SPDX-License-Identifier: BSD-2-Clause-Patent */")
    h.append("/* Generated by tools/gen_assets.py from a UI font + icons. Do not edit. */")
    h.append("#ifndef UNXNU_SELECTOR_ASSETS_H")
    h.append("#define UNXNU_SELECTOR_ASSETS_H")
    h.append("")
    h.append("#define UNXNU_ASSET_BLOB_SIZE %du" % len(blob))
    for macro, width, height, offset, length in sprite_info:
        h.append("#define UNXNU_SPR_%s_OFF %du" % (macro, offset))
        h.append("#define UNXNU_SPR_%s_LEN %du" % (macro, length))
        h.append("#define UNXNU_SPR_%s_W %d" % (macro, width))
        h.append("#define UNXNU_SPR_%s_H %d" % (macro, height))
    for macro, pal_count, pal_off, data_off, data_len in icon_info:
        h.append("#define UNXNU_ICON_%s_W %d" % (macro, ICON_SIZE))
        h.append("#define UNXNU_ICON_%s_H %d" % (macro, ICON_SIZE))
        h.append("#define UNXNU_ICON_%s_PAL_OFF %du" % (macro, pal_off))
        h.append("#define UNXNU_ICON_%s_PAL_COUNT %du" % (macro, pal_count))
        h.append("#define UNXNU_ICON_%s_DATA_OFF %du" % (macro, data_off))
        h.append("#define UNXNU_ICON_%s_DATA_LEN %du" % (macro, data_len))
    h.append("")
    h.append("/*")
    h.append(" * Emitted directly into .text so the flat selector needs no linker and no")
    h.append(" * absolute relocations.")
    h.append(" * Text: 2bpp RLE token, bits 7..6 alpha (0..3), bits 5..0 run-1 (1..64).")
    h.append(" * Icon: RGB565 palette (little-endian u16) + byte PackBits indices.")
    h.append(" */")
    h.append("__asm__(")
    h.append('".section .text,\\"ax\\",%progbits\\n"')
    h.append('".balign 16\\n"')
    h.append('"unxnu_asset_blob:\\n"')
    for line in fmt_bytes(bytes(blob)).splitlines():
        escaped = line.replace('"', '\\"')
        h.append(f'"{escaped}\\n"')
    h.append('".balign 4\\n"')
    h.append('".previous\\n"')
    h.append(");")
    h.append("extern const unsigned char unxnu_asset_blob[];")
    h.append("")
    h.append("#endif")
    OUT.write_text("\n".join(h) + "\n", encoding="utf-8")
    print(f"wrote {OUT}: blob={len(blob)} bytes")


if __name__ == "__main__":
    main()
