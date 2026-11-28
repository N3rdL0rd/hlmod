#!/usr/bin/env python3
"""Offline Heaps resource tooling: `.pak` archives and CastleDB files.

    res.py pak list res.pak ['*.cdb']
    res.py pak unpack res.pak out_dir ['atlas/*']
    res.py pak pack my_assets mod.pak [--stamp-from res.pak]
    res.py pak merge merged.pak base.pak mod_a.pak mod_b.pak   (later wins)
    res.py pak verify res.pak
    res.py cdb diff base.cdb modified.cdb -o patch.json        (a heaps.cdb patch document)
    res.py cdb apply base.cdb patch.json -o patched.cdb        (add / modify / edit / remove; fields removed with {"$remove": true})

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


pak = _load("pak")
cdb = _load("cdb")


def read_cdb(spec: str):
    archive, separator, inner = spec.partition(":")
    if separator and archive.endswith(".pak"):
        with pak.PakFile.open(archive) as source:
            return cdb.CastleDB.loads(source.read(inner))
    return cdb.CastleDB.load(spec)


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
    command = pak_parser.add_parser("merge")
    command.add_argument("output")
    command.add_argument("inputs", nargs="+")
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

    args = parser.parse_args()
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
            archive.write(args.file)
            print(f"Packed {len(archive)} files into {args.file}")
        elif args.command == "merge":
            merged = pak.PakFile()
            sources = [pak.PakFile.open(path) for path in args.inputs]
            try:
                merged.stamp = sources[0].stamp
                for source in sources:
                    merged.merge(source)
                merged.write(args.output)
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
                        + sum(len(steps) for steps in v.get("edit", {}).values()) for v in patch.values())
            print(f"{total} changes across {len(patch)} sheets")
        else:
            db = read_cdb(args.base)
            db.apply(json.loads(Path(args.patch).read_text(encoding="utf-8")))
            db.save(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
