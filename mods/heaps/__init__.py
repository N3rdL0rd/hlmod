"""Generic Heaps/hxd resource-filesystem overlay.

Every Heaps game picks one of three ways to initialize its resource loader
at compile time (`hxd.Res.initEmbed`, `.initLocal`, or `.initPak`), and the
concrete `hxd.fs.FileSystem` each of those produces is a different class -
compiled-in bytes, loose files on disk, or a packed `.pak` archive. Mods
don't need to know or care which one a given game uses: `hxd.res.Loader.fs`
is always some object implementing the `hxd.fs.FileSystem` interface, and
that interface is the one thing every Heaps game keeps regardless of which
init path it took (`hxd.res.Loader` can't work without it, and DCE can't
strip an interface something else still dispatches through).

This module hooks the first call into `hxd.res.Loader` (`load`, `loadCache`,
`exists`), and wraps `Loader.fs` in an overlay that
checks a list of mod-registered directories for a matching loose file before
falling back to the game's own filesystem - the same "loose files shadow
the packed/embedded originals" workflow Heaps itself uses for local dev
builds, just generalized to any number of independently-installed mods.

Only `FileEntry.getBytes()` is implemented for overridden paths - every
built-in Heaps resource type (Image, Model, Sound, Font, ...) ultimately
reads through it. Streaming reads (`readBytes`/`open`) and directory
listing on an overridden entry are not: nothing in this module needs them,
and faking them well requires knowing a lot more about a specific target
game than this package assumes.
"""

import fnmatch
import logging
from collections.abc import Callable
from pathlib import Path

import hlmod
from hlobj import HlObject, HlObjectMeta, hltype
from modcore import Registration, scheduler
from modcore._lifecycle import _activate

from . import cdb, events, pak

MOD_INFO = {"id": "heaps", "version": "0.2.0", "dependencies": ["modcore>=0.2"]}

__all__ = ["add_overlay_dir", "cdb", "events", "pak", "transform"]

_log = logging.getLogger("heaps")

_LOADER_HOOKS = ("hxd.res.Loader.load", "hxd.res.Loader.loadCache", "hxd.res.Loader.exists", "hxd.res.Loader.dir")
_FRAME_HOOKS = ("hxd.$Timer.update", "hxd.App.mainLoop")

_overlay_dirs: list[Path] = []
_transform_list: list[tuple[int, int, str, Callable[[str, bytes], bytes], Registration]] = []
_transform_sequence = 0
_installed = False
_OverlayFileSystem: type | None = None
_OverlayFileEntry: type | None = None
_bytes_fields: tuple[int, int, int] | None = None


def add_overlay_dir(path: str | Path) -> None:
    """Register a directory of loose override files, checked in registration
    order (first-registered wins) before the game's own resources. Safe to
    call before the game's resource loader exists yet - the directory is
    just queued until `hxd.Res.init*()` actually runs."""
    resolved = Path(path)
    if resolved not in _overlay_dirs:
        _overlay_dirs.append(resolved)


def transform(pattern: str, fn: Callable[[str, bytes], bytes], *, priority: int = 0) -> Registration:
    """Rewrite resources as the game reads them: for every resource whose
    path matches the `fnmatch` glob `pattern` (`*` also matches `/`), `fn(path,
    data)` receives the bytes - the game's original, or a loose overlay file
    that replaced it - and returns the bytes the game should see instead.

        heaps.transform("lang/*.po", lambda path, data: data + b"\\nmsgid ...")

    Transforms chain in priority order (higher first), then registration
    order. The returned `Registration` removes it, and unloading the owning
    mod does so automatically. Only `FileEntry.getBytes()` (and what builds
    on it, like `getText()`) sees the rewrite; a game that streams a
    matching resource through `readBytes`/`open` bypasses it. A transform
    that raises is logged and skipped - the game still gets valid bytes.

    `heaps.cdb` is built on this."""
    global _transform_sequence, _transform_list
    _transform_sequence += 1
    entry_id = _transform_sequence

    def remove() -> None:
        global _transform_list
        _transform_list = [item for item in _transform_list if item[1] != entry_id]

    registration = Registration(remove)
    index = next((i for i, item in enumerate(_transform_list) if item[0] < priority), len(_transform_list))
    _transform_list = [*_transform_list[:index], (priority, entry_id, pattern, fn, registration),
                       *_transform_list[index:]]
    return registration


def _transforms_for(path: str) -> list[tuple[Callable[[str, bytes], bytes], Registration]]:
    return [(item[3], item[4]) for item in _transform_list if fnmatch.fnmatchcase(path, item[2])]


def _apply_transforms(path: str, data: bytes) -> bytes:
    for fn, registration in _transforms_for(path):
        with _activate(registration.owner):
            try:
                result = fn(path, data)
            except Exception:
                owner = registration.owner.id if registration.owner is not None else "<unowned>"
                _log.exception("Resource transform from mod %s failed on %s; skipped", owner, path)
                continue
        if not isinstance(result, (bytes, bytearray, memoryview)):
            _log.error("Resource transform for %s returned %s, not bytes; skipped", path, type(result).__name__)
            continue
        data = bytes(result)
    return data


def _field_index(type_index: int, name: str) -> int | None:
    """A plain data field's index by name, or None if `name` isn't one (it
    may not exist at all, or may be a property with no backing field)."""
    for field in hlmod.inspect_native(type_index)["fields"]:
        if field["name"] == name:
            return field["index"]
    return None


def _field_type_index(type_index: int, name: str) -> int | None:
    """The declared type of a data field by name, or None if `name` isn't
    one - used for `Loader.fs`, where the *declared* type (the
    `hxd.fs.FileSystem` interface) is what `create_subclass`'s `interfaces=`
    needs, not whatever concrete class happens to be assigned to it."""
    for field in hlmod.inspect_native(type_index)["fields"]:
        if field["name"] == name:
            return field["type"]["type_index"]
    return None


def _interface_method_return_type(interface_type_index: int, name: str) -> int:
    """A named method's return type, for a method declared on an HVIRTUAL
    (Haxe interface) type. Interface members show up under `"fields"`, each
    naming a separate HMETHOD/HFUN type that itself has to be inspected to
    read `arguments`/`return_type` - unlike a real class's own methods,
    which `inspect_native` already expands inline under `"methods"`."""
    for field in hlmod.inspect_native(interface_type_index)["fields"]:
        if field["name"] == name:
            return hlmod.inspect_native(field["type"]["type_index"])["return_type"]["type_index"]
    raise LookupError(f"No member named {name!r} on interface type index {interface_type_index}")


def _call_through(findex: int):
    """A call-through method body identical in shape to what the generated
    stubs emit for an ordinary instance method: it calls the original
    bytecode function directly by findex, bypassing virtual dispatch, so
    it works both as `_bind`'s placeholder "inherited" implementation and
    as what a subclass's `super().method()` actually reaches."""
    def method(self, *args):
        return hlmod.call(findex, (self, *args))
    return method


def _bind(type_index: int) -> type:
    """A Python wrapper for an existing native type, purely so it can serve
    as a `create_subclass` base. `HlObjectMeta` only recognizes a method as
    overridable when it appears in the base's own `_hl_methods` *and* has a
    real callable of the same name somewhere in the base's own MRO (used as
    the "inherited" implementation to diff overrides against) - the
    generated stubs get this for free from their per-method bodies, so a
    from-scratch bind needs to synthesize the same call-through bodies from
    `inspect_native` instead of importing a stub module."""
    info = hlmod.inspect_native(type_index)
    fields = {field["name"]: field["index"] for field in info["fields"]}
    methods = {method["name"]: method["name"] for method in info["methods"] if method["name"] != "new"}
    namespace = {name: _call_through(method["findex"]) for method in info["methods"]
                 for name in (method["name"],) if name != "new"}
    namespace["_hl_fields"] = fields
    namespace["_hl_methods"] = methods

    return hltype(type_index)(HlObjectMeta("_Bound", (HlObject,), namespace))


def _bytes_layout() -> tuple[int, int, int]:
    """(type index, `length` field, `b` field) of `haxe.io.Bytes`."""
    global _bytes_fields
    if _bytes_fields is None:
        bytes_type = hlmod.type_index_for_name("haxe.io.Bytes")
        length_field = _field_index(bytes_type, "length")
        raw_field = _field_index(bytes_type, "b")
        if length_field is None or raw_field is None:
            raise RuntimeError("haxe.io.Bytes does not have the expected length/b fields")
        _bytes_fields = (bytes_type, length_field, raw_field)
    return _bytes_fields


def _make_bytes(data: bytes) -> hlmod.HlPtr:
    """A real `haxe.io.Bytes` instance wrapping `data`, built directly from
    its two fields (length: Int, b: hl.Bytes) rather than through a Haxe
    factory function, so arbitrary binary content round-trips exactly -
    `Bytes.ofString` would corrupt anything that isn't valid UTF-8."""
    bytes_type, length_field, raw_field = _bytes_layout()
    instance = hlmod.alloc_obj(bytes_type)
    hlmod.set_obj_field(instance, length_field, len(data))
    hlmod.set_obj_field(instance, raw_field, hlmod.bytes_from(data))
    return instance


_method_cache: dict[tuple[int, str], int] = {}


def _call_method(obj, name: str, *args):
    """Call a method by name on a native object whose static type is not
    wrapped in a Python class (for example the `FileEntry` a game's
    filesystem returns). Dispatches on the object's runtime type, so an
    override such as `GameFileEntry.getBytes` is found rather than the base
    declaration. A *virtual* (a structural view some games, Dead Cells
    included, keep their filesystem behind) has no methods, only closure
    fields, so those are looked up and called instead."""
    pointer = getattr(obj, "_hlmod_ptr", obj)
    type_index = pointer.type_index
    key = (type_index, name)
    findex = _method_cache.get(key)
    if findex is None:
        info = hlmod.inspect_native(type_index)
        if info["kind"] == "virtual":
            for index in range(hlmod.get_virtual_field_count(pointer)):
                if hlmod.get_virtual_field_name(pointer, index) == name:
                    closure = hlmod.get_virtual_field(pointer, index)
                    if closure is None:
                        raise AttributeError(f"{info['name']} has no implementation of {name!r}")
                    if isinstance(closure, hlmod.HlPtr):
                        return hlmod.call_closure(closure, args)
                    return closure(*args)
            raise AttributeError(f"{info['name']} has no member {name!r}")
        for method in info["methods"]:
            if method["name"] == name:
                findex = _method_cache[key] = method["findex"]
                break
        else:
            raise AttributeError(f"{info['name']} has no method {name!r}")
    return hlmod.call(findex, (pointer, *args))


def _read_bytes(haxe_bytes) -> bytes:
    """The contents of a `haxe.io.Bytes` as Python `bytes` (a copy)."""
    _, length_field, raw_field = _bytes_layout()
    pointer = getattr(haxe_bytes, "_hlmod_ptr", haxe_bytes)
    length = hlmod.get_obj_field(pointer, length_field)
    raw = hlmod.get_obj_field(pointer, raw_field)
    return hlmod.bytes_read(getattr(raw, "_hlmod_ptr", raw), 0, length)



# Methods the overlay entry answers itself. Everything else on `FileEntry`
# (`path`, `extension`, `getSign`, `watch`, ...) is forwarded to the entry
# being wrapped, because on a real Heaps entry those are abstract and only
# the concrete class (a pak entry, a local file...) knows the answers.
# `getText` is deliberately *not* forwarded: the inherited implementation
# calls `this.getBytes()`, which must reach the overlay's rewritten bytes.
_OWN_ENTRY_METHODS = frozenset({"new", "getBytes", "getText"})


# What a loose file (no entry to forward to) answers for the abstract
# `FileEntry` getters: the base class throws "path() not implemented" for
# them, and the game calls them while loading (Dead Cells' `Assets.init`).
_LOOSE_ENTRY_ANSWERS = {
    "get_path": lambda self: self._path,
    "get_directory": lambda self: self._path.rpartition("/")[0],
    "get_extension": lambda self: self._path.rpartition(".")[2] if "." in self._path.rpartition("/")[2] else "",
    "get_isAvailable": lambda self: True,
    "get_isDirectory": lambda self: False,
}


def _forwarder(name: str, inherited):
    def method(self, *args):
        wrapped = self._wrapped
        if wrapped is None:
            answer = _LOOSE_ENTRY_ANSWERS.get(name)
            return answer(self) if answer is not None else inherited(self, *args)
        return _call_method(wrapped, name, *args)
    return method


def _build_overlay_classes(fs_type_index: int, entry_type_index: int) -> None:
    """Synthesizes the overlay's FileSystem and FileEntry classes the first
    time they're needed. FileSystem implements `hxd.fs.FileSystem` fresh
    (see create_subclass's `interfaces=`) rather than subclassing any
    particular concrete Heaps class, so this never depends on which
    concrete filesystem - embedded, local, pak, or one a mod itself ships -
    the game uses. FileEntry is an ordinary subclass of the real
    `hxd.fs.FileEntry` base: it serves its own bytes and forwards every other
    method to the entry it wraps, if any."""
    global _OverlayFileSystem, _OverlayFileEntry

    loader_carrier = _bind(hlmod.type_index_for_name("hxd.res.Loader"))
    entry_base = _bind(entry_type_index)
    path_field = _field_index(entry_type_index, "path")

    def entry_init(self, path: str, produce: Callable[[], bytes], wrapped=None):
        entry_base.__init__(self)
        if path_field is not None:
            hlmod.set_obj_field(self._hlmod_ptr, path_field, path)
        self._path = path
        self._produce = produce
        self._wrapped = wrapped
        self._data = None

    def entry_get_bytes(self):
        if self._data is None:
            self._data = self._produce()
        return _make_bytes(self._data)

    namespace = {"__init__": entry_init, "getBytes": entry_get_bytes}
    for method in hlmod.inspect_native(entry_type_index)["methods"]:
        name = method["name"]
        if name not in _OWN_ENTRY_METHODS:
            namespace[name] = _forwarder(name, getattr(entry_base, name))
    OverlayFileEntry = HlObjectMeta("OverlayFileEntry", (entry_base,), namespace)

    class OverlayFileSystem(loader_carrier, implements=[fs_type_index]):
        def __init__(self, base_fs):
            super().__init__()
            self._base_fs = base_fs

        def _find_override(self, path):
            for directory in _overlay_dirs:
                candidate = directory / path
                if candidate.is_file():
                    return candidate
            return None

        def _plan(self, path):
            try:
                return self._find_override(path), _transforms_for(path)
            except Exception:
                _log.exception("Resource overlay lookup failed for %s; serving the game's own file", path)
                return None, []

        def get(self, path):
            candidate, transforms = self._plan(path)
            if candidate is None and not transforms:
                return _call_method(self._base_fs, "get", path)
            if candidate is not None:
                def produce():
                    return _apply_transforms(path, candidate.read_bytes())
                return OverlayFileEntry(path, produce)
            # Fetch the base entry now so a missing resource still raises
            # from `get` exactly as it would without hlmod.
            base_entry = _call_method(self._base_fs, "get", path)

            def produce():
                return _apply_transforms(path, _read_bytes(_call_method(base_entry, "getBytes")))
            return OverlayFileEntry(path, produce, base_entry)

        def exists(self, path):
            return self._plan(path)[0] is not None or _call_method(self._base_fs, "exists", path)

        def getRoot(self):
            return _call_method(self._base_fs, "getRoot")

        def dispose(self):
            _call_method(self._base_fs, "dispose")

    _OverlayFileEntry = OverlayFileEntry
    _OverlayFileSystem = OverlayFileSystem


def _install(loader) -> None:
    """Put the overlay in front of `loader.fs`. Runs from inside the first
    call into `hxd.res.Loader`, never at the moment the game assigns its
    loader: some games (Dead Cells) cast `loader.fs` back to their concrete
    pak class right after assigning it, which an overlay in the way would
    break."""
    global _installed
    if _installed:
        return
    # One attempt only. If the game's loader is not the shape the overlay
    # expects, leave it exactly as the game built it: a mod that cannot add
    # resources is a better outcome than a game that cannot start.
    _installed = True
    try:
        _install_overlay(loader)
    except Exception:
        _log.exception("Could not install the resource overlay; mod resource overrides, "
                       "transforms and heaps.cdb patches are disabled for this game")
        return
    events.resources_ready.emit()


def _install_overlay(loader) -> None:
    loader_ptr = getattr(loader, "_hlmod_ptr", loader)
    loader_type = loader_ptr.type_index
    fs_field, fs_type_index = _field_index(loader_type, "fs"), _field_type_index(loader_type, "fs")
    if fs_field is None:
        raise RuntimeError("hxd.res.Loader does not have the expected `fs` field")

    base_fs = hlmod.get_obj_field(loader_ptr, fs_field)
    entry_type_index = _interface_method_return_type(fs_type_index, "get")

    if _OverlayFileSystem is None:
        _build_overlay_classes(fs_type_index, entry_type_index)

    if base_fs is None:
        raise RuntimeError("hxd.res.Loader.fs is null")
    overlay = _OverlayFileSystem(base_fs)
    hlmod.set_obj_field(loader_ptr, fs_field, overlay)


def _on_frame(result, *args):
    scheduler.tick()
    events.frame.emit()


def initialize() -> None:
    from modcore import postfix_hook, register_hook

    registrations: list[Registration] = []

    def first_loader_use(context, loader, *args):
        for registration in registrations:
            registration.close()
        _install(loader)
        return context.call_next(loader, *args)

    # Every way a game reads resources goes through `hxd.res.Loader`, so the
    # first call into any of these is the first moment the overlay matters.
    for name in _LOADER_HOOKS:
        try:
            findex = hlmod.findex_for_name(name)
        except (NameError, KeyError):
            continue
        registrations.append(register_hook(findex, first_loader_use, priority=1_000_000, safe=True))

    # Drive `modcore.scheduler` and `events.frame` from the engine's own
    # frame loop. Only the first hook point the game has is used, so a game
    # that compiles both never ticks twice per frame.
    for name in _FRAME_HOOKS:
        try:
            findex = hlmod.findex_for_name(name)
        except (NameError, KeyError):
            continue
        postfix_hook(findex, priority=1_000_000, safe=True)(_on_frame)
        break
