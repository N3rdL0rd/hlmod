"""Heaps resource tooling: the standard-library PNG codec, Dead Cells atlases
and colour-swap palettes (pure Python, loaded by file path like the pak/CDB
models). Real-data tests skip when the Steam `res.pak` is absent."""

import importlib.util
import random
import struct
import sys
import unittest
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
REAL_PAK = Path.home() / ".local/share/Steam/steamapps/common/Dead Cells/res.pak"


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# `heaps_png` is the name atlas.py / colorswap.py look for when loaded by path.
png = _load("heaps_png", "mods/heaps/png.py")
pak = _load("heaps_pak_res_test", "mods/heaps/pak.py")
atlas = _load("heaps_atlas", "mods/heaps/atlas.py")
colorswap = _load("heaps_colorswap", "mods/heaps/colorswap.py")


def random_image(rng, width, height, opaque_box=None):
    """Random RGBA pixels; transparent (0,0,0,0) outside `opaque_box` (x, y, w, h)."""
    image = png.Image(width, height)
    left, top, w, h = opaque_box or (0, 0, width, height)
    for y in range(top, top + h):
        for x in range(left, left + w):
            offset = (y * width + x) * 4
            image.data[offset:offset + 4] = bytes((rng.randrange(256), rng.randrange(256), rng.randrange(256), rng.randrange(1, 256)))
    return image


def make_png(width, height, ctype, depth, rows, palette=None, transparency=None, interlace=0, raw=False):
    """Hand-built PNG from already packed scanlines (so the tests do not use the encoder)."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    body = b"".join(rows) if raw else b"".join(b"\0" + row for row in rows)
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, ctype, 0, 0, interlace))
    if palette:
        out += chunk(b"PLTE", palette)
    if transparency:
        out += chunk(b"tRNS", transparency)
    return out + chunk(b"IDAT", zlib.compress(body)) + chunk(b"IEND", b"")


def reference_filter(kind, row, previous, bpp):
    """Straightforward PNG forward filters (the spec's formulas)."""
    out = bytearray()
    for i, value in enumerate(row):
        a = row[i - bpp] if i >= bpp else 0
        b = previous[i]
        c = previous[i - bpp] if i >= bpp else 0
        if kind == 0:
            predictor = 0
        elif kind == 1:
            predictor = a
        elif kind == 2:
            predictor = b
        elif kind == 3:
            predictor = (a + b) // 2
        else:
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            predictor = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
        out.append((value - predictor) & 255)
    return bytes([kind]) + bytes(out)


class PngTests(unittest.TestCase):
    def test_encoder_round_trips_every_filter(self):
        image = random_image(random.Random(1), 13, 7)
        for name in ("none", "sub", "up"):
            self.assertEqual(png.decode(png.encode(image, filter=name)), image, name)

    def test_decoder_handles_all_five_filters(self):
        rng = random.Random(2)
        width, height = 9, 6
        pixels = [bytes(rng.randrange(256) for _ in range(width * 4)) for _ in range(height)]
        for kind in range(5):
            previous = bytes(width * 4)
            filtered = []
            for row in pixels:
                filtered.append(reference_filter(kind, row, previous, 4))
                previous = row
            data = make_png(width, height, 6, 8, filtered, raw=True)
            self.assertEqual(png.decode(data).data, b"".join(pixels), f"filter {kind}")

    def test_other_colour_types_become_rgba(self):
        # 2-bit indexed with tRNS: indices 0,1,2,3 in one row.
        indexed = make_png(4, 1, 3, 2, [bytes([0b00011011])], palette=bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 9, 9, 9]), transparency=b"\x80\xff")
        self.assertEqual(png.decode(indexed).data, bytes([255, 0, 0, 128, 0, 255, 0, 255, 0, 0, 255, 255, 9, 9, 9, 255]))
        grey1 = make_png(8, 1, 0, 1, [bytes([0b10100000])])
        self.assertEqual(png.decode(grey1).data[::4], bytes([255, 0, 255, 0, 0, 0, 0, 0]))
        grey_alpha = make_png(2, 1, 4, 8, [bytes([10, 200, 20, 100])])
        self.assertEqual(png.decode(grey_alpha).data, bytes([10, 10, 10, 200, 20, 20, 20, 100]))
        rgb16 = make_png(1, 1, 2, 16, [bytes([1, 99, 2, 99, 3, 99])])
        self.assertEqual(png.decode(rgb16).data, bytes([1, 2, 3, 255]))

    def test_bad_files_are_refused(self):
        good = png.encode(png.Image(2, 2))
        with self.assertRaises(png.PngError):
            png.decode(b"GIF89a" + b"\0" * 20)
        corrupt = bytearray(good)
        corrupt[20] ^= 1  # inside IHDR
        with self.assertRaises(png.PngError):
            png.decode(bytes(corrupt))
        with self.assertRaises(png.PngError):
            png.decode(good[:40])
        with self.assertRaises(png.PngError):
            png.decode(make_png(1, 1, 6, 8, [b"\0\0\0\0"], interlace=1))

    def test_image_operations(self):
        image = png.Image(4, 3)
        sprite = png.Image(2, 2, bytes(range(1, 17)))
        image.paste(sprite, 1, 1)
        self.assertEqual(image.crop(1, 1, 2, 2), sprite)
        self.assertEqual(image.alpha_bounds(), (1, 1, 3, 3))
        self.assertIsNone(png.Image(3, 3).alpha_bounds())
        image.paste(sprite, 3, 2)  # clipped to one pixel
        self.assertEqual(image.pixel(3, 2), (1, 2, 3, 4))
        with self.assertRaises(png.PngError):
            image.crop(3, 2, 2, 2)


def sprite_set(rng):
    """Frames with different trims, an empty frame and two animations."""
    return [
        ("hero/idle", 0, random_image(rng, 20, 24, (3, 5, 9, 11))),
        ("hero/idle", 1, random_image(rng, 20, 24, (4, 5, 9, 12))),
        ("hero/run", 0, random_image(rng, 20, 24, (0, 0, 20, 24))),
        ("spark", 0, random_image(rng, 16, 16, (7, 7, 1, 1))),
        ("blank", 0, png.Image(8, 8)),
    ]


class AtlasTests(unittest.TestCase):
    def test_binary_layout_and_round_trip(self):
        raw = (b"BATL" + b"\x08Rat0.png" + b"\x03atk" + struct.pack("<9H", 2, 340, 783, 40, 44, 49, 38, 160, 160)
               + b"\x00" + b"\x00")
        index = atlas.Atlas.loads(raw)
        tile = index.sheets[0].tiles[0]
        self.assertEqual((index.sheets[0].name, tile.name, tile.index, tile.x, tile.w, tile.dx, tile.frame_w),
                         ("Rat0.png", "atk", 2, 340, 40, 49, 160))
        self.assertEqual(index.dumps(), raw)
        self.assertEqual(atlas.Atlas.from_dict(index.to_dict()), index)

    def test_long_names_and_limits(self):
        long = "n" * 300
        index = atlas.Atlas([atlas.Sheet("s.png", [atlas.Tile(long, 0, 0, 0, 1, 1, 0, 0, 1, 1)])])
        data = index.dumps()
        self.assertIn(b"\xff" + struct.pack("<H", 300), data)
        self.assertEqual(atlas.Atlas.loads(data), index)
        for bad in (atlas.Tile("x", 0, 70000, 0, 1, 1, 0, 0, 1, 1), atlas.Tile("", 0, 0, 0, 1, 1, 0, 0, 1, 1)):
            with self.assertRaises(atlas.AtlasError):
                atlas.Atlas([atlas.Sheet("s.png", [bad])]).dumps()
        for broken in (b"\xff\xfe\x00", data[:-5], data + b"\x01"):
            with self.assertRaises(atlas.AtlasError):
                atlas.Atlas.loads(broken)

    def test_unpack_then_pack_gives_pixel_identical_frames(self):
        rng = random.Random(7)
        frames = sprite_set(rng)
        built, sheets = atlas.pack_frames(frames, "hero")
        with TemporaryDirectory() as directory:
            written = atlas.unpack(built, sheets, directory)
            self.assertIn("hero/idle-1.png", written)
            repacked, resheets = atlas.pack_directory(directory, "again")
        before = {(n, i): image.normalized() for n, i, image in frames}
        after = {(t.name, t.index): image.normalized() for t, image in atlas.frames(repacked, resheets)}
        self.assertEqual(after, before)
        trimmed = {(t.name, t.index): t for _, t in repacked.tiles()}
        self.assertEqual((trimmed["hero/idle", 0].dx, trimmed["hero/idle", 0].dy, trimmed["hero/idle", 0].w, trimmed["hero/idle", 0].h),
                         (3, 5, 9, 11))
        self.assertEqual(trimmed["hero/idle", 0].frame_w, 20)
        self.assertEqual((trimmed["blank", 0].w, trimmed["blank", 0].h), (0, 0))
        self.assertEqual(list(resheets), ["again.png"])
        self.assertEqual(repacked.validate(resheets), [])

    def test_tiles_never_overlap_and_sheets_split_at_max_size(self):
        rng = random.Random(3)
        items = [(f"t{i}", 0, random_image(rng, 12, 10)) for i in range(40)]
        built, sheets = atlas.pack_frames(items, "many", max_size=32, padding=1)
        self.assertGreater(len(sheets), 1)
        self.assertEqual(sorted(sheets), [f"many{i}.png" for i in range(len(sheets))])
        for sheet in built.sheets:
            image = sheets[sheet.name]
            self.assertLessEqual(max(image.width, image.height), 32)
            taken = set()
            for tile in sheet.tiles:
                cells = {(x, y) for x in range(tile.x, tile.x + tile.w) for y in range(tile.y, tile.y + tile.h)}
                self.assertFalse(cells & taken)
                taken |= cells
        self.assertEqual(sum(len(s.tiles) for s in built.sheets), 40)
        recovered = {t.name: image for t, image in atlas.frames(built, sheets)}
        self.assertTrue(all(recovered[name] == image for name, _, image in items))
        with self.assertRaises(atlas.AtlasError):
            atlas.pack_frames([("big", 0, random_image(rng, 40, 4))], "x", max_size=32)

    def test_duplicate_tile_keys_get_distinct_files(self):
        index = atlas.Atlas([atlas.Sheet("s.png", [atlas.Tile("a", 0, 0, 0, 1, 1, 0, 0, 1, 1),
                                                   atlas.Tile("a", 0, 1, 0, 1, 1, 0, 0, 1, 1)])])
        sheet = png.Image(2, 1, bytes([1, 1, 1, 255, 2, 2, 2, 255]))
        with TemporaryDirectory() as directory:
            self.assertEqual(atlas.unpack(index, {"s.png": sheet}, directory), ["a-0.png", "a-0+1.png"])
            repacked, _ = atlas.pack_directory(directory, "r")
        self.assertEqual([(t.name, t.index) for _, t in repacked.tiles()], [("a", 0), ("a", 0)])

    def test_frame_clips_pixels_that_overflow_the_frame(self):
        tile = atlas.Tile("o", 0, 0, 0, 2, 1, 1, 0, 2, 1)  # 1 px overflow to the right
        sheet = png.Image(2, 1, bytes([1, 1, 1, 255, 2, 2, 2, 255]))
        self.assertEqual(atlas.frame(tile, sheet).data, bytes([0, 0, 0, 0, 1, 1, 1, 255]))
        self.assertEqual(len(atlas.Atlas([atlas.Sheet("s", [tile])]).validate()), 1)


    TEXT = (b"\npage.png\nsize: 32,16\nformat: RGBA8888\nfilter: Nearest,Nearest\nrepeat: none\n"
            b"walk\n  rotate: false\n  xy: 1, 2\n  size: 4, 3\n  orig: 8, 10\n  offset: 2, 5\n  index: 0\n"
            b"walk\n  rotate: false\n  xy: 6, 2\n  size: 4, 3\n  orig: 8, 10\n  offset: 2, 5\n  index: 1\n"
            b"gem\n  rotate: false\n  xy: 0, 0\n  size: 1, 1\n  orig: 1, 1\n  offset: 0, 0\n  index: -1\n")

    def test_text_atlas_parses_like_heaps_and_round_trips_byte_for_byte(self):
        index = atlas.Atlas.loads(self.TEXT)
        self.assertEqual(index.format, "text")
        sheet = index.sheets[0]
        self.assertEqual((sheet.name, sheet.declared_size()), ("page.png", (32, 16)))
        walk, _, gem = sheet.tiles
        # offset y is measured from the bottom: dy = orig_h - (h + offset_y)
        self.assertEqual((walk.index, walk.x, walk.w, walk.dx, walk.dy, walk.frame_h), (0, 1, 4, 2, 2, 10))
        self.assertEqual((gem.index, gem.indexed), (0, False))
        self.assertEqual(index.dumps(), self.TEXT)
        self.assertEqual(atlas.Atlas.from_dict(index.to_dict()), index)
        self.assertEqual(atlas.Atlas.from_dict(index.to_dict()).dumps(), self.TEXT)

    def test_text_atlas_layout_variants_are_kept_and_leniency_is_normalised(self):
        crlf = b"p.png\r\nsize: 2,2\r\na\r\n\txy: 0, 0\r\n\tsize: 1, 1\r\n\torig: 1, 1\r\n\toffset: 0, 0\r\n\tindex: 3\r\n\r\n\r\n"
        index = atlas.Atlas.loads(crlf)
        self.assertEqual((index.newline, index.indent, index.sheets[0].blank_before), ("\r\n", "\t", 0))
        self.assertEqual(index.sheets[0].tiles[0].index, 3)
        # no rotate line, a stray unknown property, "index: -5" (Heaps clamps to 0): rewritten canonically
        lenient = (b"p.png\nsize: 2,2\nfoo\n xy:0, 0\n size: 1, 1\n")
        again = atlas.Atlas.loads(lenient.replace(b"xy:0", b"xy: 0") + b" orig: 1, 1\n offset: 0, 0\n index: -5\n bar: baz\n")
        tile = again.sheets[0].tiles[0]
        self.assertEqual((tile.index, tile.indexed, tile.extra), (0, False, (("bar", "baz"),)))
        self.assertEqual(again.dumps().decode(), "p.png\nsize: 2,2\nfoo\n rotate: false\n xy: 0, 0\n size: 1, 1\n"
                                                  " orig: 1, 1\n offset: 0, 0\n index: -1\n bar: baz\n")

    def test_text_atlas_errors_and_conversion(self):
        for broken in (b"", b"\n\n", b"p.png\nsize:2,2\n"):
            with self.assertRaises(atlas.AtlasError):
                atlas.Atlas.loads(broken)
        with self.assertRaises(atlas.AtlasError):
            atlas.Atlas.loads(b"p.png\nsize: 2,2\na\n bounds: 0,0,1,1\n")
        index = atlas.Atlas.loads(self.TEXT)
        binary = atlas.Atlas.loads(index.dumps("binary"))
        self.assertEqual(binary.format, "binary")
        self.assertEqual([t.fields() for _, t in binary.tiles()], [t.fields() for _, t in index.tiles()])
        with self.assertRaises(atlas.AtlasError):
            binary.dumps("text")  # sheet size unknown
        back = atlas.Atlas.loads(binary.dumps("text", sheet_sizes={"page.png": (32, 16)}))
        self.assertEqual(back.sheets[0].declared_size(), (32, 16))
        self.assertEqual([t.fields() for _, t in back.tiles()], [t.fields() for _, t in index.tiles()])

    def test_text_atlas_unpack_pack_and_scaled_or_rotated_sheets(self):
        rng = random.Random(11)
        frames = sprite_set(rng)
        built, sheets = atlas.pack_frames(frames, "hero", format="text")
        self.assertEqual(built.format, "text")
        text = built.dumps()
        self.assertTrue(text.startswith(b"\nhero.png\nsize: "))
        self.assertIn(b"spark\n  rotate: false", text)
        self.assertIn(b"index: -1", text)
        parsed = atlas.Atlas.loads(text)
        self.assertEqual(parsed.dumps(), text)
        before = {(n, i): image.normalized() for n, i, image in frames}
        self.assertEqual({(t.name, t.index): image.normalized() for t, image in atlas.frames(parsed, sheets)}, before)
        with TemporaryDirectory() as directory:
            atlas.unpack(parsed, sheets, directory)
            repacked, resheets = atlas.pack_directory(directory, "again", format="text")
        self.assertEqual({(t.name, t.index): image.normalized() for t, image in atlas.frames(repacked, resheets)}, before)
        self.assertEqual(parsed.validate(sheets), [])
        wide = {name: png.Image(image.width * 2, image.height) for name, image in sheets.items()}
        with self.assertRaises(atlas.AtlasError):
            list(atlas.frames(parsed, wide))
        self.assertTrue(parsed.validate(wide))
        rotated = atlas.Atlas.loads(self.TEXT.replace(b"rotate: false", b"rotate: true", 1))
        self.assertTrue(rotated.validate())
        with self.assertRaises(atlas.AtlasError):
            list(atlas.frames(rotated, {"page.png": png.Image(32, 16)}))


@unittest.skipUnless(REAL_PAK.exists(), "Dead Cells res.pak not installed")
class RealAtlasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = pak.PakFile.open(REAL_PAK)

    @classmethod
    def tearDownClass(cls):
        cls.archive.close()

    def test_every_atlas_parses_and_rewrites_byte_for_byte(self):
        count = 0
        for path in self.archive.paths("atlas/*.atlas"):
            raw = self.archive.read(path)
            index = atlas.Atlas.loads(raw)
            self.assertEqual(index.dumps(), raw, path)
            self.assertEqual(atlas.Atlas.from_dict(index.to_dict()), index, path)
            self.assertEqual(atlas.Atlas.loads(index.dumps()), index, path)
            count += 1
        self.assertGreater(count, 100)

    def test_unpack_pack_round_trip_of_real_atlases(self):
        for name in ("Rat", "Imp"):
            index = atlas.Atlas.loads(self.archive.read(f"atlas/{name}.atlas"))
            sheets = {s.name: png.decode(self.archive.read(f"atlas/{s.name}")) for s in index.sheets}
            self.assertEqual(index.validate(sheets), [])
            original = [(t.name, t.index, image) for t, image in atlas.frames(index, sheets)]
            built, new_sheets = atlas.pack_frames(original, name)
            again = {(t.name, t.index): image.normalized() for t, image in atlas.frames(built, new_sheets)}
            self.assertEqual(again, {(n, i): image.normalized() for n, i, image in original}, name)
            self.assertEqual(len(again), sum(len(s.tiles) for s in index.sheets), name)


def small_palette():
    return colorswap.Palette(4, 2, [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (1, 2, 3, 4),
                                    (9, 9, 9, 255), (8, 8, 8, 255), (7, 7, 7, 255), (0, 0, 0, 0)])


class ColorswapTests(unittest.TestCase):
    def test_game_cell_centres(self):
        # Observed in the shipped sheets: one row -> G 127, 32 columns -> R 4, 12, 20...
        self.assertEqual([colorswap._centre(0, 1)], [127])
        self.assertEqual([colorswap._centre(i, 32) for i in range(3)], [4, 12, 20])
        self.assertEqual([colorswap._centre(i, 8) for i in (0, 2, 4)], [16, 80, 143])
        for size in (1, 2, 3, 7, 8, 32, 255, 256):
            palette = colorswap.Palette(size, 1, [(i, 0, 0, 255) for i in range(size)])
            for cell in range(size):
                self.assertEqual(palette.column_row(colorswap._centre(cell, size), 127), (cell, 0))

    def test_palette_json_and_png_round_trip(self):
        palette = small_palette()
        self.assertEqual(colorswap.Palette.from_dict(palette.to_dict()), palette)
        self.assertEqual(palette.to_dict()["rows"][0][3], "#01020304")
        again = colorswap.Palette.from_png(png.decode(palette.to_png_bytes()))
        self.assertEqual(again, palette)
        with self.assertRaises(colorswap.ColorswapError):
            colorswap.Palette(300, 1, [(0, 0, 0, 0)] * 300)
        with self.assertRaises(colorswap.ColorswapError):
            colorswap.Palette.from_dict({"width": 2, "height": 1, "rows": [["#000000"]]})

    def test_sheet_decode_encode_round_trip(self):
        palette = small_palette()
        rng = random.Random(5)
        real = png.Image(8, 6)
        colours = [c for c in palette.colors if c[3] == 255]
        for i in range(8 * 6):
            if i % 5:
                real.data[i * 4:i * 4 + 4] = bytes(rng.choice(colours))
        indexed = colorswap.encode_sheet(real, palette)
        self.assertEqual(indexed.data[3::4][1], 255)
        self.assertNotEqual(indexed.data, real.data)
        self.assertEqual(colorswap.decode_sheet(indexed, palette), real)
        with self.assertRaises(colorswap.ColorswapError):
            colorswap.encode_sheet(png.Image(1, 1, bytes([5, 5, 5, 255])), palette)

    def test_generated_palette_covers_all_colours(self):
        image = png.Image(3, 1, bytes([1, 1, 1, 255, 2, 2, 2, 255, 1, 1, 1, 255]))
        palette = colorswap.generate_palette([image, png.Image(1, 1, bytes([3, 3, 3, 255]))], width=2)
        self.assertEqual((palette.width, palette.height), (2, 2))
        self.assertEqual(colorswap.decode_sheet(colorswap.encode_sheet(image, palette), palette), image)

    def test_cdb_swaps_round_trip(self):
        lines = [{"id": "Imp", "colorSwaps": []}, {"id": "Bee", "colorSwaps": [
            {"target": 10373678, "source": 1282193, "tolerance": 0.2}]}]
        swaps = colorswap.swaps_from_cdb(lines)
        self.assertEqual(swaps, {"Bee": [{"source": "#139091", "target": "#9e4a2e", "tolerance": 0.2}]})
        swaps["Imp"] = [{"source": "#000001", "target": "#ff0000", "tolerance": 0.1}]
        copy = [dict(line) for line in lines]
        colorswap.apply_swaps_to_cdb(copy, swaps)
        self.assertEqual(copy[0]["colorSwaps"], [{"target": 0xFF0000, "source": 1, "tolerance": 0.1}])
        self.assertEqual(copy[1], lines[1])
        with self.assertRaises(colorswap.ColorswapError):
            colorswap.apply_swaps_to_cdb(copy, {"Nope": []})


@unittest.skipUnless(REAL_PAK.exists(), "Dead Cells res.pak not installed")
class RealColorswapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = pak.PakFile.open(REAL_PAK)

    @classmethod
    def tearDownClass(cls):
        cls.archive.close()

    def test_every_shipped_palette_round_trips(self):
        names = list(self.archive.paths("atlas/*_s.png"))
        self.assertGreater(len(names), 200)
        different = []
        for name in names:
            raw = self.archive.read(name)
            palette = colorswap.Palette.from_png(png.decode(raw))
            palette = colorswap.Palette.from_dict(palette.to_dict())
            rebuilt = palette.to_png_bytes()
            self.assertEqual(png.decode(rebuilt), png.decode(raw), name)  # pixels always identical
            if rebuilt != raw:
                different.append(name)
        # The game's encoder differs from zlib in a few deflate bytes for 5 palettes.
        self.assertLessEqual(len(different), 8, different)

    def test_real_sheet_decodes_to_palette_colours_and_re_encodes_identically(self):
        palette = colorswap.Palette.from_png(png.decode(self.archive.read("atlas/behemoth_default_s.png")))
        sheet = png.decode(self.archive.read("atlas/behemoth0.png"))
        real = colorswap.decode_sheet(sheet, palette)
        used = {tuple(real.data[i:i + 3]) for i in range(0, len(real.data), 4) if real.data[i + 3]}
        self.assertTrue(used <= {c[:3] for c in palette.colors})
        self.assertEqual(colorswap.encode_sheet(real, palette), sheet)

    def test_mob_colour_swaps_survive_a_json_round_trip(self):
        document = __import__("json").loads(self.archive.read("data.cdb"))
        lines = next(s for s in document["sheets"] if s["name"] == "mob")["lines"]
        swaps = colorswap.swaps_from_cdb(lines)
        self.assertGreater(len(swaps), 2)
        copy = [dict(line, colorSwaps=[]) if line.get("colorSwaps") else dict(line) for line in lines]
        colorswap.apply_swaps_to_cdb(copy, swaps)
        for original, rebuilt in zip(lines, copy):
            if original.get("colorSwaps"):
                self.assertEqual([(s["source"], s["target"], s["tolerance"]) for s in rebuilt["colorSwaps"]],
                                 [(s["source"], s["target"], s["tolerance"]) for s in original["colorSwaps"]])


if __name__ == "__main__":
    unittest.main()
