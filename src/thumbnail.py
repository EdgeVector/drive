"""Build a preview of at most 64 KiB for a file version.

A small image is stored as the thumbnail itself. A larger PNG is scaled down.
Any other file gets a small PNG preview. The preview is written to inline_file
so a folder listing can show it without reading the attached file.
"""

from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path

THUMB_LIMIT = 65_536
_PNG = b"\x89PNG\r\n\x1a\n"
_MAX_DECODE = 8_000_000


def make_thumbnail(path, *, name, digest):
    """Return (bytes, media_type, thumbnail name) of at most THUMB_LIMIT bytes."""
    source = Path(path)
    size = source.stat().st_size
    header = _header(source)
    image_type = _image_media(header)
    if image_type and 0 < size <= THUMB_LIMIT:
        payload = source.read_bytes()
        if len(payload) != size:
            raise ValueError("the local file changed while its thumbnail was read")
        return payload, image_type, name
    if header.startswith(_PNG) and size <= _MAX_DECODE:
        scaled = _scale_png(source.read_bytes())
        if scaled is not None and len(scaled) <= THUMB_LIMIT:
            return scaled, "image/png", "thumbnail.png"
    preview = _preview_png(digest)
    if len(preview) > THUMB_LIMIT:
        raise ValueError("the generated thumbnail is larger than 65536 bytes")
    return preview, "image/png", "thumbnail.png"


def _header(path):
    with path.open("rb") as handle:
        return handle.read(16)


def _image_media(header):
    if header.startswith(_PNG):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith(b"GIF87a") or header.startswith(b"GIF89a"):
        return "image/gif"
    if len(header) >= 12 and header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    return None


def _chunk(tag, data):
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def encode_png(width, height, rgba):
    """Encode 8-bit RGBA rows as a PNG."""
    raw = bytearray()
    stride = width * 4
    for row in range(height):
        raw.append(0)
        start = row * stride
        raw.extend(rgba[start:start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (_PNG + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + _chunk(b"IEND", b""))


def _preview_png(digest):
    seed = bytes.fromhex(digest) if isinstance(digest, str) and len(digest) == 64 else hashlib.sha256(
        str(digest).encode("utf-8")).digest()
    width = height = 48
    pixels = bytearray(width * height * 4)
    for y in range(height):
        for x in range(width):
            index = (y * width + x) * 4
            pixels[index] = seed[x % 32]
            pixels[index + 1] = seed[(y + 8) % 32]
            pixels[index + 2] = seed[(x + y) % 32]
            pixels[index + 3] = 255
    return encode_png(width, height, pixels)


def _scale_png(payload):
    decoded = _decode_png(payload)
    if decoded is None:
        return None
    width, height, rgba = decoded
    side = 96
    while side >= 16:
        scaled_w, scaled_h, scaled = _fit(width, height, rgba, side)
        encoded = encode_png(scaled_w, scaled_h, scaled)
        if len(encoded) <= THUMB_LIMIT:
            return encoded
        side //= 2
    return None


def _fit(width, height, rgba, side):
    longest = max(width, height)
    if longest <= side:
        return width, height, rgba
    out_w = max(1, round(width * side / longest))
    out_h = max(1, round(height * side / longest))
    out = bytearray(out_w * out_h * 4)
    for y in range(out_h):
        y0 = y * height // out_h
        y1 = max(y0 + 1, (y + 1) * height // out_h)
        for x in range(out_w):
            x0 = x * width // out_w
            x1 = max(x0 + 1, (x + 1) * width // out_w)
            totals = [0, 0, 0, 0]
            count = 0
            for sy in range(y0, y1):
                row = sy * width * 4
                for sx in range(x0, x1):
                    index = row + sx * 4
                    totals[0] += rgba[index]
                    totals[1] += rgba[index + 1]
                    totals[2] += rgba[index + 2]
                    totals[3] += rgba[index + 3]
                    count += 1
            dest = (y * out_w + x) * 4
            out[dest] = totals[0] // count
            out[dest + 1] = totals[1] // count
            out[dest + 2] = totals[2] // count
            out[dest + 3] = totals[3] // count
    return out_w, out_h, out


def _decode_png(payload):
    if not payload.startswith(_PNG):
        return None
    offset = 8
    width = height = None
    color = None
    idat = bytearray()
    saw_end = False
    while offset + 8 <= len(payload):
        length = struct.unpack(">I", payload[offset:offset + 4])[0]
        tag = payload[offset + 4:offset + 8]
        start = offset + 8
        end = start + length
        if end + 4 > len(payload):
            return None
        data = payload[start:end]
        offset = end + 4
        if tag == b"IHDR":
            if length != 13:
                return None
            width, height, depth, color, compression, filt, interlace = struct.unpack(">IIBBBBB", data)
            if (depth != 8 or color not in (2, 6) or compression != 0 or filt != 0 or interlace != 0
                    or width < 1 or height < 1 or width * height > 4_000_000):
                return None
        elif tag == b"IDAT":
            idat.extend(data)
        elif tag == b"IEND":
            saw_end = True
            break
    if not saw_end or width is None or not idat:
        return None
    channels = 3 if color == 2 else 4
    stride = width * channels
    expected = (stride + 1) * height
    try:
        inflater = zlib.decompressobj()
        raw = inflater.decompress(bytes(idat), expected + 1)
    except zlib.error:
        return None
    if len(raw) != expected or inflater.unconsumed_tail or not inflater.eof:
        return None
    rgba = bytearray(width * height * 4)
    previous = bytearray(stride)
    cursor = 0
    for y in range(height):
        filter_type = raw[cursor]
        cursor += 1
        row = bytearray(raw[cursor:cursor + stride])
        cursor += stride
        if not _unfilter(filter_type, row, previous, channels):
            return None
        previous = row
        for x in range(width):
            src = x * channels
            dest = (y * width + x) * 4
            rgba[dest] = row[src]
            rgba[dest + 1] = row[src + 1]
            rgba[dest + 2] = row[src + 2]
            rgba[dest + 3] = row[src + 3] if channels == 4 else 255
    return width, height, rgba


def _unfilter(filter_type, row, previous, channels):
    if filter_type == 0:
        return True
    if filter_type not in (1, 2, 3, 4):
        return False
    for index in range(len(row)):
        left = row[index - channels] if index >= channels else 0
        up = previous[index]
        up_left = previous[index - channels] if index >= channels else 0
        if filter_type == 1:
            row[index] = (row[index] + left) & 0xFF
        elif filter_type == 2:
            row[index] = (row[index] + up) & 0xFF
        elif filter_type == 3:
            row[index] = (row[index] + ((left + up) // 2)) & 0xFF
        else:
            row[index] = (row[index] + _paeth(left, up, up_left)) & 0xFF
    return True


def _paeth(left, up, up_left):
    estimate = left + up - up_left
    dist_left = abs(estimate - left)
    dist_up = abs(estimate - up)
    dist_up_left = abs(estimate - up_left)
    if dist_left <= dist_up and dist_left <= dist_up_left:
        return left
    if dist_up <= dist_up_left:
        return up
    return up_left
