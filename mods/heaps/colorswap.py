"""Dead Cells colour-swap palettes.

Pure Python, no game needed (see `tools/res.py colorswap ...`). Mob/hero
variants (`default`, `bossRushHard`, ...) are not separate art: the sprite
sheet stores *indices* and a tiny palette PNG (`atlas/<name>_<variant>_s.png`,
1 to 256 columns wide, 1+ rows) holds the real colours. A sheet pixel `(R, G)`
selects palette column `floor(R * width / 255)` and row `floor(G * height /
255)` (clamped to the last one); fully transparent pixels are left alone.
The game's sheets store cell *centres*, `round((cell + 0.5) / size * 255)` with
ties rounded down (`G = 127` for a one-row palette), alpha 255, blue 0. DCCM's
`ColorswapHelper` uses `* 256` instead; both address the same cells.

    from heaps import colorswap, png

    palette = colorswap.Palette.from_png(png.read("Imp_default_s.png"))
    real = colorswap.decode_sheet(png.read("Imp0.png"), palette)
    palette.to_dict()                  # {"width": 4, "height": 1, "rows": [["#ff0000ff", ...]]}
    png_bytes = palette.to_png_bytes() # same bytes as the game's file for 280 of its 285 palettes

Palettes also live in `data.cdb`: `mob.colorSwaps` rows `{source, target,
tolerance}` (colour ints 0xRRGGBB) recolour a mob at runtime by closeness;
`swaps_from_cdb` / `apply_swaps_to_cdb` read and write them as `#rrggbb`.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Iterable
from pathlib import Path

try:
    from . import png
except ImportError:  # loaded by file path (tools/res.py, tests)
    import importlib.util
    import sys

    png = sys.modules.get("heaps_png")
    if png is None:
        _spec = importlib.util.spec_from_file_location("heaps_png", Path(__file__).with_name("png.py"))
        png = importlib.util.module_from_spec(_spec)
        sys.modules["heaps_png"] = png
        _spec.loader.exec_module(png)

Color = tuple[int, int, int, int]


class ColorswapError(ValueError):
    """A palette or sheet cannot be decoded/encoded."""


def _centre(cell: int, size: int) -> int:
    """`round((cell + 0.5) / size * 255)`, ties down, in exact integers."""
    return -(-((2 * cell + 1) * 255 - size) // (2 * size))


def color_to_hex(color: Color) -> str:
    return "#%02x%02x%02x%02x" % color


def hex_to_color(text: str) -> Color:
    digits = text.lstrip("#")
    if len(digits) not in (6, 8):
        raise ColorswapError(f"Bad colour {text!r}: expected #rrggbb or #rrggbbaa")
    try:
        values = bytes.fromhex(digits)
    except ValueError as error:
        raise ColorswapError(f"Bad colour {text!r}") from error
    return (values[0], values[1], values[2], values[3] if len(values) == 4 else 255)


class Palette:
    """`width` x `height` colours, row-major. Both are at most 256 (a sheet
    pixel addresses them with one byte each)."""

    def __init__(self, width: int, height: int, colors: Iterable[Color]) -> None:
        self.colors: list[Color] = [tuple(c) for c in colors]  # type: ignore[misc]
        if not (1 <= width <= 256 and 1 <= height <= 256):
            raise ColorswapError(f"A palette is 1-256 columns by 1-256 rows, not {width}x{height}")
        if len(self.colors) != width * height:
            raise ColorswapError(f"A {width}x{height} palette needs {width * height} colours, got {len(self.colors)}")
        self.width = width
        self.height = height

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Palette) and (self.width, self.height, self.colors) == (other.width, other.height, other.colors)

    # -- construction ------------------------------------------------------

    @classmethod
    def from_image(cls, image: "png.Image") -> "Palette":
        data = image.data
        return cls(image.width, image.height, [tuple(data[i:i + 4]) for i in range(0, len(data), 4)])

    @classmethod
    def from_png(cls, image: "png.Image") -> "Palette":
        return cls.from_image(image)

    @classmethod
    def from_colors(cls, colors: Iterable[Color], width: int | None = None) -> "Palette":
        """Distinct colours in the order given, `width` per row (default: all of
        them in one row up to 256). A short last row is padded with transparent black."""
        unique = list(dict.fromkeys(tuple(c) for c in colors))  # type: ignore[arg-type]
        if not unique:
            raise ColorswapError("No opaque pixels to build a palette from")
        width = width or min(256, len(unique))
        rows = -(-len(unique) // width)
        unique += [(0, 0, 0, 0)] * (rows * width - len(unique))
        return cls(width, rows, unique)

    def to_image(self) -> "png.Image":
        return png.Image(self.width, self.height, bytes(b for color in self.colors for b in color))

    def to_png_bytes(self) -> bytes:
        """The palette as a PNG, matching the game's own encoder where it can:
        it writes unfiltered rows with a zlib level-9 stream, and for some
        eight-column palettes a run-length-style stream (used here when it is
        smaller). Five of the 285 shipped palettes still differ in a few
        deflate bytes (another encoder); their pixels are identical."""
        base = png.encode(self.to_image(), level=9, filter="none")
        marker = base.index(b"IDAT")
        length = struct.unpack_from(">I", base, marker - 4)[0]
        raw = zlib.decompress(base[marker + 4:marker + 4 + length])
        compressor = zlib.compressobj(9, zlib.DEFLATED, 15, 9, zlib.Z_RLE)
        packed = compressor.compress(raw) + compressor.flush()
        rle = b"\x78\xda" + packed[2:-4] + struct.pack(">I", zlib.adler32(raw) & 0xFFFFFFFF)
        if self.width > 8 or len(rle) >= length:
            return base
        body = base[:marker - 4] + struct.pack(">I", len(rle)) + b"IDAT" + rle
        return body + struct.pack(">I", zlib.crc32(b"IDAT" + rle) & 0xFFFFFFFF) + base[marker + 8 + length:]

    # -- JSON ------------------------------------------------------------

    def to_dict(self) -> dict:
        return {"width": self.width, "height": self.height,
                "rows": [[color_to_hex(c) for c in self.colors[y * self.width:(y + 1) * self.width]]
                         for y in range(self.height)]}

    @classmethod
    def from_dict(cls, data: dict) -> "Palette":
        try:
            rows = data["rows"]
            width, height = int(data["width"]), int(data["height"])
            if len(rows) != height or any(len(row) != width for row in rows):
                raise ColorswapError("rows do not match width/height")
            return cls(width, height, [hex_to_color(text) for row in rows for text in row])
        except (KeyError, TypeError) as error:
            raise ColorswapError(f"Malformed palette document: {error!r}") from error

    # -- lookup ------------------------------------------------------------

    def column_row(self, r: int, g: int) -> tuple[int, int]:
        """The palette cell a sheet pixel's red/green bytes select."""
        return min(r * self.width // 255, self.width - 1), min(g * self.height // 255, self.height - 1)

    def decode_color(self, r: int, g: int) -> Color:
        x, y = self.column_row(r, g)
        return self.colors[y * self.width + x]

    def encode_table(self) -> dict[Color, tuple[int, int]]:
        """Colour -> `(R, G)` index bytes (the last cell wins for duplicates, as in DCCM)."""
        table = {}
        for position, color in enumerate(self.colors):
            y, x = divmod(position, self.width)
            table[color] = (_centre(x, self.width), _centre(y, self.height))
        return table


def decode_sheet(sheet: "png.Image", palette: Palette) -> "png.Image":
    """Replace every non-transparent index pixel with its palette colour."""
    source = memoryview(bytes(sheet.data)).cast("I")
    cache: dict[int, bytes] = {}
    out = bytearray(len(sheet.data))
    for position, pixel in enumerate(source):
        if pixel >> 24 == 0:  # alpha byte (little-endian RGBA word)
            out[position * 4:position * 4 + 4] = pixel.to_bytes(4, "little")
            continue
        color = cache.get(pixel)
        if color is None:
            color = cache[pixel] = bytes(palette.decode_color(pixel & 255, (pixel >> 8) & 255))
        out[position * 4:position * 4 + 4] = color
    return png.Image(sheet.width, sheet.height, out)


def encode_sheet(sheet: "png.Image", palette: Palette) -> "png.Image":
    """Replace every non-transparent pixel with its index pair `(R, G, 0, 255)`;
    a colour missing from the palette is an error."""
    table = palette.encode_table()
    source = memoryview(bytes(sheet.data)).cast("I")
    cache: dict[int, bytes] = {}
    out = bytearray(len(sheet.data))
    for position, pixel in enumerate(source):
        if pixel >> 24 == 0:
            out[position * 4:position * 4 + 4] = pixel.to_bytes(4, "little")
            continue
        encoded = cache.get(pixel)
        if encoded is None:
            color = tuple(pixel.to_bytes(4, "little"))
            if color not in table:
                raise ColorswapError(f"Colour {color_to_hex(color)} (first at pixel {position % sheet.width},"
                                     f"{position // sheet.width}) is not in the palette")
            encoded = cache[pixel] = bytes((*table[color], 0, 255))
        out[position * 4:position * 4 + 4] = encoded
    return png.Image(sheet.width, sheet.height, out)


def generate_palette(sheets: Iterable["png.Image"], width: int | None = None) -> Palette:
    """A palette of every distinct non-transparent colour (first appearance order)."""
    seen: dict[Color, None] = {}
    for sheet in sheets:
        words = memoryview(bytes(sheet.data)).cast("I")
        for pixel in dict.fromkeys(words):
            if pixel >> 24:
                seen.setdefault(tuple(pixel.to_bytes(4, "little")), None)  # type: ignore[arg-type]
    return Palette.from_colors(seen, width)


# -- CastleDB mob.colorSwaps ------------------------------------------------------

def _int_to_hex(value: int) -> str:
    return "#%06x" % value


def _hex_to_int(text: str) -> int:
    return int.from_bytes(bytes(hex_to_color(text)[:3]), "big")


def swaps_from_cdb(sheet_lines: Iterable[dict], key: str = "id") -> dict[str, list[dict]]:
    """`{mob id: [{"source": "#rrggbb", "target": "#rrggbb", "tolerance": 0.2}]}`
    for the `mob` sheet's non-empty `colorSwaps` lists (`sheet_lines` = its `lines`)."""
    return {line[key]: [{"source": _int_to_hex(s["source"]), "target": _int_to_hex(s["target"]),
                         "tolerance": s["tolerance"]} for s in line["colorSwaps"]]
            for line in sheet_lines if line.get("colorSwaps")}


def apply_swaps_to_cdb(sheet_lines: Iterable[dict], swaps: dict[str, list[dict]], key: str = "id") -> int:
    """Set `colorSwaps` on the named mobs (an empty list clears it). Returns how many were set."""
    lines = {line[key]: line for line in sheet_lines}
    for mob in swaps:
        if mob not in lines:
            raise ColorswapError(f"No mob {mob!r} in the sheet")
    for mob, rows in swaps.items():
        lines[mob]["colorSwaps"] = [{"target": _hex_to_int(row["target"]), "source": _hex_to_int(row["source"]),
                                     "tolerance": row["tolerance"]} for row in rows]
    return len(swaps)
