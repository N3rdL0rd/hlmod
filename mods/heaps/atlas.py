"""Heaps texture atlases (`*.atlas` + PNG sheets), binary and text.

Pure Python, no game needed (see `tools/res.py atlas ...`). Two index formats
share one model; `Atlas.loads` detects which one it is given by content.

Dead Cells' binary index (magic `BATL`, checked against the shipped files and
DCCM's reader) names the PNG sheet(s) and, per sheet, every sprite frame:

    BATL
    sheet:  string name ("Rat0.png"), then tiles, then an empty string
      tile: string name ("atk"), u16 index (frame number),
            u16 x, y, w, h      the trimmed rectangle inside the sheet
            u16 dx, dy          where that rectangle sits inside the frame
            u16 frame_w, frame_h  the untrimmed frame size
    an empty sheet name ends the file

A string is a length byte then UTF-8 bytes (length byte 255 = a u16 length
follows); the empty string is the terminator, so tile names are never empty.

The Heaps text index (`hxd.res.Atlas`, the libGDX layout) is read the way
Heaps reads it, line by line:

    (blank line)
    page.png                    sheet file, relative to the atlas
    size: 256,256               page header: `key: value` lines (size, format, filter, repeat)
    sprite                      a line without ": " starts a sprite
      rotate: false
      xy: 10, 20                the trimmed rectangle in the sheet
      size: 16, 16
      orig: 32, 32              the untrimmed frame size
      offset: 4, 8              left / BOTTOM offset of the rectangle in the frame
      index: -1                 frame number, -1 = none

A blank line ends a page. The model keeps the top-left `dx, dy` of the binary
format: text `offset` y is `frame_h - (h + dy)`. A negative `index` means
frame 0 (`Tile.indexed` is then False). Header lines are kept verbatim in
`Sheet.props`; unknown sprite properties in `Tile.extra`.

Animations are tiles that share a name and differ by `index`; the game finds
them by `(name, index)`.

    from heaps import atlas, png

    index = atlas.Atlas.loads(open("Rat.atlas", "rb").read())    # binary or text
    sheets = {"Rat0.png": png.read("Rat0.png")}
    for tile, frame in atlas.frames(index, sheets):
        ...                                   # frame: untrimmed RGBA Image

    built, sheet_images = atlas.pack_frames(frame_list, "myIcon")        # or format="text"
    open("myIcon.atlas", "wb").write(built.dumps())
"""

from __future__ import annotations

import re
import struct
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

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

MAGIC = b"BATL"
_U16 = 0xFFFF


class AtlasError(ValueError):
    """The data is not a valid atlas, or an operation cannot apply to it."""


@dataclass
class Tile:
    """One sprite frame. `(x, y, w, h)` is the trimmed rectangle in the sheet,
    `(dx, dy)` its position inside the untrimmed `frame_w` x `frame_h` frame.

    The last three fields only matter for the text format: `rotate` is the
    verbatim `rotate:` value, `indexed` is False when the text index is
    negative, `extra` holds unknown `key: value` sprite properties in file order."""

    name: str
    index: int
    x: int
    y: int
    w: int
    h: int
    dx: int
    dy: int
    frame_w: int
    frame_h: int
    rotate: str = "false"
    indexed: bool = True
    extra: tuple[tuple[str, str], ...] = ()

    def fields(self) -> tuple[int, ...]:
        return (self.index, self.x, self.y, self.w, self.h, self.dx, self.dy, self.frame_w, self.frame_h)


@dataclass
class Sheet:
    """A sheet image and its tiles. `props` (text format): the page header as
    `(key, value)` lines; `blank_before`: blank lines before the page."""

    name: str
    tiles: list[Tile] = field(default_factory=list)
    props: list[tuple[str, str]] = field(default_factory=list)
    blank_before: int = 1

    def declared_size(self) -> tuple[int, int] | None:
        """The `size:` of a text page, if it has a readable one."""
        for key, value in self.props:
            if key == "size":
                try:
                    width, height = (int(part) for part in value.split(","))
                except ValueError:
                    return None
                return width, height
        return None


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.position = 0

    def take(self, count: int) -> bytes:
        end = self.position + count
        if end > len(self.data):
            raise AtlasError("Atlas data is truncated")
        chunk = self.data[self.position:end]
        self.position = end
        return chunk

    def string(self) -> str:
        length = self.take(1)[0]
        if length == 255:
            (length,) = struct.unpack("<H", self.take(2))
        return self.take(length).decode("utf-8", "surrogateescape")


_TEXT_DEFAULT_PROPS = (("format", "RGBA8888"), ("filter", "Nearest,Nearest"), ("repeat", "none"))
_FORMATS = ("binary", "text")


def _pair(key: str, value: str) -> tuple[int, int]:
    try:
        first, second = value.split(",")
        return int(first.strip()), int(second.strip())
    except ValueError:
        raise AtlasError(f"Malformed {key!r} value {value!r}: expected 'a, b'") from None


class Atlas:
    """An ordered list of sheets, each with its tiles (file order is kept).

    `format` is `"binary"` or `"text"` and selects what `dumps()` writes. For
    text atlases `newline`, `indent` (before sprite properties) and `trailer`
    (the whitespace after the last line) are kept so unmodified files are
    written back byte for byte."""

    def __init__(self, sheets: list[Sheet] | None = None, format: str = "binary") -> None:
        if format not in _FORMATS:
            raise AtlasError(f"Unknown atlas format {format!r}")
        self.sheets: list[Sheet] = sheets if sheets is not None else []
        self.format = format
        self.newline = "\n"
        self.indent = "  "
        self.trailer = "\n"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Atlas) or self.sheets != other.sheets or self.format != other.format:
            return False
        return self.format == "binary" or (self.newline, self.indent, self.trailer) == (other.newline, other.indent, other.trailer)

    # -- parsing -----------------------------------------------------------

    @classmethod
    def loads(cls, data: bytes | bytearray | memoryview) -> "Atlas":
        """Parse a binary (`BATL`) or text atlas, detected by content."""
        data = bytes(data)
        return cls.loads_binary(data) if data[:4] == MAGIC else cls.loads_text(data)

    @classmethod
    def loads_binary(cls, data: bytes | bytearray | memoryview) -> "Atlas":
        data = bytes(data)
        if data[:4] != MAGIC:
            raise AtlasError("Not a binary atlas: missing BATL signature")
        reader = _Reader(data)
        reader.position = 4
        atlas = cls()
        while True:
            sheet_name = reader.string()
            if not sheet_name:
                break
            sheet = Sheet(sheet_name)
            while True:
                name = reader.string()
                if not name:
                    break
                values = struct.unpack("<9H", reader.take(18))
                sheet.tiles.append(Tile(name, *values))
            atlas.sheets.append(sheet)
        if reader.position != len(data):
            raise AtlasError(f"{len(data) - reader.position} unexpected bytes after the atlas")
        return atlas

    @classmethod
    def loads_text(cls, data: bytes | bytearray | memoryview) -> "Atlas":
        """Parse a Heaps text atlas with the same line rules as `hxd.res.Atlas`
        (lines are trimmed; a page header is the run of lines containing `:`;
        a sprite property is a `key: value` line; a blank line ends a page)."""
        try:
            text = bytes(data).decode("utf-8-sig")
        except UnicodeDecodeError:
            raise AtlasError("Not an atlas: neither a BATL signature nor UTF-8 text") from None
        body = text.rstrip(" \t\r\n")
        if not body:
            raise AtlasError("Empty atlas")
        atlas = cls(format="text")
        atlas.trailer = text[len(body):]
        atlas.newline = "\r\n" if "\r\n" in text else "\n"
        lines = body.split("\n")
        indent = None
        position = 0
        blank = 0
        while position < len(lines):
            line = lines[position].strip()
            position += 1
            if not line:
                blank += 1
                continue
            sheet = Sheet(line, blank_before=blank)
            blank = 0
            while position < len(lines) and ":" in lines[position]:
                key, separator, value = lines[position].strip().partition(": ")
                if not separator:
                    raise AtlasError(f"Malformed page header line {lines[position].strip()!r} in {sheet.name!r}")
                sheet.props.append((key, value))
                position += 1
            while position < len(lines):
                name = lines[position].strip()
                position += 1
                if not name:
                    break
                if ": " in name:
                    continue  # Heaps ignores property lines outside a sprite
                values = {"xy": (0, 0), "size": (0, 0), "offset": (0, 0), "orig": (0, 0)}
                raw_index, rotate, extra = 0, "false", []
                while position < len(lines):
                    key, separator, value = lines[position].strip().partition(": ")
                    if not separator:
                        break
                    if indent is None:
                        raw = lines[position]
                        indent = raw[:len(raw) - len(raw.lstrip())]
                    position += 1
                    if key in values:
                        values[key] = _pair(key, value)
                    elif key == "index":
                        try:
                            raw_index = int(value.strip())
                        except ValueError:
                            raise AtlasError(f"Malformed 'index' value {value!r} for {name!r}") from None
                    elif key == "rotate":
                        rotate = value
                    elif key in ("bounds", "offsets"):
                        raise AtlasError(f"Sprite {name!r}: libGDX '{key}:' atlases are not readable by Heaps")
                    else:
                        extra.append((key, value))
                (x, y), (w, h), (frame_w, frame_h), (dx, bottom) = values["xy"], values["size"], values["orig"], values["offset"]
                sheet.tiles.append(Tile(name, max(raw_index, 0), x, y, w, h, dx, frame_h - (h + bottom), frame_w, frame_h,
                                        rotate, raw_index >= 0, tuple(extra)))
            atlas.sheets.append(sheet)
        if indent is not None:
            atlas.indent = indent
        return atlas

    @classmethod
    def load(cls, path: str | Path) -> "Atlas":
        return cls.loads(Path(path).read_bytes())

    # -- writing -----------------------------------------------------------

    def dumps(self, format: str | None = None, *, sheet_sizes: Mapping[str, tuple[int, int]] | None = None) -> bytes:
        """The atlas in its own `format`, or convert with `format="binary"` /
        `"text"`. Text needs every sheet's pixel size: from its `size:` header or
        `sheet_sizes` (`{sheet name: (width, height)}`)."""
        format = format or self.format
        if format == "text":
            return self._dumps_text(sheet_sizes or {})
        if format != "binary":
            raise AtlasError(f"Unknown atlas format {format!r}")
        return self._dumps_binary()

    def _dumps_binary(self) -> bytes:
        out = bytearray(MAGIC)

        def string(text: str) -> None:
            raw = text.encode("utf-8", "surrogateescape")
            if len(raw) > _U16:
                raise AtlasError(f"Name is longer than {_U16} bytes: {text[:40]!r}...")
            if len(raw) >= 255:
                out.extend(b"\xff" + struct.pack("<H", len(raw)))
            else:
                out.append(len(raw))
            out.extend(raw)

        for sheet in self.sheets:
            if not sheet.name:
                raise AtlasError("A sheet name must not be empty")
            string(sheet.name)
            for tile in sheet.tiles:
                if not tile.name:
                    raise AtlasError("A tile name must not be empty (an empty name ends the sheet)")
                for label, value in zip(("index", "x", "y", "w", "h", "dx", "dy", "frame_w", "frame_h"), tile.fields()):
                    if not 0 <= value <= _U16:
                        raise AtlasError(f"Tile {tile.name!r}: {label} {value} does not fit in 16 bits")
                string(tile.name)
                out.extend(struct.pack("<9H", *tile.fields()))
            out.append(0)
        out.append(0)
        return bytes(out)

    def _dumps_text(self, sheet_sizes: Mapping[str, tuple[int, int]]) -> bytes:
        if not self.sheets:
            raise AtlasError("A text atlas needs at least one sheet")
        lines: list[str] = []
        for sheet in self.sheets:
            if not sheet.name or "\n" in sheet.name or "\r" in sheet.name:
                raise AtlasError(f"Invalid sheet name {sheet.name!r}")
            props = list(sheet.props)
            if sheet.declared_size() is None:
                if sheet.name not in sheet_sizes:
                    raise AtlasError(f"Sheet {sheet.name!r} has no size: pass sheet_sizes to write a text atlas")
                width, height = sheet_sizes[sheet.name]
                props = [("size", f"{width},{height}")] + [p for p in props if p[0] != "size"]
                if len(props) == 1:
                    props += _TEXT_DEFAULT_PROPS
            lines.extend([""] * sheet.blank_before)
            lines.append(sheet.name)
            for key, value in props:
                lines.append(f"{key}: {value}")
            for tile in sheet.tiles:
                if not tile.name or ":" in tile.name or "\n" in tile.name or "\r" in tile.name or tile.name != tile.name.strip():
                    raise AtlasError(f"Tile name {tile.name!r} cannot be written to a text atlas")
                lines.append(tile.name)
                lines.append(f"{self.indent}rotate: {tile.rotate}")
                lines.append(f"{self.indent}xy: {tile.x}, {tile.y}")
                lines.append(f"{self.indent}size: {tile.w}, {tile.h}")
                lines.append(f"{self.indent}orig: {tile.frame_w}, {tile.frame_h}")
                lines.append(f"{self.indent}offset: {tile.dx}, {tile.frame_h - (tile.h + tile.dy)}")
                lines.append(f"{self.indent}index: {tile.index if tile.indexed else -1}")
                for key, value in tile.extra:
                    lines.append(f"{self.indent}{key}: {value}")
        return (self.newline.join(lines) + self.trailer).encode("utf-8")

    def save(self, path: str | Path, format: str | None = None, **options) -> None:
        Path(path).write_bytes(self.dumps(format, **options))

    # -- JSON form (for hand editing) --------------------------------------

    def to_dict(self) -> dict:
        def tile_dict(t: Tile) -> dict:
            item = {"name": t.name, "index": t.index, "rect": [t.x, t.y, t.w, t.h], "offset": [t.dx, t.dy],
                    "frame": [t.frame_w, t.frame_h]}
            if t.rotate != "false":
                item["rotate"] = t.rotate
            if not t.indexed:
                item["indexed"] = False
            if t.extra:
                item["extra"] = [list(pair) for pair in t.extra]
            return item

        def sheet_dict(sheet: Sheet) -> dict:
            item = {"name": sheet.name, "tiles": [tile_dict(t) for t in sheet.tiles]}
            if self.format == "text":
                item["props"] = [list(pair) for pair in sheet.props]
                item["blank_before"] = sheet.blank_before
            return item

        document = {"sheets": [sheet_dict(sheet) for sheet in self.sheets]}
        if self.format == "text":
            document = {"format": "text", "newline": self.newline, "indent": self.indent, "trailer": self.trailer, **document}
        return document

    @classmethod
    def from_dict(cls, data: dict) -> "Atlas":
        try:
            def tile(t: dict) -> Tile:
                return Tile(t["name"], t["index"], *t["rect"], *t["offset"], *t["frame"], t.get("rotate", "false"),
                            t.get("indexed", True), tuple((k, v) for k, v in t.get("extra", ())))

            atlas = cls([Sheet(sheet["name"], [tile(t) for t in sheet["tiles"]],
                               [(k, v) for k, v in sheet.get("props", ())], sheet.get("blank_before", 1))
                         for sheet in data["sheets"]], data.get("format", "binary"))
            atlas.newline = data.get("newline", atlas.newline)
            atlas.indent = data.get("indent", atlas.indent)
            atlas.trailer = data.get("trailer", atlas.trailer)
            return atlas
        except (KeyError, TypeError, ValueError) as error:
            raise AtlasError(f"Malformed atlas document: {error!r}") from error

    # -- queries -----------------------------------------------------------

    def tiles(self) -> Iterator[tuple[Sheet, Tile]]:
        for sheet in self.sheets:
            for tile in sheet.tiles:
                yield sheet, tile

    def animations(self) -> dict[str, list[Tile]]:
        """Tiles grouped by name, each group ordered by frame index."""
        groups: dict[str, list[Tile]] = {}
        for _, tile in self.tiles():
            groups.setdefault(tile.name, []).append(tile)
        return {name: sorted(group, key=lambda t: t.index) for name, group in groups.items()}

    def validate(self, sheets: Mapping[str, "png.Image"] | None = None) -> list[str]:
        """Human-readable problems: rectangles outside their sheet image (when
        `sheets` are given), trimmed rectangles that overflow their frame,
        rotated tiles and scaled sheets (not readable by `frames`)."""
        problems = []
        for sheet, tile in self.tiles():
            label = f"{tile.name}[{tile.index}]"
            if tile.dx + tile.w > tile.frame_w or tile.dy + tile.h > tile.frame_h:
                problems.append(f"{label}: trimmed rectangle overflows the {tile.frame_w}x{tile.frame_h} frame")
            if tile.rotate == "true":
                problems.append(f"{label}: rotated tiles are not supported")
            image = None if sheets is None else sheets.get(sheet.name)
            if image is not None and (tile.x + tile.w > image.width or tile.y + tile.h > image.height):
                problems.append(f"{label}: rectangle is outside {sheet.name} ({image.width}x{image.height})")
        for sheet in self.sheets:
            image = None if sheets is None else sheets.get(sheet.name)
            declared = sheet.declared_size()
            if image is not None and declared is not None and declared[0] != image.width:
                problems.append(f"{sheet.name}: declares width {declared[0]} but the image is {image.width} wide (scaled sheet)")
        return problems


# -- slicing -----------------------------------------------------------------

def frame(tile: Tile, sheet_image: "png.Image") -> "png.Image":
    """The untrimmed frame of `tile`: transparent `frame_w` x `frame_h` with the
    trimmed pixels at `(dx, dy)`. Pixels that overflow the frame are clipped."""
    if tile.rotate == "true":
        raise AtlasError(f"Tile {tile.name!r}[{tile.index}] is rotated; rotated tiles are not supported")
    result = png.Image(tile.frame_w, tile.frame_h)
    if tile.w and tile.h:
        if tile.x + tile.w > sheet_image.width or tile.y + tile.h > sheet_image.height:
            raise AtlasError(f"Tile {tile.name!r}[{tile.index}] lies outside its {sheet_image.width}x{sheet_image.height} sheet")
        result.paste(sheet_image.crop(tile.x, tile.y, tile.w, tile.h), tile.dx, tile.dy)
    return result


def frames(index: Atlas, sheets: Mapping[str, "png.Image"] | Callable[[str], "png.Image"]) -> Iterator[tuple[Tile, "png.Image"]]:
    """Every tile with its untrimmed frame. `sheets` maps sheet names to images
    (or is a loader called once per sheet)."""
    cache: dict[str, png.Image] = {}
    for sheet, tile in index.tiles():
        if sheet.name not in cache:
            image = sheets(sheet.name) if callable(sheets) else sheets[sheet.name]
            declared = sheet.declared_size()
            if declared is not None and declared[0] != image.width:
                raise AtlasError(f"Sheet {sheet.name!r} is {image.width} wide but the atlas declares {declared[0]}: scaled sheets are not supported")
            cache[sheet.name] = image
        yield tile, frame(tile, cache[sheet.name])


_FRAME_FILE = re.compile(r"^(?P<name>.+)-(?P<index>\d+)(?:\+(?P<copy>\d+))?\.png$")


def frame_path(tile: Tile, copy: int = 0) -> str:
    """`name-index.png` (a name with `/` becomes subdirectories). A second tile
    with the very same `(name, index)` - three exist in the game's atlases -
    gets `name-index+1.png`."""
    return f"{tile.name}-{tile.index}{'+%d' % copy if copy else ''}.png"


def unpack(index: Atlas, sheets: Mapping[str, "png.Image"] | Callable[[str], "png.Image"],
           directory: str | Path) -> list[str]:
    """Write every untrimmed frame as `<directory>/<name>-<index>.png`. Returns
    the relative paths written, in atlas order."""
    base = Path(directory)
    seen: dict[tuple[str, int], int] = {}
    written = []
    for tile, image in frames(index, sheets):
        relative = PurePosixPath(frame_path(tile, seen.get((tile.name, tile.index), 0)))
        seen[(tile.name, tile.index)] = seen.get((tile.name, tile.index), 0) + 1
        if relative.is_absolute() or ".." in relative.parts:
            raise AtlasError(f"Tile name {tile.name!r} would write outside the output directory")
        target = base / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        png.write(target, image, filter="up")
        written.append(str(relative))
    return written


def read_frames(directory: str | Path) -> list[tuple[str, int, "png.Image"]]:
    """Every `name-index.png` under `directory` (recursively, sorted), as
    `(name, index, image)`. A file without `-index` is frame 0 of its name."""
    base = Path(directory)
    found = []
    for path in sorted(base.rglob("*.png")):
        relative = path.relative_to(base).as_posix()
        match = _FRAME_FILE.match(relative)
        name, number = (match["name"], int(match["index"])) if match else (relative[:-4], 0)
        found.append((name, number, png.read(path)))
    if not found:
        raise AtlasError(f"No PNG frames found under {base}")
    return found


# -- packing -------------------------------------------------------------------

def _pow2(value: int) -> int:
    return 1 << max(0, (value - 1).bit_length())


def _shelf(sizes: list[tuple[int, int, int]], width: int, max_height: int, padding: int):
    """Pack `(id, w, h)` (already sorted tallest first) onto shelves. Returns
    placements `{id: (x, y)}`, the used height and the ids that did not fit."""
    placed: dict[int, tuple[int, int]] = {}
    left: list[int] = []
    x = y = shelf = bottom = 0
    for ident, w, h in sizes:
        if w > width or h > max_height:
            left.append(ident)
            continue
        if x + w > width:
            x, y, shelf = 0, y + shelf + padding, 0
        if y + h > max_height:
            left.append(ident)
            continue
        placed[ident] = (x, y)
        x += w + padding
        shelf = max(shelf, h)
        bottom = max(bottom, y + h)
    return placed, bottom, left


def pack_frames(items: list[tuple[str, int, "png.Image"]], basename: str, *, max_size: int = 2048,
                padding: int = 1, power_of_two: bool = True, format: str = "binary") -> tuple[Atlas, dict[str, "png.Image"]]:
    """Trim each frame to its non-transparent pixels and shelf-pack them onto
    as few sheets of at most `max_size` as it takes. Returns the atlas and
    `{sheet name: image}` (`basename.png`, or `basename0.png`, `basename1.png`...).
    A fully transparent frame becomes a 0x0 tile with no pixels. `format="text"`
    builds a Heaps text atlas: each page gets `size`, `format`, `filter`, `repeat`
    headers, and a name with a single frame 0 is written with `index: -1`."""
    if format not in _FORMATS:
        raise AtlasError(f"Unknown atlas format {format!r}")
    if not items:
        raise AtlasError("Nothing to pack")
    if not 0 < max_size <= _U16:
        raise AtlasError("max_size must be between 1 and 65535")
    entries = []  # (tile, trimmed image or None)
    for name, number, image in items:
        if image.width > _U16 or image.height > _U16:
            raise AtlasError(f"Frame {name!r} is larger than 65535 pixels")
        bounds = image.alpha_bounds()
        if bounds is None:
            entries.append((Tile(name, number, 0, 0, 0, 0, 0, 0, image.width, image.height), None))
            continue
        left, top, right, bottom = bounds
        entries.append((Tile(name, number, 0, 0, right - left, bottom - top, left, top, image.width, image.height),
                        image.crop(left, top, right - left, bottom - top)))
    pending = sorted((i for i, (_, pixels) in enumerate(entries) if pixels is not None),
                     key=lambda i: (-entries[i][0].h, -entries[i][0].w, i))
    for i in pending:
        tile = entries[i][0]
        if tile.w > max_size or tile.h > max_size:
            raise AtlasError(f"Frame {tile.name!r}[{tile.index}] trims to {tile.w}x{tile.h}, larger than max_size {max_size}")

    layouts: list[tuple[int, int, dict[int, tuple[int, int]]]] = []  # width, height, placements
    while pending:
        sizes = [(i, entries[i][0].w, entries[i][0].h) for i in pending]
        best = None
        width = _pow2(max(w for _, w, _ in sizes))
        while width <= _pow2(max_size):
            placed, bottom, left = _shelf(sizes, min(width, max_size), max_size, padding)
            if not left:
                height = _pow2(bottom) if power_of_two else bottom
                cost = (min(width, max_size) * height, max(width, height))
                if best is None or cost < best[0]:
                    best = (cost, min(width, max_size), height, placed)
            width *= 2
        if best is not None:
            _, width, height, placed = best
            layouts.append((width, height, placed))
            break
        placed, bottom, left = _shelf(sizes, max_size, max_size, padding)
        layouts.append((max_size, _pow2(bottom) if power_of_two else bottom, placed))
        pending = [i for i in pending if i in left]
    if not layouts:  # every frame was empty
        layouts.append((1, 1, {}))

    atlas = Atlas(format=format)
    images: dict[str, png.Image] = {}
    multiple = len(layouts) > 1
    for number, (width, height, placed) in enumerate(layouts):
        sheet = Sheet(f"{basename}{number}.png" if multiple else f"{basename}.png")
        if format == "text":
            sheet.props = [("size", f"{width},{height}"), *_TEXT_DEFAULT_PROPS]
        image = png.Image(width, height)
        for i in sorted(placed):
            tile, pixels = entries[i]
            tile.x, tile.y = placed[i]
            image.paste(pixels, tile.x, tile.y)
        for i in sorted(placed):
            sheet.tiles.append(entries[i][0])
        atlas.sheets.append(sheet)
        images[sheet.name] = image
    empties = [entries[i][0] for i, (_, pixels) in enumerate(entries) if pixels is None]
    atlas.sheets[0].tiles.extend(empties)
    # Keep the on-disk order stable and independent of packing order.
    for sheet in atlas.sheets:
        sheet.tiles.sort(key=lambda t: (t.name, t.index))
    if format == "text":
        counts: dict[str, int] = {}
        for _, tile in atlas.tiles():
            counts[tile.name] = counts.get(tile.name, 0) + 1
        for _, tile in atlas.tiles():
            tile.indexed = not (counts[tile.name] == 1 and tile.index == 0)
    return atlas, images


def pack_directory(directory: str | Path, basename: str, **options) -> tuple[Atlas, dict[str, "png.Image"]]:
    """`pack_frames` over every `name-index.png` below `directory`."""
    return pack_frames(read_frames(directory), basename, **options)
