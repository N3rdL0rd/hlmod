"""Persistent state for Python-only attributes of objects a mod creates.

A Python subclass of a serialisable game class saves as its base class and reloads as a plain
base-class object, so attributes that live only in Python are lost. This module keeps the
declared attributes in a per-mod JSON document next to the game's own save (the game defines
the backend: `set_backend`) and gives them back to the object a mod's own factory creates for
the same identity.

    from modcore import persist

    @persist.register
    class Charged(SomeGameClass):
        __persist__ = ("charges", "tag")          # JSON-serialisable attributes

        def persist_key(self):                    # a stable identity; optional when an
            return self.slot_id                   # identity provider covers the base class

        def on_restore(self):                     # optional: runs after the values are back
            self.refresh()

The module is game-agnostic. A game layer calls `set_backend` (where documents live),
`add_identity` (a stable key for the objects of a base class, and how to tell which of them
still exist) and `capture` (when the game writes its own save).
"""
from __future__ import annotations

import json
import logging
import weakref
from collections.abc import Callable, Iterable, MutableMapping
from dataclasses import dataclass, field
from typing import Any, TypeVar

from ._lifecycle import Registration, current_mod

_log = logging.getLogger("modcore.persist")

STORE_KEY = "persist"
"""Key inside a mod's store under which its persisted state lives."""

FORMAT_VERSION = 1

MAX_BYTES = 256 * 1024
"""Largest persisted document (JSON bytes) one mod may write; a save over the limit keeps the previous document."""

T = TypeVar("T", bound=type)

_MISSING = object()

# `store_for(mod_id)` returns the mutable mapping that holds that mod's document.
Backend = Callable[[str], MutableMapping[str, Any]]


class PersistError(TypeError):
    """A class or object cannot be persisted."""


@dataclass(frozen=True)
class Identity:
    """How the objects of one base class are told apart across save and load.

    `key(obj)` returns the stable identity (str or int), or None when this object has none.
    `anchors(context)` returns the keys of every object that still exists in what the game
    saves, or None when that cannot be told (then nothing is pruned)."""

    name: str
    applies: Callable[[type], bool]
    key: Callable[[Any], str | int | None]
    anchors: Callable[[Any], Iterable[str] | None] | None = None


@dataclass
class _Entry:
    cls: type
    owner: str
    name: str
    attrs: tuple[str, ...]
    identity: Identity | None
    original_init: Any
    own_init: bool
    instances: dict[int, weakref.ref] = field(default_factory=dict)
    warned: set[str] = field(default_factory=set)


_entries: dict[type, _Entry] = {}
_identities: list[Identity] = []
_backend: Backend | None = None
# Latest state of objects that no longer exist as Python instances (the game dropped a weapon
# object but its item is still in the run): (owner, class name, key) -> attributes.
_memory: dict[tuple[str, str, str], dict[str, Any]] = {}
_doc_warned: set[str] = set()


# -- game layer ---------------------------------------------------------------

def set_backend(store_for: Backend | None) -> None:
    """Where the per-mod documents live (`None` disables restore and capture)."""
    global _backend
    _backend = store_for


def add_identity(identity: Identity) -> None:
    """Register how a base class's objects are identified. The first provider whose
    `applies` accepts a class is used for it. Replaces a provider of the same name."""
    _identities[:] = [other for other in _identities if other.name != identity.name]
    _identities.append(identity)


def clear_memory() -> None:
    """Forget the handover state of disposed objects (a different run or save is now current)."""
    _memory.clear()


# -- registration -------------------------------------------------------------

def _attr(cls: type, name: str, default: Any = None) -> Any:
    """`getattr` that also survives the metaclass's static-field forwarding raising something else."""
    try:
        return getattr(cls, name)
    except Exception:
        return default


def _validate_attrs(cls: type, attrs: Any) -> tuple[str, ...]:
    where = f"{cls.__qualname__}.__persist__"
    if isinstance(attrs, str) or not isinstance(attrs, (tuple, list)):
        raise PersistError(f"{where} must be a tuple of attribute names, not {type(attrs).__name__}")
    if not attrs:
        raise PersistError(f"{where} is empty; list the attributes to persist")
    seen: set[str] = set()
    native = set(_attr(cls, "_hl_fields", ()))
    for name in attrs:
        if not isinstance(name, str) or not name.isidentifier():
            raise PersistError(f"{where}: {name!r} is not an attribute name")
        if name in seen:
            raise PersistError(f"{where}: {name!r} is listed twice")
        seen.add(name)
        if name.startswith("__") or name.startswith("_hl") or name in ("persist_key", "on_restore", "persist_alive"):
            raise PersistError(f"{where}: {name!r} is reserved")
        if name in native:
            raise PersistError(f"{where}: {name!r} is a native game field; the game's own save stores it")
        default = _attr(cls, name, _MISSING)
        if callable(default) or isinstance(default, property):
            raise PersistError(f"{where}: {name!r} is a method or property, not data")
        if default is not _MISSING:
            try:
                json.dumps(default, allow_nan=False)
            except (TypeError, ValueError) as error:
                raise PersistError(f"{where}: the default of {name!r} is not JSON-serialisable ({error})") from error
    return tuple(attrs)


def _identity_for(cls: type) -> Identity | None:
    for identity in _identities:
        try:
            if identity.applies(cls):
                return identity
        except Exception:
            _log.exception("identity provider %r failed for %s", identity.name, cls.__qualname__)
    return None


def register(cls: T | None = None, *, name: str | None = None, owner: str | None = None):
    """Opt a class in. Use as a decorator (`@persist.register`) or call `persist.register(cls)`.

    The class needs `__persist__` (a tuple of attribute names) and an identity: a
    `persist_key(self)` method, or a base class that an identity provider covers. The
    registration belongs to the running mod and ends when the mod unloads. `name` sets the
    key the class's state is stored under (default: the class's qualified name); `owner`
    names the mod when no mod is running. Returns the class."""
    if cls is None:
        return lambda target: register(target, name=name, owner=owner)
    if not isinstance(cls, type):
        raise PersistError(f"persist.register expects a class, not {type(cls).__name__}")
    mod = current_mod()
    owner_id = mod.id if mod is not None else owner
    if owner_id is None:
        raise PersistError("persist.register must run inside a mod (or pass owner=<mod id>)")
    if cls in _entries:
        raise PersistError(f"{cls.__qualname__} is already registered for persistence")
    declared = _attr(cls, "__persist__", _MISSING)
    if declared is _MISSING:
        raise PersistError(f"{cls.__qualname__} has no __persist__; declare e.g. __persist__ = (\"charges\",)")
    attrs = _validate_attrs(cls, declared)
    on_restore = _attr(cls, "on_restore")
    if on_restore is not None and not callable(on_restore):
        raise PersistError(f"{cls.__qualname__}.on_restore must be a method")
    alive = _attr(cls, "persist_alive")
    if alive is not None and not callable(alive):
        raise PersistError(f"{cls.__qualname__}.persist_alive must be a classmethod")
    custom_key = _attr(cls, "persist_key")
    identity = None
    if custom_key is not None:
        if not callable(custom_key):
            raise PersistError(f"{cls.__qualname__}.persist_key must be a method")
    else:
        identity = _identity_for(cls)
        if identity is None:
            raise PersistError(
                f"{cls.__qualname__} has no stable identity: define persist_key(self) returning a str or int "
                f"that is the same for this object after a save and load")
    state_name = name or _attr(cls, "__persist_name__") or cls.__qualname__
    if not isinstance(state_name, str) or not state_name:
        raise PersistError(f"{cls.__qualname__}: the persist name must be a non-empty string")
    for other in _entries.values():
        if other.owner == owner_id and other.name == state_name:
            raise PersistError(f"mod {owner_id!r} already persists a class named {state_name!r}; "
                               f"pass name= to tell {cls.__qualname__} apart")

    entry = _Entry(cls, owner_id, state_name, attrs, identity, cls.__dict__.get("__init__"), "__init__" in cls.__dict__)
    inherited = cls.__init__

    def tracked_init(self, *args, **kwargs):
        result = inherited(self, *args, **kwargs)
        _track(self)
        return result

    tracked_init.__wrapped__ = inherited
    cls.__init__ = tracked_init
    _entries[cls] = entry

    Registration(lambda: _remove(entry))
    return cls


def _remove(entry: _Entry) -> None:
    if _entries.get(entry.cls) is not entry:
        return
    del _entries[entry.cls]
    if entry.own_init:
        entry.cls.__init__ = entry.original_init
    else:
        del entry.cls.__init__
    entry.instances.clear()
    for stale in [stale for stale in _memory if stale[:2] == (entry.owner, entry.name)]:
        del _memory[stale]


def unregister(cls: type) -> None:
    """End a registration. Inside a mod it also ends when the mod unloads."""
    entry = _entries.get(cls)
    if entry is not None:
        _remove(entry)


def is_registered(target: Any) -> bool:
    """Whether an object's class (or a base class) is registered."""
    return _entry_for(target) is not None


def _entry_for(target: Any) -> _Entry | None:
    cls = target if isinstance(target, type) else type(target)
    for klass in cls.__mro__:
        entry = _entries.get(klass)
        if entry is not None:
            return entry
    return None


def _require_entry(target: Any) -> _Entry:
    entry = _entry_for(target)
    if entry is None:
        raise PersistError(f"{type(target).__qualname__} is not registered with persist.register")
    return entry


# -- objects ------------------------------------------------------------------

def _track(obj: Any) -> None:
    entry = _entry_for(obj)
    if entry is None:
        return
    ident = id(obj)

    def drop(reference, ident=ident, entry=entry):
        if entry.instances.get(ident) is reference:
            del entry.instances[ident]

    entry.instances[ident] = weakref.ref(obj, drop)


def _key(entry: _Entry, obj: Any) -> str | None:
    try:
        raw = obj.persist_key() if entry.identity is None else entry.identity.key(obj)
    except Exception:
        _log.exception("mod %s: persist key of %s failed", entry.owner, entry.cls.__qualname__)
        return None
    if raw is None:
        if "key" not in entry.warned:
            entry.warned.add("key")
            _log.warning("mod %s: an object of %s has no stable identity yet and is not persisted",
                         entry.owner, entry.cls.__qualname__)
        return None
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        _log.error("mod %s: persist key of %s must be a str or int, not %s",
                   entry.owner, entry.cls.__qualname__, type(raw).__name__)
        return None
    return str(raw)


def _state(entry: _Entry, obj: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for attr in entry.attrs:
        try:
            value = getattr(obj, attr)
        except AttributeError:
            continue
        try:
            result[attr] = json.loads(json.dumps(value, allow_nan=False))
        except (TypeError, ValueError) as error:
            raise PersistError(f"{entry.cls.__qualname__}.{attr} is not JSON-serialisable: {error}") from error
    return result


def state(obj: Any) -> dict[str, Any]:
    """The JSON form of the object's persisted attributes (those it has set)."""
    return _state(_require_entry(obj), obj)


def key(obj: Any) -> str | None:
    """The object's persistence key, or None when it has no identity right now."""
    return _key(_require_entry(obj), obj)


def _document(entry: _Entry) -> dict[str, Any] | None:
    if _backend is None:
        return None
    try:
        document = _backend(entry.owner).get(STORE_KEY)
    except Exception:
        _log.exception("mod %s: persisted state is unreadable", entry.owner)
        return None
    if not isinstance(document, dict) or document.get("v") != FORMAT_VERSION:
        return None
    classes = document.get("classes")
    return classes if isinstance(classes, dict) else None


def restore(obj: Any) -> bool:
    """Give a registered object the state stored for its identity and run `on_restore`.
    Returns whether stored state was applied. Never raises for stored data."""
    entry = _require_entry(obj)
    _track(obj)
    stored_key = _key(entry, obj)
    if stored_key is None:
        return False
    values = _memory.get((entry.owner, entry.name, stored_key))
    if values is None:
        classes = _document(entry)
        table = None if classes is None else classes.get(entry.name)
        values = table.get(stored_key) if isinstance(table, dict) else None
    if not isinstance(values, dict):
        return False
    for attr in entry.attrs:
        if attr in values:
            try:
                setattr(obj, attr, json.loads(json.dumps(values[attr])))
            except Exception:
                _log.exception("mod %s: restoring %s.%s failed", entry.owner, entry.cls.__qualname__, attr)
    hook = getattr(obj, "on_restore", None)
    if callable(hook):
        try:
            hook()
        except Exception:
            _log.exception("mod %s: %s.on_restore failed", entry.owner, entry.cls.__qualname__)
    return True


def restore_if_registered(obj: Any) -> bool:
    """`restore(obj)` that returns False for an object whose class is not registered."""
    return _entry_for(obj) is not None and restore(obj)


def snapshot(obj: Any) -> bool:
    """Keep the object's current state for the next object created for the same identity
    (a game that drops and rebuilds the object between saves). Returns whether it did."""
    entry = _entry_for(obj)
    if entry is None:
        return False
    stored_key = _key(entry, obj)
    if stored_key is None:
        return False
    try:
        _memory[(entry.owner, entry.name, stored_key)] = _state(entry, obj)
    except PersistError:
        _log.exception("mod %s: snapshot failed", entry.owner)
        return False
    return True


def forget(target: Any, key: str | int | None = None) -> None:
    """Drop the state of one identity: `forget(obj)`, or `forget(cls, key)`. The object
    stays usable; its state is removed from memory and from the stored document."""
    entry = _require_entry(target)
    stored_key = _key(entry, target) if key is None and not isinstance(target, type) else (
        None if key is None else str(key))
    if stored_key is None:
        raise PersistError("forget(cls, key) needs a key")
    _memory.pop((entry.owner, entry.name, stored_key), None)
    if not isinstance(target, type):
        entry.instances.pop(id(target), None)
    if _backend is None:
        return
    try:
        store = _backend(entry.owner)
        document = store.get(STORE_KEY)
        if isinstance(document, dict) and document.get("v") == FORMAT_VERSION:
            table = document.get("classes", {}).get(entry.name)
            if isinstance(table, dict) and stored_key in table:
                updated = json.loads(json.dumps(document))
                del updated["classes"][entry.name][stored_key]
                store[STORE_KEY] = updated
    except Exception:
        _log.exception("mod %s: forget failed", entry.owner)


# -- capture -------------------------------------------------------------------

@dataclass
class CaptureReport:
    saved: int = 0
    pruned: int = 0
    skipped: int = 0
    written: bool = False


def _live(entry: _Entry) -> list[Any]:
    objects = []
    for reference in list(entry.instances.values()):
        obj = reference()
        if obj is not None:
            objects.append(obj)
    return objects


def capture(context: Any = None) -> dict[str, CaptureReport]:
    """Write the state of every live registered object (and of the dropped ones whose
    identity still exists) into its mod's document, pruning identities that no longer exist.
    Call it when the game writes its own save. Never raises: a failing mod is logged."""
    reports: dict[str, CaptureReport] = {}
    if _backend is None:
        return reports
    anchor_cache: dict[str, set[str] | None] = {}
    owners: dict[str, list[_Entry]] = {}
    for entry in _entries.values():
        owners.setdefault(entry.owner, []).append(entry)
    for owner, entries in owners.items():
        try:
            reports[owner] = _capture_owner(owner, entries, context, anchor_cache)
        except Exception:
            _log.exception("mod %s: capturing persisted state failed", owner)
    return reports


def _anchors(identity: Identity | None, context: Any, cache: dict[str, set[str] | None]) -> set[str] | None:
    if identity is None or identity.anchors is None:
        return None
    if identity.name not in cache:
        try:
            found = identity.anchors(context)
            cache[identity.name] = None if found is None else {str(item) for item in found}
        except Exception:
            _log.exception("identity %r: listing existing objects failed; nothing is pruned", identity.name)
            cache[identity.name] = None
    return cache[identity.name]


def _capture_owner(owner: str, entries: list[_Entry], context: Any,
                   anchor_cache: dict[str, set[str] | None]) -> CaptureReport:
    report = CaptureReport()
    store = _backend(owner)
    document = store.get(STORE_KEY)
    if isinstance(document, dict) and isinstance(document.get("v"), int) and document["v"] > FORMAT_VERSION:
        if owner not in _doc_warned:
            _doc_warned.add(owner)
            _log.warning("mod %s: persisted state was written by a newer version; it is left untouched", owner)
        return report
    classes: dict[str, Any] = {}
    if isinstance(document, dict) and document.get("v") == FORMAT_VERSION and isinstance(document.get("classes"), dict):
        classes = json.loads(json.dumps(document["classes"]))

    for entry in entries:
        table = classes.get(entry.name)
        table = table if isinstance(table, dict) else {}
        classes[entry.name] = table
        live: dict[str, dict[str, Any]] = {}
        for obj in _live(entry):
            object_key = _key(entry, obj)
            if object_key is None:
                report.skipped += 1
                continue
            if object_key in live and "duplicate" not in entry.warned:
                entry.warned.add("duplicate")
                _log.warning("mod %s: two live %s objects share the key %s; the later one is stored",
                             owner, entry.cls.__qualname__, object_key)
            try:
                live[object_key] = _state(entry, obj)
            except PersistError as error:
                report.skipped += 1
                _log.error("mod %s: %s", owner, error)
        for memory_key, values in list(_memory.items()):
            if memory_key[:2] == (owner, entry.name) and memory_key[2] not in live:
                table[memory_key[2]] = values
        table.update(live)
        report.saved += len(live)

        anchors = _anchors(entry.identity, context, anchor_cache)
        alive = _attr(entry.cls, "persist_alive")
        for stored_key in [name for name in table if name not in live]:
            if callable(alive):
                try:
                    keep = bool(alive(stored_key))
                except Exception:
                    _log.exception("mod %s: %s.persist_alive failed", owner, entry.cls.__qualname__)
                    keep = True
            elif entry.identity is not None:
                keep = anchors is None or stored_key in anchors
            else:
                keep = False
            if not keep:
                del table[stored_key]
                _memory.pop((owner, entry.name, stored_key), None)
                report.pruned += 1
        if not table:
            del classes[entry.name]

    updated = {"v": FORMAT_VERSION, "classes": classes} if classes else None
    if updated is not None:
        size = len(json.dumps(updated, ensure_ascii=False).encode("utf-8"))
        if size > MAX_BYTES:
            _log.warning("mod %s: persisted state is %d bytes, over the %d byte limit; this save keeps the previous "
                         "state (persist fewer or smaller values)", owner, size, MAX_BYTES)
            return report
    if updated is None:
        if STORE_KEY in store:
            del store[STORE_KEY]
            report.written = True
    elif store.get(STORE_KEY) != updated:
        store[STORE_KEY] = updated
        report.written = True
    return report
