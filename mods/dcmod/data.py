"""Editing the game's data (`data.cdb`) from a mod.

Thin Dead Cells layer over `heaps.cdb`: the same `add`/`modify`/`remove`/
`clone`/`patch` helpers, already pointed at `data.cdb`. Patches apply as the
game reads the file, so register them in `initialize()` (before the game's
`assets_ready` event). `events.data_loaded` fires once the game has parsed
the result.

    from dcmod import data

    data.modify("item", "HealthFlask", name="Bigger Flask")
    data.set("weapon", "Rapier", "strikeChain[2].power[0]", 40)   # one value, by path
    data.clone_weapon("Rapier", "MyRapier", item={"name": "My Rapier"},
                      weapon={"strikeChain": [...]})

Sheet and column names are the game's own; browse `res.pak`'s `data.cdb` with
`tools/res.py pak unpack` and the CastleDB editor, or ask a `CastleDB`
(`cdb.CastleDB.load(...)`) for `db["item"].columns`.
"""
from __future__ import annotations

import difflib
import logging
from typing import Any

from heaps import cdb
from heaps.cdb import CastleDB, CdbError, Problem, Sheet
from modcore import Registration

_log = logging.getLogger("dcmod.data")

# `item.group` values of the weapon groups (Melee, Ranged, Shield).
WEAPON_GROUPS = (4, 5, 6)

__all__ = ["CastleDB", "CdbError", "Problem", "Sheet", "WEAPON_GROUPS", "add", "apply_file", "clone",
           "clone_weapon", "modify", "patch", "remove", "set"]


def patch(*, priority: int = 0):
    """Decorator: run `fn(db: CastleDB)` on `data.cdb` each time it loads."""
    return cdb.patch(target=cdb.DEFAULT_TARGET, priority=priority)


def add(sheet: str, line: dict[str, Any], **options: Any) -> Registration:
    """Add a line to `sheet` (`group=`, `before=`, `replace=` as `Sheet.add`)."""
    return cdb.add(sheet, line, **options)


def modify(sheet: str, key: Any, changes: dict[str, Any] | None = None, **fields: Any) -> Registration:
    return cdb.modify(sheet, key, changes, **fields)


def set(sheet: str, key: Any, path: str, value: Any) -> Registration:
    """Set one value inside a line by path, leaving the rest alone:
    `data.set("weapon", "Rapier", "strikeChain[2].power[0]", 40)`. Paths use
    `.` for fields and `[n]` for list items; a bad path is logged with the
    failing segment and what exists."""
    return cdb.set(sheet, key, path, value)


def remove(sheet: str, key: Any) -> Registration:
    return cdb.remove(sheet, key)


def clone(sheet: str, source: Any, new_key: Any, changes: dict[str, Any] | None = None,
          **fields: Any) -> Registration:
    """Copy an existing line under a new key, with `changes` applied. The copy
    sits right after the original, in its group."""
    return cdb.clone(sheet, source, new_key, changes, **fields)


def apply_file(path) -> Registration:
    """Apply a JSON patch document (see `CastleDB.apply`) when the data loads."""
    return cdb.apply_file(path)


def clone_weapon(source: str, new_id: str, *, item: dict[str, Any] | None = None,
                 weapon: dict[str, Any] | None = None) -> Registration:
    """Make `new_id` a copy of weapon `source`: its `item` row and, when it has
    one, its `weapon` row (the strike chain), with `item=`/`weapon=` fields
    overriding the copies. Pair with `dcmod.weapons.register` to give it
    behaviour of its own."""
    item_changes, weapon_changes = dict(item or {}), dict(weapon or {})

    def apply(db: CastleDB) -> None:
        items = db["item"]
        if source not in items:
            near = difflib.get_close_matches(str(source), [str(i) for i in items.ids()], n=5)
            raise CdbError(f"clone_weapon: no item {source!r} to copy"
                           + (f"; similar ids: {', '.join(near)}" if near else ""))
        group = items[source].get("group", 0)
        if group not in WEAPON_GROUPS and source not in db["weapon"]:
            titles = items.groups
            name = titles[group] if isinstance(group, int) and 0 <= group < len(titles) else group
            _log.warning("clone_weapon: %r is in item group %r (%s), not a weapon group (%s); "
                         "the copy may not behave as a weapon", source, group, name, WEAPON_GROUPS)
        items.clone(source, new_id, item_changes)
        if source in db["weapon"]:
            db["weapon"].clone(source, new_id, weapon_changes)
        elif weapon_changes:
            _log.warning("clone_weapon: %r has no `weapon` row, so weapon=%r is ignored", source, weapon_changes)

    return cdb.register(apply)
