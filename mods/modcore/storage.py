"""Persistent per-mod data: a data directory and a crash-safe JSON `Store`.

`config` is for settings a *user* edits by hand (TOML, one shared file).
This module is for state a *mod* produces - unlocked flags, per-save
counters, caches, anything that should survive a restart but that nobody is
meant to open in an editor:

    from modcore import storage

    store = storage.open_store()            # <data_dir>/store.json
    store["kills"] = store.get("kills", 0) + 1

A `Store` behaves like a dict, writes atomically (temp file + rename, so a
crash mid-save never leaves half a file), and flushes itself when its owning
mod unloads or the process shuts down. Because a flush compares the
serialised text against what is already on disk, mutating a nested list or
dict in place is picked up too - there is no "dirty" flag to forget to set.
Values must be JSON-serialisable; anything else fails loudly at flush time
instead of being silently dropped.
"""

from __future__ import annotations

import json
import weakref
from collections.abc import Iterator, MutableMapping
from pathlib import Path
from typing import Any

from ._events import shutting_down
from ._fsutil import replace_file
from ._lifecycle import Registration, current_mod

_root = Path("hlmod_data")
# Keyed by id: a Store is a Mapping, so it is (rightly) unhashable.
_open_stores: "weakref.WeakValueDictionary[int, Store]" = weakref.WeakValueDictionary()


def set_data_root(path: str | Path) -> None:
    """Move the directory that holds every mod's data directory. Call it
    once, early; stores that are already open keep the path they were
    opened with."""
    global _root
    _root = Path(path)


def data_root() -> Path:
    """The directory containing one subdirectory per mod (relative paths
    resolve against the process working directory, like `hlmod.toml`)."""
    return _root


def data_dir(mod_id: str | None = None, *, create: bool = True) -> Path:
    """A mod's private data directory. `mod_id` defaults to the mod whose
    code is currently running, so `storage.data_dir()` just works from
    inside a mod's `initialize()`, hooks and event handlers."""
    if mod_id is None:
        mod = current_mod()
        if mod is None:
            raise RuntimeError("storage.data_dir() needs an explicit mod_id outside a running mod")
        mod_id = mod.id
    if not mod_id or any(ch in mod_id for ch in "/\\") or mod_id in (".", ".."):
        raise ValueError(f"Invalid mod id for a data directory: {mod_id!r}")
    path = _root / mod_id
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


class Store(MutableMapping[str, Any]):
    """A dict persisted as pretty-printed JSON. Missing or corrupt files
    start empty (a corrupt file is kept as `<name>.corrupt` rather than
    overwritten, so a bad write never silently destroys a user's progress)."""

    def __init__(self, path: str | Path, *, autosave: bool = True) -> None:
        self.path = Path(path)
        self._data: dict[str, Any] = {}
        self._written: str | None = None
        self._registration: Registration | None = None
        self._load()
        if autosave:
            _open_stores[id(self)] = self
            # Owned by the opening mod: unloading or hot-reloading it flushes
            # the store instead of losing writes made since the last save.
            if current_mod() is not None:
                self._registration = Registration(self.save)

    def _load(self) -> None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        try:
            loaded = json.loads(text)
            if not isinstance(loaded, dict):
                raise ValueError("top-level JSON value is not an object")
        except ValueError:
            self.path.replace(self.path.with_name(self.path.name + ".corrupt"))
            return
        self._data = loaded
        self._written = text

    def save(self) -> bool:
        """Write the store if its content changed. Returns whether it wrote."""
        text = json.dumps(self._data, indent=2, ensure_ascii=False)
        if text == self._written:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        replace_file(temporary, self.path)
        self._written = text
        return True

    def close(self) -> None:
        """Flush and stop autosaving (the store stays readable and writable)."""
        _open_stores.pop(id(self), None)
        if self._registration is not None:
            registration, self._registration = self._registration, None
            registration.close()
        else:
            self.save()

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self._data[key] = value

    def __delitem__(self, key: str) -> None:
        del self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __repr__(self) -> str:
        return f"<Store {str(self.path)!r} keys={len(self._data)}>"


def open_store(name: str = "store", *, mod_id: str | None = None, autosave: bool = True) -> Store:
    """Open `<data_dir>/<name>.json` as a `Store`."""
    return Store(data_dir(mod_id) / f"{name}.json", autosave=autosave)


@shutting_down.listen(priority=-1000)
def _flush_all() -> None:
    for store in tuple(_open_stores.values()):
        store.save()
