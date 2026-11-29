"""Persistent state for Python subclasses of game weapons and items (see `docs/dcmod-persist.md`).

    from dcmod import persist, weapons

    @persist.register
    class Charged(DashSword):
        __persist__ = ("charges",)

The state lives in the per-slot mod data (`dcmod.saves`), not in the game's save. `weapons.create`
restores it into the weapon a registered factory builds for an item; `persist.restore(obj)` does
the same for objects a mod creates itself. An item (and the weapon built from it) is identified
by the run number and the item's `permanentId`.
"""
from __future__ import annotations

import logging
from typing import Any

from modcore import persist as _persist
from modcore.persist import (  # noqa: F401 - the public API of this module
    CaptureReport, Identity, PersistError, capture, forget, is_registered, key, register, restore, snapshot,
    state, unregister,
)

from . import events, saves

__all__ = ["CaptureReport", "PersistError", "capture", "current_run", "forget", "is_registered", "item_key", "key",
           "register", "restore", "snapshot", "state", "unregister"]

_log = logging.getLogger("dcmod.persist")
_last_run: int | None = None


def current_run() -> int | None:
    """The number of the run in progress (`GameData.curRunId`), or None outside a run."""
    try:
        from stubs.pr import Game

        game = Game.ME
        if game is not None and game.data is not None:
            return int(game.data.curRunId)
    except Exception:
        pass
    return _last_run


def item_key(item: Any, run: int | None = None) -> str | None:
    """`"<run>:<permanentId>"` for an `InventItem`, None when it has no stable id: items made
    before a run exists (the starting equipment) have the permanent id -1."""
    if item is None:
        return None
    run = current_run() if run is None else run
    permanent = item.permanentId
    if run is None or permanent is None or permanent < 0:
        return None
    return f"{run}:{permanent}"


def _array_items(array: Any) -> list[Any]:
    if array is None:
        return []
    if hasattr(array, "getDyn"):
        return [array.getDyn(index) for index in range(array.length)]
    return list(array)


def _inventory_items(inventory: Any) -> list[Any]:
    found = []
    for item in _array_items(None if inventory is None else inventory.items):
        for part in (item, None if item is None else item.altItem, None if item is None else item.pairedItem):
            if part is not None:
                found.append(part)
    return found


def _run_of(user: Any) -> int | None:
    data = user.mainGameData
    return None if data is None else int(data.curRunId)


def _anchors(user: Any) -> list[str] | None:
    """Item keys that exist in what the game is saving (the run's hero inventory and the
    game-data inventory). None when the context is not a user."""
    if user is None:
        return None
    run = _run_of(user)
    inventories = []
    game = user.mainGame
    if game is not None and game.hero is not None:
        inventories.append(game.hero.inventory)
    if user.mainGameData is not None:
        inventories.append(user.mainGameData.inventory)
    keys: list[str] = []
    for inventory in inventories:
        for item in _inventory_items(inventory):
            found = item_key(item, run)
            if found is not None:
                keys.append(found)
    return keys


def _is_weapon(cls: type) -> bool:
    from stubs.tool import Weapon

    return issubclass(cls, Weapon)


def _is_item(cls: type) -> bool:
    from stubs.tool import InventItem

    return issubclass(cls, InventItem)


_weapon = Identity("dcmod.weapon", _is_weapon, lambda weapon: item_key(weapon.item), _anchors)
_item = Identity("dcmod.item", _is_item, item_key, _anchors)


def _store_for(mod_id: str):
    return saves.data(mod_id)


def _install() -> None:
    _persist.set_backend(_store_for)
    _persist.add_identity(_weapon)
    _persist.add_identity(_item)


@events.before_save.listen()
def _capture_on_save(user: Any) -> None:
    _persist.capture(user)


@events.save_loaded.listen()
def _remember_run(user: Any) -> None:
    global _last_run
    run = _run_of(user)
    if run is not None:
        _last_run = run


@events.run_started.listen()
def _run_started(game: Any) -> None:
    global _last_run
    if game.data is not None:
        _last_run = int(game.data.curRunId)


_install()
