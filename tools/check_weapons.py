#!/usr/bin/env python3
"""Offline check of `dcmod.data.clone_weapon` / `dcmod.weapons.define` against the
real game data.

    check_weapons.py [res.pak] [--weapon ID ...] [-v]

Reads `data.cdb` out of the Dead Cells `res.pak` (default: the Steam install),
and for every weapon id that has an `item` row and a `weapon` row, registers
`clone_weapon(base, "ZZ_<base>")` through the same `heaps.cdb` patch machinery
the game uses (`register` -> `apply_patches`), re-parses the patched bytes, runs
`CastleDB.validate()` and compares the result with the unpatched data (whose own
problems are stale columns, not errors). Also exercises `weapons.define`'s data
side on a few representative weapons. Exit status 1 if any check fails.

No game, no native `hlmod` module: `heaps`/`dcmod` are loaded by path with a
stand-in for the resource-filesystem hook.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import copy
import importlib.util
import json
import logging
import sys
import types
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PAK = Path.home() / ".local/share/Steam/steamapps/common/Dead Cells/res.pak"
WEAPON_GROUPS = (4, 5, 6)
PREFIX = "ZZ_"

# Representative weapons for the `define` checks: melee, bow, shield, skill-like (extra constructor args).
DEFINE_SAMPLES = {"melee": "Rapier", "bow": "FastBow", "shield": "ParryShield", "skill": "GoldDiggerEvolved"}


class _Closable:
    def close(self) -> None:
        pass


@contextlib.contextmanager
def modules():
    """Yield `(cdb, data, weapons)`: the real `heaps/cdb.py`, `dcmod/data.py` and `dcmod/weapons.py`
    loaded under their package names with a fake `heaps.transform`, `sys.modules` restored afterwards."""
    names = ("heaps", "heaps.cdb", "dcmod", "dcmod.data", "dcmod.builds", "dcmod.weapons", "dcmod.lang")
    saved = {name: sys.modules.get(name) for name in names}
    added_path = str(ROOT / "mods")
    sys.path.insert(0, added_path)
    try:
        heaps = types.ModuleType("heaps")
        heaps.__path__ = [str(ROOT / "mods" / "heaps")]
        heaps.transform = lambda target, function: _Closable()
        heaps.invalidate_cache = lambda: None
        sys.modules["heaps"] = heaps
        dcmod = types.ModuleType("dcmod")
        dcmod.__path__ = [str(ROOT / "mods" / "dcmod")]
        sys.modules["dcmod"] = dcmod

        def load(name: str, relative: str):
            spec = importlib.util.spec_from_file_location(name, ROOT / relative)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            return module

        cdb = heaps.cdb = load("heaps.cdb", "mods/heaps/cdb.py")
        dcmod.data = load("dcmod.data", "mods/dcmod/data.py")
        dcmod.builds = load("dcmod.builds", "mods/dcmod/builds.py")
        dcmod.lang = load("dcmod.lang", "mods/dcmod/lang.py")
        dcmod.weapons = load("dcmod.weapons", "mods/dcmod/weapons.py")
        yield cdb, dcmod.data, dcmod.weapons
    finally:
        sys.path.remove(added_path)
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def read_data_cdb(pak_path: Path) -> bytes:
    spec = importlib.util.spec_from_file_location("check_weapons_pak", ROOT / "mods/heaps/pak.py")
    pak = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = pak
    spec.loader.exec_module(pak)
    with pak.PakFile.open(str(pak_path)) as source:
        return source.read("data.cdb")


@dataclass
class Report:
    checked: list[str] = field(default_factory=list)
    clean: list[str] = field(default_factory=list)
    failed: dict[str, list[str]] = field(default_factory=dict)
    baseline_problems: int = 0
    define_failures: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    linked: dict[str, list[str]] = field(default_factory=dict)   # base -> item ids its copied rows still point at
    warnings: list[str] = field(default_factory=list)       # what the game's log would have shown

    def fail(self, base: str, message: str) -> None:
        self.failed.setdefault(base, []).append(message)


def _name_keys(item: dict) -> list[str]:
    return [item[field] for field in ("name", "gameplayDesc", "ambiantDesc") if item.get(field)]


def _subsheet_columns(db, sheet_name: str) -> list[str]:
    return [c["name"] for c in db[sheet_name].columns if f"{sheet_name}@{c['name']}" in db]


def weapon_ids(db) -> list[str]:
    """Every weapon-sheet id that also has an item row, in sheet order."""
    return [str(line["item"]) for line in db["weapon"].lines if line.get("item") in db["item"]]


def new_problems(db, baseline: set, new: str, base: str) -> list:
    """Problems of `db` not in `baseline`, reading problems on line `new` as problems of `base` (a
    copy repeats its source's stale columns); computed independently of `CastleDB.new_problems`."""
    return [p for p in db.validate() if p not in baseline
            and not (p.key == new and dataclasses.replace(p, key=base) in baseline)]


def _apply(cdb, data_bytes: bytes, register) -> tuple[object, list]:
    """Register patches via `register()` (returns registrations), run the real `apply_patches`, return (db, registrations)."""
    cdb._cache.clear()
    registrations = register()
    try:
        patched = cdb.apply_patches(cdb.DEFAULT_TARGET, data_bytes)
    finally:
        for registration in registrations:
            registration.close()
    return cdb.CastleDB.loads(patched), registrations


def check_clone(cdb, data, data_bytes: bytes, base_db, baseline: set, base: str, report: Report) -> None:
    new = PREFIX + base
    logged = len(report.warnings)
    try:
        db, _ = _apply(cdb, data_bytes, lambda: [data.clone_weapon(base, new)])
    except Exception as error:  # noqa: BLE001
        report.fail(base, f"clone raised {type(error).__name__}: {error}")
        return
    before = len(report.failed.get(base, ()))
    for line in report.warnings[logged:]:
        report.fail(base, f"the game's log would warn: {line[:200]}")
    items, weapons = db["item"], db["weapon"]
    if new not in items:
        report.fail(base, "no item row after clone (patch silently dropped?)")
        return
    src, copy_ = base_db["item"][base], items[new]
    expected = {**copy.deepcopy(src), "id": new}
    if copy_ != expected:
        diff = sorted(k for k in set(expected) | set(copy_) if expected.get(k) != copy_.get(k))
        report.fail(base, f"item copy differs from source in {diff}")
    if items[base] != src:
        report.fail(base, "the source item row changed")
    if len(items) != len(base_db["item"]) + 1:
        report.fail(base, f"item sheet grew by {len(items) - len(base_db['item'])}, expected 1")
    if new not in weapons:
        report.fail(base, "no weapon row for the clone")
    else:
        if weapons[new] != {**copy.deepcopy(base_db["weapon"][base]), "item": new}:
            report.fail(base, "weapon copy differs from source")
        if sum(1 for line in weapons.lines if line.get("item") == new) != 1:
            report.fail(base, "weapon row not unique")
        if weapons[base] != base_db["weapon"][base]:
            report.fail(base, "the source weapon row changed")
        if len(weapons) != len(base_db["weapon"]) + 1:
            report.fail(base, "weapon sheet grew by more than one row")
    # Deep copy: nothing shared with the source (the serialised copy cannot alias, so check the in-memory path).
    # Group / tier / droppable consistency.
    group = copy_.get("group")
    if group != src.get("group"):
        report.fail(base, f"group {group!r} (source {src.get('group')!r})")
    if group not in WEAPON_GROUPS:
        report.notes.append(f"{base} is in item group {group!r} (not a weapon group): clones are not lootable as weapons")
    for column in ("tier1", "tier2", "droppable"):
        if copy_.get(column) != src.get(column):
            report.fail(base, f"{column} {copy_.get(column)!r} != source {src.get(column)!r}")
    # The clone must sit in the same separator group as the source.
    sheet = items
    titles, seps = sheet.groups, sheet.data.get("separators") or []

    def group_of(index: int) -> int:
        return sum(1 for s in seps if s <= index) - 1

    if titles and group_of(items.index_of(new)) != group_of(items.index_of(base)):
        report.fail(base, f"clone lands in separator group {group_of(items.index_of(new))}, source in {group_of(items.index_of(base))}")
    # Cross-links to other items (paired off-hand halves, legendary forms) are copied verbatim: they keep
    # pointing at the originals. Collected so the documentation stays honest.
    links = sorted({f"{where}={value}" for where, value in (
        (f"commonProps.{k}", copy_.get("commonProps", {}).get(k)) for k in ("item", "legendaryForm", "reqItem"))
        if isinstance(value, str) and value in items} | {
        f"props.item2={copy_['props']['item2']}" for _ in [0] if copy_.get("props", {}).get("item2") in items})
    if links:
        report.linked[base] = links
    # Sub-sheet payloads must be equal (deep) copies.
    for column in _subsheet_columns(base_db, "item"):
        if copy_.get(column) != src.get(column):
            report.fail(base, f"item@{column} differs from source")
    # Sub-sheet rows with a unique-id column would collide with their originals.
    # Validator problems introduced by the clone.
    after = db.validate()
    introduced = new_problems(db, baseline, new, base)
    # `Problem` carries the line key: the clone's own problems are the interesting ones, but any new one counts.
    for problem in introduced:
        kind = "dangling reference" if problem.kind == "dangling-ref" else "validator"
        report.fail(base, f"{kind}: {problem}")
    gone = baseline - set(after)
    if gone:
        report.fail(base, f"clone made {len(gone)} baseline problems disappear")
    # The clone repeats exactly its source's baseline problems (stale columns), no more.
    inherited = sorted(p.path for p in after if p.key == new)
    own = sorted(p.path for p in baseline if p.key == base and p.sheet in ("item", "weapon"))
    if inherited != own:
        report.fail(base, f"clone's problems {inherited} differ from the source's {own}")
    # Unique generated/inherited keys: the clone shares name/desc lang keys with its base (documented).
    if len({line["id"] for line in items.lines}) != len(items):
        report.fail(base, "duplicate item ids")
    if len(report.failed.get(base, ())) == before:
        report.clean.append(base)


def check_define(cdb, data, weapons, data_bytes: bytes, base_db, baseline: set, report: Report) -> None:
    table = json.loads((ROOT / "mods/dcmod/weapon_classes.json").read_text())
    sha = next(iter(table["builds"]))
    weapons._table_cache = table["builds"][sha]["weapons"]

    class Stub:
        def __init__(self, hero, item, *extra):
            self.args = (hero, item, *extra)

    weapons.resolve_class = lambda name: Stub
    mob = next((line["id"] for line in base_db["mob"].lines if "blueprints" in line), None) if "mob" in base_db else None

    def fail(label: str, message: str) -> None:
        report.define_failures.setdefault(label, []).append(message)

    for label, base in DEFINE_SAMPLES.items():
        if base not in weapons.classes():
            fail(label, f"sample id {base!r} is not in the weapon table")
            continue
        base_item = base_db["item"][base]
        for variant, kwargs in (
            ("default", {}),
            ("locked", dict(unlocked=False, drops=False, blueprint_from=[mob] if mob else [], blueprint_rarity="Rare")),
            ("texts+icon", dict(name="N", description="D", flavor="F", icon=("icons.png", 3, 4),
                                item={"cellCost": 7}, weapon={})),
        ):
            new = f"ZZD_{label}_{variant.split('+')[0]}"
            tag = f"{label}/{variant}"
            try:
                def register(new=new, base=base, kwargs=kwargs):
                    return [weapons.define(new, base, **kwargs)]
                cdb._cache.clear()
                registrations = register()
                try:
                    made = weapons._factories[new][0]("hero", "item")
                    extra = list(weapons.classes()[base][1:])
                    if list(made.args) != ["hero", "item", *extra]:
                        fail(tag, f"factory passes {made.args}, expected extra constructor args {extra}")
                    db = cdb.CastleDB.loads(cdb.apply_patches(cdb.DEFAULT_TARGET, data_bytes))
                finally:
                    for registration in registrations:
                        registration.close()
            except Exception as error:  # noqa: BLE001
                fail(tag, f"define raised {type(error).__name__}: {error}")
                weapons._factories.pop(new, None)
                continue
            finally:
                weapons._factories.pop(new, None)
                weapons._defined.pop(new, None)
            row = db["item"][new]
            if (base in base_db["weapon"]) != (new in db["weapon"]):
                fail(tag, "weapon row presence differs from the base's")
            tags = [weapons._tag_name(t) for t in row.get("tags", [])]
            if kwargs.get("unlocked", True):
                if row["cellCost"] != kwargs.get("item", {}).get("cellCost", 0):
                    fail(tag, f"cellCost {row['cellCost']} for an unlocked weapon")
                if "NeedManualUnlock" in tags:
                    fail(tag, "NeedManualUnlock tag kept on an unlocked weapon")
            else:
                if row["cellCost"] != base_item["cellCost"]:
                    fail(tag, "locked weapon lost its cellCost")
                if ("NeedManualUnlock" in tags) != ("NeedManualUnlock" in [weapons._tag_name(t) for t in base_item.get("tags", [])]):
                    fail(tag, "locked weapon changed its NeedManualUnlock tag")
                if row["droppable"] is not False:
                    fail(tag, "drops=False not applied")
                if mob:
                    got = [b for b in db["mob"][mob]["blueprints"] if b.get("item") == new]
                    if len(got) != 1 or got[0].get("rarity") != "Rare":
                        fail(tag, f"blueprint not registered on {mob}: {got}")
            if "name" in kwargs and (row["name"], row["gameplayDesc"], row["ambiantDesc"]) != (
                    f"{new.upper()}_NAME", f"{new.upper()}_GAMEPLAYDESC", f"{new.upper()}_AMBIANTDESC"):
                fail(tag, "lang keys not set")
            if "icon" in kwargs and row["icon"] != {"file": "icons.png", "x": 3, "y": 4, "size": 24}:
                fail(tag, f"icon {row['icon']}")
            for problem in new_problems(db, baseline, new, base):
                fail(tag, f"validator: {problem}")
    # Overrides via path edits on a clone, through the same patch path.
    new = PREFIX + "Rapier"
    probe = base_db["weapon"]["Rapier"]["strikeChain"]
    try:
        db, _ = _apply(cdb, data_bytes, lambda: [
            data.clone_weapon("Rapier", new), data.set("weapon", new, "strikeChain[0].power[0]", 123),
            data.set("item", new, "cellCost", 9)])
        if db["weapon"][new]["strikeChain"][0]["power"][0] != 123 or db["item"][new]["cellCost"] != 9:
            fail("path-edit", "path edits on the clone did not apply")
        if db["weapon"]["Rapier"]["strikeChain"] != probe:
            fail("path-edit", "path edit leaked into the source weapon (shared list?)")
        if new_problems(db, baseline, new, 'Rapier'):
            fail("path-edit", "path edits introduced validator problems")
    except Exception as error:  # noqa: BLE001
        fail("path-edit", f"raised {type(error).__name__}: {error}")


class _Collect(logging.Handler):
    def __init__(self, sink: list[str]) -> None:
        super().__init__(logging.WARNING)
        self.sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        self.sink.append(f"{record.name}: {record.getMessage()}")


def run(pak_path: Path = DEFAULT_PAK, only: list[str] | None = None) -> Report:
    data_bytes = read_data_cdb(pak_path)
    report = Report()
    collector = _Collect(report.warnings)
    root = logging.getLogger()
    root.addHandler(collector)
    with contextlib.ExitStack() as stack:
        stack.callback(root.removeHandler, collector)
        _run(report, data_bytes, only)
    return report


def _run(report: Report, data_bytes: bytes, only: list[str] | None) -> None:
    with modules() as (cdb, data, weapons):
        base_db = cdb.CastleDB.loads(data_bytes)
        baseline_list = base_db.validate()
        baseline = set(baseline_list)
        report.baseline_problems = len(baseline_list)
        ids = weapon_ids(base_db)
        table = json.loads((ROOT / "mods/dcmod/weapon_classes.json").read_text())
        known = set(next(iter(table["builds"].values()))["weapons"])
        for missing in sorted(known - set(ids)):
            has_item = missing in base_db["item"]
            report.notes.append(f"table id {missing} has {'an item row but no weapon row' if has_item else 'no item row'}")
        for extra in sorted(set(ids) - known):
            report.notes.append(f"{extra}: weapon row without a class-table entry")
        # Lang-key collisions among the existing item rows (a clone inherits its base's keys).
        existing = {key for line in base_db["item"].lines for key in _name_keys(line)}
        upper = Counter(str(line["id"]).upper() for line in base_db["item"].lines)
        for line in base_db["item"].lines:
            if upper[str(line["id"]).upper()] > 1:
                report.notes.append(f"item id {line['id']!r} collides case-insensitively with another id: "
                                    f"`define` lang keys {str(line['id']).upper()}_NAME would clash")
        for base in ids:
            for suffix in ("NAME", "GAMEPLAYDESC", "AMBIANTDESC"):
                if f"{(PREFIX + base).upper()}_{suffix}" in existing:
                    report.fail(base, f"generated lang key {(PREFIX + base).upper()}_{suffix} already used by an item")
        for base in ids:
            if only and base not in only:
                continue
            report.checked.append(base)
            check_clone(cdb, data, data_bytes, base_db, baseline, base, report)
        check_define(cdb, data, weapons, data_bytes, base_db, baseline, report)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pak", nargs="?", type=Path, default=DEFAULT_PAK)
    parser.add_argument("--weapon", action="append")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    if not args.pak.exists():
        print(f"{args.pak} not found", file=sys.stderr)
        return 2
    report = run(args.pak, args.weapon)
    for base, messages in report.failed.items():
        print(f"FAIL {base}")
        for message in messages:
            print(f"    {message}")
    for label, messages in report.define_failures.items():
        print(f"FAIL define {label}")
        for message in messages:
            print(f"    {message}")
    for note in report.notes:
        print(f"note: {note}")
    if report.linked:
        print(f"{len(report.linked)} weapons link to other items; a clone keeps pointing at the originals:")
        for base, links in report.linked.items():
            print(f"    {base}: {', '.join(links)}")
    if report.warnings:
        print(f"{len(report.warnings)} log warnings the game would print; first few:")
        for line in report.warnings[:5]:
            print(f"    {line[:300]}")
    print(f"baseline validator problems: {report.baseline_problems}")
    print(f"clone_weapon: {len(report.checked)} weapons checked, {len(report.clean)} clean, {len(report.failed)} failed")
    print(f"define: {len(report.define_failures)} failing cases")
    return 1 if report.failed or report.define_failures else 0


if __name__ == "__main__":
    sys.exit(main())
