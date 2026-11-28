#!/usr/bin/env python3
"""Regenerate `mods/dcmod/weapon_classes.json`: Dead Cells' weapon id -> class table.

    gen_weapon_classes.py [path/to/hlboot.dat] [-o mods/dcmod/weapon_classes.json]

The game builds a weapon from an item id in one hard-coded `switch`
(`tool.$Weapon.create`). `dcmod.weapons.define(..., base="NunchuckPan")` needs
to know which class `"NunchuckPan"` maps to, so this tool decompiles that
function once per game build and records the table, keyed by the SHA-256 of
the (unpatched) `hlboot.dat`. Other builds already in the file are kept, so
the file can carry several game versions. It also prints a ready-to-paste
`Build(...)` record for `mods/dcmod/builds.py` (see docs/dcmod-builds.md). Needs only the vendored crashlink
(no game running); takes about a minute.

Without a path it looks for the Steam install (`HLMOD_GAME_DIR` or the default
Linux location).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "vendor" / "crashlink"))

FORMAT = 1
DEFAULT_OUT = ROOT / "mods" / "dcmod" / "weapon_classes.json"
FUNCTION = "tool.$Weapon.create"
CASE = re.compile(r'case "([^"]+)":\s*return new ([\w.]+)\(o, i((?:, [^)]*)?)\);')


def default_hlboot() -> Path:
    game = os.environ.get("HLMOD_GAME_DIR")
    base = Path(game) if game else Path.home() / ".local/share/Steam/steamapps/common/Dead Cells"
    return base / "hlboot.dat"


def extract(path: Path) -> dict[str, list]:
    from crashlink import Bytecode
    from crashlink.decomp import IRFunction
    from crashlink.pseudo import pseudo

    code = Bytecode.from_path(str(path))
    matches = [f for f in code.functions if _name(code, f) == FUNCTION]
    if len(matches) != 1:
        raise SystemExit(f"expected exactly one {FUNCTION} in {path}, found {len(matches)}")
    text = pseudo(IRFunction(code, matches[0]))
    table: dict[str, list] = {}
    for item_id, class_name, extra in CASE.findall(text):
        args = [_literal(part.strip()) for part in extra.split(",") if part.strip()]
        table[item_id] = [class_name, *args]
    if len(table) < 50:
        raise SystemExit(f"only {len(table)} weapon cases found in {FUNCTION}: the decompiler output changed shape")
    return dict(sorted(table.items()))


def _name(code, function) -> str:
    return code.full_func_name(function)


def _literal(text: str):
    return {"true": True, "false": False}.get(text, int(text) if re.fullmatch(r"-?\d+", text) else text)


def render(document: dict) -> str:
    """JSON with one weapon per line, so the file diffs and reads well."""
    builds = []
    for sha, build in sorted(document["builds"].items()):
        rows = ",\n".join(f"   {json.dumps(k)}: {json.dumps(v)}" for k, v in sorted(build["weapons"].items()))
        builds.append(f' {json.dumps(sha)}: {{"source": {json.dumps(build.get("source", ""))}, "weapons": {{\n{rows}\n }}}}')
    return f'{{"format": {document["format"]}, "builds": {{\n' + ",\n".join(builds) + "\n}}\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("hlboot", nargs="?", type=Path, default=None)
    parser.add_argument("-o", "--output", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    path = args.hlboot or default_hlboot()
    if not path.is_file():
        raise SystemExit(f"no bytecode at {path}; pass the path to the game's hlboot.dat")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    table = extract(path)
    document = {"format": FORMAT, "builds": {}}
    if args.output.is_file():
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        if previous.get("format") == FORMAT:
            document = previous
    document["builds"][sha] = {"source": path.name, "weapons": table}
    args.output.write_text(render(document), encoding="utf-8")
    print(f"{args.output}: {len(table)} weapon ids for build {sha[:12]}")
    print(f"\nPaste into BUILDS in mods/dcmod/builds.py (fill in version/date/git; list only the "
          f"features you checked on this build):\n\n"
          f'    Build("{sha}", "steam-<version> (git <hash>)", version="", date="", git="",\n'
          f'          verified=frozenset({{"weapon_table"}})),\n')
    print('Features: hooks (every hook resolves), weapon_table (just generated), predictable_stamp '
          '(needs the build\'s getPakStampHash value in hooks.py).')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
