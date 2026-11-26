"""Editing the game's data (`data.cdb`) from a mod.

Thin Dead Cells layer over `heaps.cdb`: the same `add`/`modify`/`remove`/
`clone`/`patch` helpers, already pointed at `data.cdb`. Patches apply as the
game reads the file, so register them in `initialize()` (before the game's
`assets_ready` event). `events.data_loaded` fires once the game has parsed
the result.

    from dcmod import data

    data.modify("item", "HealthFlask", name="Bigger Flask")
    data.clone_weapon("RapierBase", "MyRapier", item={"name": "My Rapier"},
                      weapon={"strikeChain": [...]})

Sheet and column names are the game's own; browse `res.pak`'s `data.cdb` with
`tools/res.py pak unpack` and the CastleDB editor, or ask a `CastleDB`
(`cdb.CastleDB.load(...)`) for `db["item"].columns`.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from heaps import cdb
from heaps.cdb import CastleDB, CdbError, Sheet
from modcore import Registration

__all__ = ["CastleDB", "CdbError", "Sheet", "add", "apply_file", "clone", "clone_weapon", "modify",
           "patch", "remove"]


def patch(*, priority: int = 0):
    """Decorator: run `fn(db: CastleDB)` on `data.cdb` each time it loads."""
    return cdb.patch(target=cdb.DEFAULT_TARGET, priority=priority)


def add(sheet: str, line: dict[str, Any], **options: Any) -> Registration:
    """Add a line to `sheet` (`group=`, `before=`, `replace=` as `Sheet.add`)."""
    return cdb.add(sheet, line, **options)


def modify(sheet: str, key: Any, changes: dict[str, Any] | None = None, **fields: Any) -> Registration:
    return cdb.modify(sheet, key, changes, **fields)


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
        db["item"].clone(source, new_id, item_changes)
        if source in db["weapon"]:
            db["weapon"].clone(source, new_id, weapon_changes)

    return cdb.register(apply)
