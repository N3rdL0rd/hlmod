"""Run hscript mods from the Steam Workshop (or a local directory) next to the Python mods.

Everything here is behind the `run_workshop_scripts` setting (off by default, read at
startup: when it is off nothing is hooked and no `Hlmod` exists). See
`docs/dcmod-scripts.md` for the model, the API and the security notes.

A mod ships its scripts in `<mod dir>/hlmod/*.hx`: a folder the game never reads, so a
mod can carry the game's own level scripts (`Scripts/Struct`) as well. Each file is
parsed with the game's stock `hscript.Parser` and run once by its own stock
`hscript.Interp`, which is kept alive for the whole session; the only globals it has are
`null`/`true`/`false`/`trace` (hscript's), `Math` and `Hlmod`. The closures a script
registers with `Hlmod.on` are called from Python whenever the event fires.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from modcore import Event, Registration, register_hook, scheduler, storage
from modcore._lifecycle import _activate

from . import events, saves
from .scripthost import ScriptHost, event_names, math_api, mod_dir_of, split_list
from .settings import settings

_log = logging.getLogger("dcmod.scripts")

SCRIPT_DIR = "hlmod"

_host: ScriptHost | None = None
_scripts: dict[str, list[Any]] = {}       # owner id -> interpreters (kept alive; closures reference them too)
_workshop_owners: set[str] = set()
_config_stores: dict[str, storage.Store] = {}


def enabled() -> bool:
    return bool(settings.run_workshop_scripts)


# -- the native object -------------------------------------------------------

def _native(tree: dict[str, Any]) -> Any:
    """A dynamic object whose fields are the tree's values; a Python callable becomes a
    variadic closure (`hlmod.make_dynamic_callback`)."""
    from hlobj import HlDynObject

    obj = HlDynObject()
    for key, value in tree.items():
        obj[key] = _native(value) if isinstance(value, dict) else value
    return obj


def _snapshot(value: Any, array: Any) -> Any:
    """A copy of a CDB value that scripts can read but not use to change the game's data."""
    from hlobj import HlArray, HlDynObject, HlVirtual

    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, HlVirtual):
        value = value.to_dict()
    if isinstance(value, (dict, HlDynObject)):
        out = HlDynObject()
        for key, item in dict(value).items():
            out[str(key)] = _snapshot(item, array)
        return out
    if isinstance(value, (list, tuple, HlArray)):
        result = array()
        for item in value:
            result.push(_snapshot(item, array))
        return result
    return str(value)


def _data_row(array: Any):
    def read(sheet: str, row_id: str) -> Any:
        import stubs

        if not sheet.isidentifier() or sheet.startswith("_"):
            raise ValueError(f"unknown sheet {sheet!r}")
        table = getattr(stubs.Data, sheet, None)
        by_id = getattr(table, "byId", None)
        if by_id is None:
            raise ValueError(f"unknown sheet {sheet!r}")
        row = by_id.get(row_id)
        return None if row is None else _snapshot(row, array)

    return read


def _game() -> Any:
    from stubs.pr import Game

    return Game.ME


def _hero() -> Any:
    game = _game()
    return None if game is None else game.hero


def _config_store(owner_id: str) -> storage.Store:
    store = _config_stores.get(owner_id)
    if store is None:
        with _activate(None):     # outlives whichever mod happened to ask first
            store = _config_stores[owner_id] = storage.open_store("config", mod_id=_store_id(owner_id))
    return store


def _save_store(owner_id: str) -> storage.Store:
    return saves.data(_store_id(owner_id))


def _store_id(owner_id: str) -> str:
    return "script-" + owner_id.replace("/", "_").replace("\\", "_")


# -- running scripts ----------------------------------------------------------

def _run_file(host: ScriptHost, owner_id: str, path: Path) -> Any:
    from stubs.hscript import Interp, Parser

    interp = Interp()
    parser = Parser()
    parser.allowTypes = True

    def array() -> Any:
        return interp.execute(parser.parseString("[]", None, None))

    def names(items: list[str]) -> Any:
        return interp.execute(parser.parseString("[" + ",".join(json.dumps(i) for i in items) + "]", None, None))

    api = host.api_for(owner_id, names)
    api["data"] = _wrap_data(api["data"], array)
    interp.variables.set("Hlmod", _native(api))
    interp.variables.set("Math", _native(math_api()))
    interp.execute(parser.parseString(path.read_text(encoding="utf-8"), None, None))
    return interp


def _wrap_data(original: Any, array: Any) -> Any:
    reader = _data_row(array)

    def data(sheet: Any, row_id: Any) -> Any:
        if not isinstance(sheet, str) or not isinstance(row_id, str):
            raise TypeError("Hlmod.data(sheet, id) takes two strings")
        return reader(sheet, row_id)

    return data


def start_owner(owner_id: str, mod_dir: str | os.PathLike[str], origin: str) -> bool:
    """(Re)run every `<mod_dir>/hlmod/*.hx` as `owner_id`. Replaces what the owner registered before."""
    host = _host
    if host is None or host.closed or not enabled():
        return False
    files = sorted(Path(mod_dir, SCRIPT_DIR).glob("*.hx"))
    if not files:
        return False
    _log.info("running hlmod scripts of %s mod %r: %s", origin, owner_id, ", ".join(f.name for f in files))
    _scripts.pop(owner_id, None)
    host.begin(owner_id)
    interpreters: list[Any] = []
    try:
        for path in files:
            try:
                interpreters.append(_run_file(host, owner_id, path))
            except Exception:
                _log.exception("hlmod script %s of %r failed", path.name, owner_id)
    finally:
        host.end(owner_id)
    _scripts[owner_id] = interpreters
    if origin == "workshop":
        _workshop_owners.add(owner_id)
    return True


def stop_workshop() -> None:
    """The game deactivated its mods: Workshop scripts go (their closures are released)."""
    host = _host
    for owner_id in tuple(_workshop_owners):
        if host is not None and not host.closed:
            host.drop(owner_id)
        _scripts.pop(owner_id, None)
    _workshop_owners.clear()


def _allowed(owner_id: str) -> bool:
    allowed = split_list(settings.workshop_script_mods, ",")
    return not allowed or owner_id in allowed


def _on_activated(scripts_path: str) -> None:
    if _host is None or _host.closed or not enabled():
        return
    mod_dir = mod_dir_of(scripts_path)
    owner_id = os.path.basename(mod_dir)
    if not owner_id or not Path(mod_dir, SCRIPT_DIR).is_dir():
        return
    if not _allowed(owner_id):
        _log.info("workshop mod %r has hlmod scripts but is not in workshop_script_mods; not running them", owner_id)
        return
    # The game activates every mod, then reloads its data, all in one call: start next frame.
    scheduler.next_tick(start_owner, owner_id, mod_dir, "workshop")


def local_dirs() -> list[str]:
    separator = os.pathsep
    return (split_list(settings.workshop_script_dirs, separator)
            + split_list(os.environ.get("HLMOD_WORKSHOP_DIRS", ""), separator))


def _start_locals() -> None:
    for directory in local_dirs():
        start_owner("local-" + os.path.basename(os.path.normpath(directory)), directory, "local")


def _hook_load_scripts(context: Any, this: Any, path: str) -> None:
    context.call_next(this, path)
    _on_activated(path)


def _hook_reset(context: Any, this: Any) -> None:
    context.call_next(this)
    stop_workshop()


def shutdown() -> None:
    """Release every script, subscription and timer (dcmod unloading, or the setting turned off)."""
    global _host
    host, _host = _host, None
    if host is not None:
        host.shutdown()
    _scripts.clear()
    _workshop_owners.clear()
    for store in _config_stores.values():
        store.close()
    _config_stores.clear()


def install() -> bool:
    """Create the host and hooks when `run_workshop_scripts` is on. Returns whether it did."""
    global _host
    if _host is not None or not enabled():
        return False
    _host = ScriptHost(event_names(events, Event), scheduler=scheduler, enabled=enabled,
                       game=_game, hero=_hero, config_store=_config_store, save_store=_save_store)
    Registration(shutdown)
    register_hook("tool.mod.script.ScriptManager.loadScripts", _hook_load_scripts, optional=True, safe=True)
    register_hook("tool.mod.script.ScriptManager.reset", _hook_reset, optional=True, safe=True)
    events.game_ready.subscribe(lambda boot: scheduler.next_tick(_start_locals))
    _log.warning("run_workshop_scripts is ON: enabled Steam Workshop mods that ship hlmod scripts (%s/*.hx) "
                 "will run third-party code on every game event for the whole session, with full access to the "
                 "live game objects they receive. hlmod does not sandbox it. Each mod is named here the first "
                 "time it subscribes.", SCRIPT_DIR)
    return True


install()
