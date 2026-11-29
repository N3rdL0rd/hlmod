#!/usr/bin/env python3
"""Offline Heaps resource tooling: `.pak` archives, CastleDB files, texture atlases, colour-swap palettes.

    res.py pak list res.pak ['*.cdb']
    res.py pak unpack res.pak out_dir ['atlas/*']
    res.py pak pack my_assets mod.pak [--stamp-from res.pak] [--wide]
    res.py pak merge merged.pak base.pak mod_a.pak mod_b.pak [--wide]   (later wins)
    res.py pak verify res.pak
    res.py cdb diff base.cdb modified.cdb -o patch.json        (a heaps.cdb patch document)
    res.py cdb apply base.cdb patch.json -o patched.cdb        (columns / props / create / drop / remove / modify / edit / add; fields removed with {"$remove": true})
    res.py atlas info res.pak:atlas/Rat.atlas
    res.py atlas unpack res.pak:atlas/Rat.atlas out_dir [--sheets DIR]  (untrimmed frames: out_dir/<tile>-<index>.png)
    res.py atlas pack frames_dir out/myIcon.atlas [--max-size 2048] [--padding 1] [--format text]  (also writes the sheet PNG(s))
    res.py atlas to-json Rat.atlas -o Rat.json   /   res.py atlas from-json Rat.json -o Rat.atlas
    res.py colorswap decode res.pak:atlas/Imp_default_s.png -o Imp.json   (palette PNG -> JSON)
    res.py colorswap encode Imp.json -o Imp_default_s.png
    res.py colorswap sheet-decode palette.png sheet.png... -o out_dir   (index sheet -> real colours)
    res.py colorswap sheet-encode sheet.png... -o out_dir [--palette-out p.png]   (real colours -> index sheet + palette)
    res.py colorswap cdb res.pak:data.cdb [-o swaps.json]   (mob.colorSwaps as #rrggbb)

`pak` sources may be `res.pak:inner/path` wherever a file is expected. Sheets
are decoded with the standard library; add `--pillow` to use an installed
Pillow (faster on big sheets).

Uses the same `mods/heaps/pak.py` and `cdb.py` the runtime does, loaded by
path so no game (and no native `hlmod` module) is needed. `base.cdb` may also
be `res.pak:data.cdb` to read a file straight out of an archive.
"""

import argparse
import importlib.util
import json
import sys
from pathlib import Path

HEAPS = Path(__file__).resolve().parents[1] / "mods" / "heaps"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"heaps_{name}", HEAPS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


png = _load("png")
pak = _load("pak")
cdb = _load("cdb")
atlas = _load("atlas")
colorswap = _load("colorswap")


def read_bytes(spec: str) -> bytes:
    """A file, or `archive.pak:inner/path` straight out of an archive."""
    archive, separator, inner = spec.partition(":")
    if separator and archive.endswith(".pak"):
        with pak.PakFile.open(archive) as source:
            return source.read(inner)
    return Path(spec).read_bytes()


def read_cdb(spec: str):
    return cdb.CastleDB.loads(read_bytes(spec))


def read_png(spec: str, pillow: bool = False):
    return png.decode(read_bytes(spec), pillow=pillow)


def write_json(path: str | None, document) -> None:
    text = json.dumps(document, indent=2, ensure_ascii=False)
    if path:
        Path(path).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


def run_atlas(args) -> int:
    if args.command == "from-json":
        index = atlas.Atlas.from_dict(json.loads(Path(args.input).read_text(encoding="utf-8")))
        Path(args.output).write_bytes(index.dumps())
        return 0
    if args.command == "pack":
        index, sheets = atlas.pack_directory(args.directory, Path(args.output).stem, max_size=args.max_size,
                                             padding=args.padding, format=args.format)
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        for name, image in sheets.items():
            png.write(out.parent / name, image, filter="up")
        out.write_bytes(index.dumps())
        count = sum(len(sheet.tiles) for sheet in index.sheets)
        print(f"Packed {count} frames into {out} + {', '.join(sheets)}")
        return 0
    index = atlas.Atlas.loads(read_bytes(args.atlas))
    if args.command == "to-json":
        write_json(args.output, index.to_dict())
    elif args.command == "info":
        print(f"format: {index.format}")
        for sheet in index.sheets:
            print(f"{sheet.name}: {len(sheet.tiles)} tiles")
        names = index.animations()
        print(f"{len(names)} sprites, {sum(len(v) for v in names.values())} frames")
        for problem in index.validate():
            print(f"warning: {problem}")
    else:  # unpack
        archive, separator, inner = args.atlas.partition(":")
        in_pak = separator and archive.endswith(".pak")

        def load_sheet(name: str):
            if args.sheets:
                return png.read(Path(args.sheets) / name, pillow=args.pillow)
            if in_pak:
                folder = Path(inner).parent.as_posix()
                return read_png(f"{archive}:{name if folder == '.' else folder + '/' + name}", args.pillow)
            return png.read(Path(args.atlas).parent / name, pillow=args.pillow)

        written = atlas.unpack(index, load_sheet, args.directory)
        print(f"Wrote {len(written)} frames to {args.directory}")
    return 0


def run_colorswap(args) -> int:
    if args.command == "decode":
        write_json(args.output, colorswap.Palette.from_png(read_png(args.palette)).to_dict())
    elif args.command == "encode":
        palette = colorswap.Palette.from_dict(json.loads(Path(args.input).read_text(encoding="utf-8")))
        Path(args.output).write_bytes(palette.to_png_bytes())
    elif args.command == "cdb":
        swaps = colorswap.swaps_from_cdb(read_cdb(args.cdb)["mob"].data["lines"])
        write_json(args.output, swaps)
        print(f"{len(swaps)} mobs with colour swaps", file=sys.stderr)
    elif args.command == "sheet-decode":
        palette = colorswap.Palette.from_png(read_png(args.palette))
        out = Path(args.output)
        out.mkdir(parents=True, exist_ok=True)
        for sheet in args.sheets:
            png.write(out / Path(sheet.rpartition(":")[2]).name,
                      colorswap.decode_sheet(read_png(sheet, args.pillow), palette), filter="up")
    else:  # sheet-encode
        sheets = [read_png(sheet, args.pillow) for sheet in args.sheets]
        palette = (colorswap.Palette.from_png(read_png(args.palette)) if args.palette
                   else colorswap.generate_palette(sheets, args.width))
        out = Path(args.output)
        out.mkdir(parents=True, exist_ok=True)
        for spec, sheet in zip(args.sheets, sheets):
            png.write(out / Path(spec.rpartition(":")[2]).name, colorswap.encode_sheet(sheet, palette), filter="up")
        if not args.palette:
            (Path(args.palette_out) if args.palette_out else out / "palette.png").write_bytes(palette.to_png_bytes())
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    groups = parser.add_subparsers(dest="group", required=True)

    pak_parser = groups.add_parser("pak").add_subparsers(dest="command", required=True)
    command = pak_parser.add_parser("list")
    command.add_argument("file")
    command.add_argument("pattern", nargs="?")
    command = pak_parser.add_parser("unpack")
    command.add_argument("file")
    command.add_argument("directory")
    command.add_argument("pattern", nargs="?")
    command = pak_parser.add_parser("pack")
    command.add_argument("directory")
    command.add_argument("file")
    command.add_argument("--stamp-from", metavar="PAK")
    command.add_argument("--wide", action="store_true", help="allow paks past 2 GiB (64-bit offsets; the game cannot load them)")
    command = pak_parser.add_parser("merge")
    command.add_argument("output")
    command.add_argument("inputs", nargs="+")
    command.add_argument("--wide", action="store_true", help="allow paks past 2 GiB (64-bit offsets; the game cannot load them)")
    command = pak_parser.add_parser("verify")
    command.add_argument("file")

    cdb_parser = groups.add_parser("cdb").add_subparsers(dest="command", required=True)
    command = cdb_parser.add_parser("diff")
    command.add_argument("base")
    command.add_argument("modified")
    command.add_argument("-o", "--output", required=True)
    command = cdb_parser.add_parser("apply")
    command.add_argument("base")
    command.add_argument("patch")
    command.add_argument("-o", "--output", required=True)

    atlas_parser = groups.add_parser("atlas", help="binary (BATL) and Heaps text .atlas files").add_subparsers(dest="command", required=True)
    command = atlas_parser.add_parser("info")
    command.add_argument("atlas")
    command = atlas_parser.add_parser("unpack", help="slice the sheets into untrimmed per-frame PNGs")
    command.add_argument("atlas")
    command.add_argument("directory")
    command.add_argument("--sheets", metavar="DIR", help="where the sheet PNGs are (default: next to the atlas / in its pak folder)")
    command.add_argument("--pillow", action="store_true", help="decode with Pillow if installed")
    command = atlas_parser.add_parser("pack", help="trim + pack name-index.png frames into an .atlas and sheet PNG(s)")
    command.add_argument("directory")
    command.add_argument("output", help="the .atlas to write; sheets go next to it")
    command.add_argument("--max-size", type=int, default=2048)
    command.add_argument("--padding", type=int, default=1)
    command.add_argument("--format", choices=("binary", "text"), default="binary", help="index format to write (default: binary)")
    command = atlas_parser.add_parser("to-json")
    command.add_argument("atlas")
    command.add_argument("-o", "--output")
    command = atlas_parser.add_parser("from-json")
    command.add_argument("input")
    command.add_argument("-o", "--output", required=True)

    swap_parser = groups.add_parser("colorswap", help="colour-swap palettes").add_subparsers(dest="command", required=True)
    command = swap_parser.add_parser("decode", help="palette PNG -> JSON")
    command.add_argument("palette")
    command.add_argument("-o", "--output")
    command = swap_parser.add_parser("encode", help="JSON -> palette PNG")
    command.add_argument("input")
    command.add_argument("-o", "--output", required=True)
    command = swap_parser.add_parser("sheet-decode", help="index sheets + palette -> real-colour sheets")
    command.add_argument("palette")
    command.add_argument("sheets", nargs="+")
    command.add_argument("-o", "--output", required=True, metavar="DIR")
    command.add_argument("--pillow", action="store_true")
    command = swap_parser.add_parser("sheet-encode", help="real-colour sheets -> index sheets (+ a generated palette)")
    command.add_argument("sheets", nargs="+")
    command.add_argument("-o", "--output", required=True, metavar="DIR")
    command.add_argument("--palette", help="use this palette PNG instead of generating one")
    command.add_argument("--palette-out", help="where to write the generated palette (default DIR/palette.png)")
    command.add_argument("--width", type=int, help="palette columns when generating (default: all colours in one row, max 256)")
    command.add_argument("--pillow", action="store_true")
    command = swap_parser.add_parser("cdb", help="list mob.colorSwaps from data.cdb")
    command.add_argument("cdb")
    command.add_argument("-o", "--output")

    args = parser.parse_args()
    if args.group == "atlas":
        return run_atlas(args)
    if args.group == "colorswap":
        return run_colorswap(args)
    if args.group == "pak":
        if args.command == "list":
            with pak.PakFile.open(args.file) as source:
                for path in source.paths(args.pattern):
                    print(path)
        elif args.command == "unpack":
            with pak.PakFile.open(args.file) as source:
                print(f"Extracted {source.extract(args.directory, args.pattern)} files")
        elif args.command == "pack":
            archive = pak.PakFile.from_dir(args.directory)
            if args.stamp_from:
                with pak.PakFile.open(args.stamp_from) as source:
                    archive.stamp = source.stamp
            archive.write(args.file, wide=args.wide)
            print(f"Packed {len(archive)} files into {args.file}")
        elif args.command == "merge":
            merged = pak.PakFile()
            sources = [pak.PakFile.open(path) for path in args.inputs]
            try:
                merged.stamp = sources[0].stamp
                for source in sources:
                    merged.merge(source)
                merged.write(args.output, wide=args.wide)
            finally:
                for source in sources:
                    source.close()
            print(f"Merged {len(sources)} paks ({len(merged)} files) into {args.output}")
        elif args.command == "verify":
            with pak.PakFile.open(args.file) as source:
                bad = source.verify()
            for path in bad:
                print(f"checksum mismatch: {path}")
            return 1 if bad else 0
    else:
        if args.command == "diff":
            patch = read_cdb(args.base).diff(read_cdb(args.modified))
            Path(args.output).write_text(json.dumps(patch, indent=2, ensure_ascii=False), encoding="utf-8")
            total = sum(len(v.get("add", [])) + len(v.get("modify", {})) + len(v.get("remove", []))
                        + sum(len(steps) for steps in v.get("edit", {}).values()) + len(v.get("columns", []))
                        + sum(key in v for key in ("create", "drop", "props", "separators")) for v in patch.values())
            print(f"{total} changes across {len(patch)} sheets")
        else:
            db = read_cdb(args.base)
            db.apply(json.loads(Path(args.patch).read_text(encoding="utf-8")))
            db.save(args.output)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (pak.PakError, atlas.AtlasError, colorswap.ColorswapError, png.PngError, cdb.CdbError, OSError, KeyError) as error:
        raise SystemExit(f"error: {error}")
