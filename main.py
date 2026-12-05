#!/usr/bin/env python3
"""Funniest Screenshot On Your Phone - make.fun entry (program/v1).

Reads the real, unedited phone screenshot shipped in this repository as
``screenshot.png`` (preferred) or ``screenshot.jpg`` and writes it to
``/output/entry.png`` (or ``$MAKEFUN_OUTPUT_DIR/entry.png``) inside the
gate: a whole PNG or JPEG, at most 1 MiB and at most 1024 x 1024 pixels.

The screenshot itself is NOT generated, staged or edited by this program:
it is copied from the file exactly as captured on the phone. The only
transformation is a purely technical downscale (nearest neighbour, aspect
preserving) applied when the source is a PNG larger than the gate, because
the gate itself caps the output at 1024 x 1024. No pixels are added,
captioned or rearranged; no text is drawn on the image.

Stdlib only: no PIL, no network, deterministic output.
"""

import os
import struct
import sys
import zlib

MAX_DIM = 1024
MAX_BYTES = 1_048_576
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"

HERE = os.path.dirname(os.path.abspath(__file__))


def fail(message):
    print("ERROR: " + message, file=sys.stderr)
    sys.exit(1)


def output_path():
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"
    os.makedirs(out_dir, exist_ok=True)
    return os.path.join(out_dir, "entry.png")


def find_source():
    """Return the path of the shipped real screenshot, or fail loudly."""
    for name in ("screenshot.png", "screenshot.jpg", "screenshot.jpeg"):
        path = os.path.join(HERE, name)
        if os.path.isfile(path):
            return path
    fail(
        "BLOCKED: no real screenshot in this repository. "
        "Place the funniest REAL screenshot from the phone in this "
        "directory as screenshot.png (preferred) or screenshot.jpg, "
        "unedited and unstaged, then re-run."
    )


# ---------------------------------------------------------------- PNG codec
# Minimal stdlib PNG decoder/encoder: 8-bit depth, colour types 0, 2, 3, 4, 6.

def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png(data):
    if data[:8] != PNG_MAGIC:
        fail("screenshot.png is not a PNG file")
    pos = 8
    width = height = None
    bit_depth = color_type = None
    palette = None
    trns = None
    idat = b""
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        if ctype == b"IHDR":
            width, height, bit_depth, color_type = struct.unpack(">IIBB", chunk[:10])
            if bit_depth != 8:
                fail("PNG bit depth %d unsupported (need 8-bit)" % bit_depth)
            if color_type not in (0, 2, 3, 4, 6):
                fail("PNG colour type %d unsupported" % color_type)
        elif ctype == b"PLTE":
            palette = [tuple(chunk[i:i + 3]) for i in range(0, len(chunk), 3)]
        elif ctype == b"tRNS":
            trns = chunk
        elif ctype == b"IDAT":
            idat += chunk
        elif ctype == b"IEND":
            break
        pos += 12 + length
    if width is None:
        fail("PNG has no IHDR chunk")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    raw = zlib.decompress(idat)
    stride = width * channels
    pixels = bytearray(width * height * channels)
    prev = bytearray(stride)
    p = 0
    for y in range(height):
        ftype = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        if ftype == 1:  # Sub
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((a + prev[i]) // 2)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                line[i] = (line[i] + _paeth(a, b, c)) & 0xFF
        elif ftype != 0:
            fail("unsupported PNG filter type %d" % ftype)
        pixels[y * stride:(y + 1) * stride] = line
        prev = line
    # Normalise to RGB or RGBA tuples per pixel.
    out = []
    if color_type == 2:
        out = [tuple(pixels[i:i + 3]) for i in range(0, len(pixels), 3)]
    elif color_type == 6:
        out = [tuple(pixels[i:i + 4]) for i in range(0, len(pixels), 4)]
    elif color_type == 0:
        out = [(g, g, g) for g in pixels]
    elif color_type == 4:
        out = [(pixels[i], pixels[i], pixels[i], pixels[i + 1])
               for i in range(0, len(pixels), 2)]
    elif color_type == 3:
        if palette is None:
            fail("palette PNG has no PLTE chunk")
        out = [palette[idx] for idx in pixels]
    return width, height, out


def encode_png(width, height, pixels, with_alpha):
    channels = 4 if with_alpha else 3
    stride = width * channels
    # Flatten pixel tuples into one byte string, then emit scanlines.
    body = bytearray()
    for px in pixels:
        body.extend(px[:channels])
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(body[y * stride:(y + 1) * stride])

    def chunk(ctype, data):
        c = ctype + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6 if with_alpha else 2, 0, 0, 0)
    return PNG_MAGIC + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")


def downscale(width, height, pixels, new_w, new_h):
    """Nearest-neighbour downscale, aspect preserving, deterministic."""
    channels = len(pixels[0])
    out = []
    for y in range(new_h):
        sy = min(height - 1, y * height // new_h)
        for x in range(new_w):
            sx = min(width - 1, x * width // new_w)
            out.append(pixels[sy * width + sx])
    return new_w, new_h, out


def fit_dimensions(width, height):
    if width <= MAX_DIM and height <= MAX_DIM:
        return width, height
    scale = min(MAX_DIM / width, MAX_DIM / height)
    return max(1, int(width * scale)), max(1, int(height * scale))


# ---------------------------------------------------------------- JPEG probe

def jpeg_dimensions(data):
    if data[:3] != JPEG_MAGIC:
        return None
    pos = 2
    while pos + 9 < len(data):
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            (length,) = struct.unpack(">H", data[pos + 2:pos + 4])
            h, w = struct.unpack(">HH", data[pos + 5:pos + 9])
            return w, h
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        (length,) = struct.unpack(">H", data[pos + 2:pos + 4])
        pos += 2 + length
    return None


# ---------------------------------------------------------------- main

def main():
    src = find_source()
    with open(src, "rb") as fh:
        data = fh.read()
    out = output_path()

    if data[:8] == PNG_MAGIC:
        width, height, pixels = decode_png(data)
        with_alpha = len(pixels[0]) == 4
        new_w, new_h = fit_dimensions(width, height)
        if (new_w, new_h) != (width, height):
            width, height, pixels = downscale(width, height, pixels, new_w, new_h)
        encoded = encode_png(width, height, pixels, with_alpha)
        # If the re-encoded PNG still busts the 1 MiB cap, shrink stepwise.
        while len(encoded) > MAX_BYTES and width > 256 and height > 256:
            width, height, pixels = downscale(width, height, pixels,
                                              max(1, width * 3 // 4),
                                              max(1, height * 3 // 4))
            encoded = encode_png(width, height, pixels, with_alpha)
        if len(encoded) > MAX_BYTES:
            fail("re-encoded PNG is %d bytes, still over the 1 MiB gate" % len(encoded))
        with open(out, "wb") as fh:
            fh.write(encoded)
        print("wrote %s (%dx%d, %d bytes) from %s" % (out, width, height, len(encoded), src))
        return

    if data[:3] == JPEG_MAGIC:
        dims = jpeg_dimensions(data)
        if dims is None:
            fail("could not read JPEG dimensions from %s" % src)
        w, h = dims
        if w > MAX_DIM or h > MAX_DIM:
            fail(
                "JPEG screenshot is %dx%d, over the 1024x1024 gate and "
                "JPEG cannot be downscaled with stdlib only. Re-save it as "
                "screenshot.png (PNG) and re-run." % (w, h)
            )
        if len(data) > MAX_BYTES:
            fail("JPEG screenshot is %d bytes, over the 1 MiB gate" % len(data))
        with open(out, "wb") as fh:
            fh.write(data)
        print("wrote %s (%dx%d, %d bytes, JPEG) from %s" % (out, w, h, len(data), src))
        return

    fail("unrecognised image format in %s (need PNG or JPEG)" % src)


if __name__ == "__main__":
    main()
