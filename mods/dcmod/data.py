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
from heaps.cdb import CastleDB, CdbError, CustomType, Problem, Sheet
from modcore import Registration

_log = logging.getLogger("dcmod.data")

# `item.group` values of the weapon groups (Melee, Ranged, Shield).
WEAPON_GROUPS = (4, 5, 6)

__all__ = ["CastleDB", "CdbError", "CustomType", "Problem", "Sheet", "WEAPON_GROUPS", "add", "append", "apply_file",
           "clone", "clone_weapon", "edit", "insert", "merge_list", "modify", "patch", "remove", "remove_at", "set",
           "unset"]


def patch(*, priority: int = 0):
    """Decorator: run `fn(db: CastleDB)` on `data.cdb` each time it loads."""
    return cdb.patch(target=cdb.DEFAULT_TARGET, priority=priority)


def add(sheet: str, line: dict[str, Any], **options: Any) -> Registration:
    """Add a line to `sheet` (`group=`, `before=`, `replace=` as `Sheet.add`)."""
    return cdb.add(sheet, line, **options)


def modify(sheet: str, key: Any, changes: dict[str, Any] | None = None, **fields: Any) -> Registration:
    return cdb.modify(sheet, key, changes, **fields)


def set(sheet: str, key: Any, path: str, value: Any, *, priority: int = 0) -> Registration:
    """Set one value inside a line by path, leaving the rest alone:
    `data.set("weapon", "Rapier", "strikeChain[2].power[0]", 40)`. Paths use
    `.` for fields, `[n]` for list items and `[field=value]` for the item whose
    field equals value; a bad path is logged with the failing segment and what
    exists. Enum columns take the constructor name, flags columns a list of
    flag names."""
    return cdb.set(sheet, key, path, value, priority=priority)


def unset(sheet: str, key: Any, path: str, *, missing_ok: bool = False, priority: int = 0) -> Registration:
    """Delete one field inside a line by path so the game's default applies:
    `data.unset("weapon", "Rapier", "strikeChain[1].fxId")`."""
    return cdb.unset(sheet, key, path, missing_ok=missing_ok, priority=priority)


def append(sheet: str, key: Any, path: str, value: Any, *, priority: int = 0) -> Registration:
    """Add an item at the end of a nested list: `data.append("weapon", "Rapier", "strikeChain", {...})`."""
    return cdb.append(sheet, key, path, value, priority=priority)


def insert(sheet: str, key: Any, path: str, index: int, value: Any, *, priority: int = 0) -> Registration:
    """Insert an item before position `index` of a nested list."""
    return cdb.insert(sheet, key, path, index, value, priority=priority)


def remove_at(sheet: str, key: Any, path: str, *, priority: int = 0) -> Registration:
    """Remove the nested list item `path` ends in (`"strikeChain[1]"`)."""
    return cdb.remove_at(sheet, key, path, priority=priority)


def merge_list(sheet: str, key: Any, path: str, items: list[dict[str, Any]], *, key_field: str | None = None,
               priority: int = 0) -> Registration:
    """Keyed merge into a nested list: items whose `key_field` (default: the sub-sheet's id column)
    already exists are updated field by field, new ones are appended."""
    return cdb.merge_list(sheet, key, path, items, key=key_field, priority=priority)


def edit(sheet: str, key: Any, operations: list[dict[str, Any]], *, priority: int = 0) -> Registration:
    """Run several path operations (`set`/`unset`/`append`/`insert`/`remove`/`merge`, see
    `CastleDB.apply`) on one line, all or nothing."""
    return cdb.edit(sheet, key, operations, priority=priority)


def remove(sheet: str, key: Any, *, priority: int = 0) -> Registration:
    return cdb.remove(sheet, key, priority=priority)


def clone(sheet: str, source: Any, new_key: Any, changes: dict[str, Any] | None = None,
          **fields: Any) -> Registration:
    """Copy an existing line under a new key, with `changes` applied. The copy
    sits right after the original, in its group."""
    return cdb.clone(sheet, source, new_key, changes, **fields)


def apply_file(path, *, priority: int = 0) -> Registration:
    """Apply a JSON patch document (see `CastleDB.apply`) when the data loads."""
    return cdb.apply_file(path, priority=priority)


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
