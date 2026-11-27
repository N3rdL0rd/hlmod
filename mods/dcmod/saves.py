"""Per-save-slot data for mods.

Dead Cells serialises its save with `hxbit`, which a mod cannot extend. Mod
state therefore lives beside it: one JSON file per mod per slot, kept in step
with the game's own save operations - copy a slot and your data is copied,
delete one and it is deleted, switch slots and `data()` returns that slot's.

    from dcmod import saves

    @events.hero_ready.listen()
    def on_hero(hero):
        data = saves.data()                  # this mod's data for the current slot
        data["deaths"] = data.get("deaths", 0)

`data()` returns a `modcore.storage.Store` (a dict that writes atomically).
It is flushed whenever the game saves, on shutdown, and when your mod unloads.
Files live at `hlmod_data/<mod id>/slots/<slot>.json`.

Steam Cloud does not sync `hlmod_data/`: with the cloud on, the game's own
save follows the player to another machine but mod data does not. dcmod logs
one warning per session when it first writes slot data in that situation.
"""
from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

from modcore import current_mod, storage
from modcore._lifecycle import _activate
from modcore.storage import Store

_log = logging.getLogger("dcmod.saves")
_stores: dict[tuple[str, int], Store] = {}
_cloud_warned = False


def cloud_enabled() -> bool:
    """Whether the game currently routes its saves through Steam Cloud (the
    check `tool.File.saveBytes` makes). False when it cannot tell."""
    try:
        from stubs.steam import Api, Cloud

        return bool(Api.isUserLoggedIn() and Cloud.isEnabled())
    except Exception:
        return False


def _warn_if_cloud() -> None:
    """Once per session, the first time slot data is written with Steam Cloud on."""
    global _cloud_warned
    if _cloud_warned or not cloud_enabled():
        return
    _cloud_warned = True
    _log.warning("Steam Cloud is enabled: the game's own saves sync, but mod slot data (%s) does not. "
                 "Moving to another machine, or restoring a cloud save, leaves mod data behind.",
                 storage.data_root())


def current_slot() -> int:
    """The slot the game is currently using (0 when it cannot tell)."""
    from stubs.tool import Save

    name = Save.fileName(None)
    match = re.search(r"(\d+)", str(name))
    return int(match.group(1)) if match else 0


def _slot_path(mod_id: str, slot: int) -> Path:
    return storage.data_dir(mod_id) / "slots" / f"{slot}.json"


def data(mod_id: str | None = None, slot: int | None = None) -> Store:
    """The calling mod's data for `slot` (default: the current slot)."""
    if mod_id is None:
        mod = current_mod()
        if mod is None:
            raise RuntimeError("saves.data() needs an explicit mod_id outside a running mod")
        mod_id = mod.id
    if slot is None:
        slot = current_slot()
    key = (mod_id, slot)
    store = _stores.get(key)
    if store is None:
        # Not owned by whichever mod asked first: it must outlive that mod.
        with _activate(None):
            store = _stores[key] = Store(_slot_path(mod_id, slot))
        _warn_if_cloud()
    return store


def _slot_files(slot: int) -> list[Path]:
    root = storage.data_root()
    if not root.is_dir():
        return []
    return [path for path in root.glob(f"*/slots/{slot}.json")]


def flush() -> None:
    """Write every open slot store now (the game does this on each save)."""
    wrote = False
    for store in _stores.values():
        wrote = store.save() or wrote
    if wrote:
        _warn_if_cloud()


def _forget(slot: int) -> None:
    for key in [key for key in _stores if key[1] == slot]:
        del _stores[key]


def copy_slot(source: int, destination: int) -> None:
    flush()
    _forget(destination)
    for path in _slot_files(source):
        target = path.with_name(f"{destination}.json")
        shutil.copyfile(path, target)
    # A destination mod file with no source counterpart is stale now.
    source_mods = {path.parent.parent.name for path in _slot_files(source)}
    for path in _slot_files(destination):
        if path.parent.parent.name not in source_mods:
            path.unlink()


def delete_slot(slot: int) -> None:
    _forget(slot)
    for path in _slot_files(slot):
        path.unlink()
