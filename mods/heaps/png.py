"""Minimal PNG reader/writer on the standard library (`zlib` + `struct`).

Pure Python and independent of the running game, like `pak.py`. Everything is
RGBA8 in memory:

    from heaps.png import Image, decode, encode

    image = decode(open("sheet.png", "rb").read())   # any non-interlaced PNG
    tile = image.crop(10, 20, 32, 32)
    open("tile.png", "wb").write(encode(tile))

`decode` accepts greyscale, grey+alpha, RGB, RGBA and indexed PNGs (with
`tRNS` for indexed), bit depths 1-16 (16-bit is reduced to its high byte),
and refuses Adam7-interlaced files. `encode` always writes 8-bit RGBA.

Pillow is never required: pass `pillow=True` to `decode` only to let an
already-installed Pillow do the work (faster on big sheets, and the only
route for interlaced files). The standard-library path is the tested default.
"""

from __future__ import annotations

import struct
import zlib
from itertools import accumulate
from pathlib import Path

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


class PngError(ValueError):
    """The data is not a PNG this module can read or write."""


class Image:
    """A width x height RGBA8 bitmap; `data` is `width * height * 4` bytes."""

    __slots__ = ("width", "height", "data")

    def __init__(self, width: int, height: int, data: bytes | bytearray | None = None) -> None:
        if width < 0 or height < 0:
            raise PngError("Image size must not be negative")
        if data is None:
            data = bytearray(width * height * 4)
        elif len(data) != width * height * 4:
            raise PngError(f"Expected {width * height * 4} bytes for a {width}x{height} RGBA image, got {len(data)}")
        self.width = width
        self.height = height
        self.data = data

    def __eq__(self, other: object) -> bool:
        return (isinstance(other, Image) and (self.width, self.height) == (other.width, other.height)
                and bytes(self.data) == bytes(other.data))

    def __hash__(self) -> int:
        return hash((self.width, self.height, bytes(self.data)))

    def __repr__(self) -> str:
        return f"Image({self.width}x{self.height})"

    def row(self, y: int) -> memoryview:
        stride = self.width * 4
        return memoryview(self.data)[y * stride:(y + 1) * stride]

    def pixel(self, x: int, y: int) -> tuple[int, int, int, int]:
        offset = (y * self.width + x) * 4
        return tuple(self.data[offset:offset + 4])  # type: ignore[return-value]

    def crop(self, x: int, y: int, width: int, height: int) -> "Image":
        """A copy of a rectangle that lies entirely inside the image."""
        if x < 0 or y < 0 or width < 0 or height < 0 or x + width > self.width or y + height > self.height:
            raise PngError(f"Crop {x},{y} {width}x{height} is outside the {self.width}x{self.height} image")
        out = bytearray()
        stride = self.width * 4
        for row in range(y, y + height):
            start = row * stride + x * 4
            out += self.data[start:start + width * 4]
        return Image(width, height, out)

    def paste(self, other: "Image", x: int, y: int) -> None:
        """Copy `other` over this image at `x`,`y` (clipped to the bounds; no blending)."""
        left, top = max(x, 0), max(y, 0)
        right, bottom = min(x + other.width, self.width), min(y + other.height, self.height)
        if right <= left or bottom <= top:
            return
        if not isinstance(self.data, bytearray):
            self.data = bytearray(self.data)
        stride, other_stride = self.width * 4, other.width * 4
        for row in range(top, bottom):
            source = (row - y) * other_stride + (left - x) * 4
            target = row * stride + left * 4
            self.data[target:target + (right - left) * 4] = other.data[source:source + (right - left) * 4]

    def alpha_bounds(self) -> tuple[int, int, int, int] | None:
        """`(left, top, right, bottom)` (exclusive) of the pixels whose alpha is not 0,
        or `None` for a fully transparent image."""
        left, top, right, bottom = self.width, self.height, 0, 0
        stride = self.width * 4
        for y in range(self.height):
            alpha = bytes(self.data[y * stride + 3:(y + 1) * stride:4])
            if not any(alpha):
                continue
            first = len(alpha) - len(alpha.lstrip(b"\0"))
            last = len(alpha.rstrip(b"\0"))
            left, right = min(left, first), max(right, last)
            top, bottom = min(top, y), y + 1
        return None if right == 0 else (left, top, right, bottom)

    def normalized(self) -> bytes:
        """The pixels with the colour of fully transparent pixels zeroed, so two
        images that only differ invisibly compare equal."""
        out = bytearray(self.data)
        for index in range(3, len(out), 4):
            if out[index] == 0:
                out[index - 3:index] = b"\0\0\0"
        return bytes(out)


# -- decoding ------------------------------------------------------------

_masks: dict[int, tuple[int, int]] = {}


def _high_masks(length: int) -> tuple[int, int]:
    found = _masks.get(length)
    if found is None:
        found = _masks[length] = (int.from_bytes(b"\x80" * length, "little"), int.from_bytes(b"\x7f" * length, "little"))
    return found


def _add_rows(a: bytes | bytearray, b: bytes | bytearray) -> bytearray:
    """Byte-wise `(a + b) & 255` over two equal-length rows, one big-int operation."""
    high, low = _high_masks(len(a))
    x, y = int.from_bytes(a, "little"), int.from_bytes(b, "little")
    return bytearray((((x & low) + (y & low)) ^ ((x ^ y) & high)).to_bytes(len(a), "little"))


def _sub_rows(a: bytes | bytearray, b: bytes | bytearray) -> bytearray:
    """Byte-wise `(a - b) & 255`."""
    high, low = _high_masks(len(a))
    x, y = int.from_bytes(a, "little"), int.from_bytes(b, "little")
    return bytearray((((x | high) - (y & low)) ^ ((x ^ y ^ high) & high)).to_bytes(len(a), "little"))


def _unfilter(raw: bytes, stride: int, height: int, bpp: int) -> bytearray:
    if len(raw) < height * (stride + 1):
        raise PngError("PNG image data is truncated")
    out = bytearray(stride * height)
    previous = bytearray(stride)
    position = 0
    for y in range(height):
        kind = raw[position]
        row = bytearray(raw[position + 1:position + 1 + stride])
        position += 1 + stride
        if kind == 0:
            pass
        elif kind == 1:
            for channel in range(bpp):
                row[channel::bpp] = bytes(accumulate(row[channel::bpp], lambda a, b: (a + b) & 255))
        elif kind == 2:
            row = _add_rows(row, previous)
        elif kind == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + previous[i]) >> 1)) & 255
        elif kind == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = previous[i]
                c = previous[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                predictor = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                row[i] = (row[i] + predictor) & 255
        else:
            raise PngError(f"Unknown PNG filter type {kind}")
        out[y * stride:(y + 1) * stride] = row
        previous = row
    return out


def _unpack_samples(rows: bytearray, width: int, height: int, channels: int, depth: int) -> bytearray:
    """Rows of packed samples -> one byte per sample (sub-byte depths are
    left unscaled; 16-bit keeps the high byte)."""
    if depth == 8:
        return rows
    if depth == 16:
        return bytearray(rows[0::2])
    stride = (width * channels * depth + 7) // 8
    per_byte = 8 // depth
    mask = (1 << depth) - 1
    table = [bytes((byte >> (8 - depth * (i + 1))) & mask for i in range(per_byte)) for byte in range(256)]
    samples = width * channels
    out = bytearray()
    for y in range(height):
        expanded = b"".join(map(table.__getitem__, rows[y * stride:(y + 1) * stride]))
        out += expanded[:samples]
    return out


def decode(data: bytes | bytearray | memoryview, *, pillow: bool = False) -> Image:
    """Decode a PNG into RGBA8. See the module docstring for what is supported."""
    data = bytes(data)
    if pillow:
        return _decode_pillow(data)
    if data[:8] != _SIGNATURE:
        raise PngError("Not a PNG: bad signature")
    position = 8
    header = palette = transparency = None
    idat = []
    while position + 8 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, position)
        body = data[position + 8:position + 8 + length]
        if len(body) != length or position + 12 + length > len(data):
            raise PngError("PNG chunk is truncated")
        (crc,) = struct.unpack_from(">I", data, position + 8 + length)
        if zlib.crc32(kind + body) & 0xFFFFFFFF != crc:
            raise PngError(f"PNG chunk {kind!r} fails its CRC")
        position += 12 + length
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            transparency = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
    if header is None or not idat:
        raise PngError("PNG has no header or image data")
    width, height, depth, ctype, compression, filtering, interlace = header
    if ctype not in _CHANNELS or depth not in (1, 2, 4, 8, 16) or compression or filtering:
        raise PngError(f"Unsupported PNG format (colour type {ctype}, depth {depth})")
    if interlace:
        raise PngError("Interlaced PNGs are not supported by the standard-library decoder (use pillow=True)")
    if ctype == 3 and (palette is None or depth == 16) or (ctype in (2, 4, 6) and depth < 8):
        raise PngError(f"Invalid PNG: colour type {ctype} with depth {depth}")
    channels = _CHANNELS[ctype]
    stride = (width * channels * depth + 7) // 8
    bpp = max(1, channels * depth // 8)
    try:
        raw = zlib.decompress(b"".join(idat))
    except zlib.error as error:
        raise PngError(f"PNG image data is corrupt: {error}") from error
    samples = _unpack_samples(_unfilter(raw, stride, height, bpp), width, height, channels, depth)
    count = width * height
    out = bytearray(count * 4)
    if ctype == 6:
        out[:] = samples
    elif ctype == 2:
        out[0::4], out[1::4], out[2::4] = samples[0::3], samples[1::3], samples[2::3]
        out[3::4] = b"\xff" * count
    elif ctype in (0, 4):
        scale = bytes(min(255, value * 255 // ((1 << depth) - 1)) if depth < 8 else value for value in range(256))
        grey = samples[0::channels].translate(scale)
        out[0::4] = out[1::4] = out[2::4] = grey
        out[3::4] = samples[1::2] if ctype == 4 else b"\xff" * count
    else:
        entries = len(palette) // 3
        tables = [bytearray(256) for _ in range(4)]
        for index in range(256):
            if index < entries:
                for channel in range(3):
                    tables[channel][index] = palette[index * 3 + channel]
            tables[3][index] = transparency[index] if transparency and index < len(transparency) else 255
        for channel in range(4):
            out[channel::4] = samples.translate(bytes(tables[channel]))
    return Image(width, height, out)


def _decode_pillow(data: bytes) -> Image:
    try:
        from PIL import Image as PilImage
    except ImportError as error:
        raise PngError("Pillow is not installed") from error
    import io
    picture = PilImage.open(io.BytesIO(data)).convert("RGBA")
    return Image(picture.width, picture.height, bytearray(picture.tobytes()))


# -- encoding ------------------------------------------------------------

def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def encode(image: Image, *, level: int = 9, filter: str = "none") -> bytes:
    """An 8-bit RGBA PNG. `filter` is `"none"` (smallest code, what the game's
    own small palettes use), `"sub"` or `"up"` (usually smaller for sheets)."""
    kinds = {"none": 0, "sub": 1, "up": 2}
    if filter not in kinds:
        raise PngError(f"Unknown PNG filter {filter!r}")
    kind = kinds[filter]
    stride = image.width * 4
    data = bytes(image.data)
    raw = bytearray()
    previous = bytes(stride)
    for y in range(image.height):
        row = data[y * stride:(y + 1) * stride]
        raw.append(kind)
        if kind == 0:
            raw += row
        elif kind == 1:
            filtered = bytearray(row)
            for channel in range(4):
                column = row[channel::4]
                filtered[channel::4] = bytes((b - a) & 255 for a, b in zip(b"\0" + column[:-1], column))
            raw += filtered
        else:
            raw += _sub_rows(row, previous) if stride else b""
        previous = row
    header = struct.pack(">IIBBBBB", image.width, image.height, 8, 6, 0, 0, 0)
    return _SIGNATURE + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(bytes(raw), level)) + _chunk(b"IEND", b"")


def read(path: str | Path, *, pillow: bool = False) -> Image:
    return decode(Path(path).read_bytes(), pillow=pillow)


def write(path: str | Path, image: Image, **options) -> None:
    Path(path).write_bytes(encode(image, **options))
