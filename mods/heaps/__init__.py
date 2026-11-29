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
`exists`), and wraps `Loader.fs` in an overlay that consults the layered
filesystem (`heaps.fs`, see `layers.py`: `replace()` registrations, then
mod-mounted `.pak` archives and loose directories ordered by priority)
before falling back to the game's own filesystem - the same "loose files
shadow the packed/embedded originals" workflow Heaps itself uses for local
dev builds, generalized to any number of independently-installed mods and
to the way Heaps games layer `.pak` files.

Overridden and transformed resources are served on every access path the
game's `FileEntry` offers - `getBytes`/`getText`, the entry's own
`open`/`skip`/`readByte`/`read`/`close` stream (what `hxd.fs.FileInput` and
`hxd.res.Image.getSize` use), `readBytes`/`size` where the game's Heaps has
them, `getSign` - from one cached copy of the final bytes, and loose files
and directories show up in `FileEntry.iterator`, `exists`, `getRoot` and
`dir`, and so do `replace()`d paths. See `docs/heaps.md` for what Dead Cells really calls.
"""

import logging
from collections.abc import Callable
from pathlib import Path

import hlmod
from hlobj import HlObject, HlObjectMeta, hltype
from modcore import Registration, scheduler
from modcore._lifecycle import _activate

from . import cdb, events, layers, pak

MOD_INFO = {"id": "heaps", "version": "0.5.0", "dependencies": ["modcore>=0.2"]}

__all__ = ["add_overlay_dir", "add_pak", "cdb", "configure", "events", "fs", "invalidate_cache", "layers", "pak",
           "replace", "transform"]

_log = logging.getLogger("heaps")

_LOADER_HOOKS = ("hxd.res.Loader.load", "hxd.res.Loader.loadCache", "hxd.res.Loader.exists", "hxd.res.Loader.dir")
_FRAME_HOOKS = ("hxd.$Timer.update", "hxd.App.mainLoop")

_installed = False
_OverlayFileSystem: type | None = None
_OverlayFileEntry: type | None = None
_bytes_fields: tuple[int, int, int] | None = None
_overlay_fs = None

# The layered resource filesystem: replacements, mounted paks and directories
# in precedence order, the game's own filesystem as the base, the transform
# chain, and the byte cache shared by every access path (see `layers`).
fs = layers.LayeredFS()
fs.activate = _activate


def configure(*, max_transform_size: int | None = None, cache_size: int | None = None) -> None:
    """Tune how the overlay serves resources.

    `max_transform_size` (default 32 MiB): transforms are applied eagerly - the
    whole original in memory - only to resources up to this size; a bigger
    one (a long music Ogg, say) is left alone by that transform with a
    one-time warning naming the mod, the pattern and this setting, and the
    game reads the original as before. `heaps.transform(..., max_size=...)`
    overrides it for one transform. A loose override file or a pak entry is
    always served whatever its size; transforms just skip it.

    `cache_size` (default 128 MiB): bound on the total bytes of rewritten
    resources kept for reuse. Never smaller than `max_transform_size`. A loose
    file bigger than the cache is not held in memory at all: `getBytes` reads
    it whole, but `open`/`read`/`readBytes` read ranges straight from disk. A
    pak entry that no transform touches is never cached either: it is read
    straight from the memory-mapped archive."""
    fs.configure(max_transform_size=max_transform_size, cache_size=cache_size)


def invalidate_cache() -> None:
    """Forget every cached rewritten resource, so the next read recomputes
    it. Called automatically when a transform, replacement or layer is added
    or removed; call it yourself if what one of your transforms returns
    depends on state that just changed."""
    fs.invalidate()


def add_overlay_dir(path: str | Path, *, priority: int = layers.DEFAULT_PRIORITY,
                    name: str | None = None) -> Registration:
    """Mount a directory of loose override files as a layer, ordered with the
    pak layers by `priority` (higher wins; a tie goes to the layer mounted
    first) and always below `replace()`, above the game's own resources.
    Safe to call before the game's resource loader exists yet - the directory
    is just queued until `hxd.Res.init*()` actually runs. Mounting a
    directory that is already mounted does nothing. The returned
    `Registration` unmounts it; unloading the owning mod does so
    automatically."""
    resolved = Path(path)
    existing = next((layer for layer in fs._layers
                     if isinstance(layer, layers.DirLayer) and layer.root == resolved), None)
    if existing is not None:
        return Registration(lambda: None)
    layer = None

    def remove() -> None:
        if layer is not None:
            fs.unmount(layer)

    registration = Registration(remove)
    layer = fs.mount_dir(resolved, priority=priority, name=name, owner=registration.owner)
    return registration


def add_pak(path: str | Path, *, priority: int = layers.DEFAULT_PRIORITY, name: str | None = None) -> Registration:
    """Mount a `.pak` archive as a layer on top of the game's resources, the
    way Heaps games layer their own paks - but without touching the game's
    `res.pak`. Every file in it is served as if it lay in the resource
    tree: an entry at a path the game already has replaces it, a new path
    becomes loadable, directories merge in listings, `heaps.transform` and
    `heaps.cdb` apply to it like to any resource.

    Layers are ordered by `priority` (higher wins; a tie goes to the layer
    mounted first), together with `add_overlay_dir` directories; `replace()`
    is above all of them and the game's own files below (see
    `docs/heaps.md`). A path in two layers with different content logs one
    warning naming both. The archive is memory-mapped and read lazily, so
    it can be gigabytes; it is opened here (a missing or corrupt file
    raises `FileNotFoundError` / `heaps.pak.PakError` immediately - there is
    no 2 GiB limit, unlike the game's own reader), and stays mapped until
    the returned `Registration` is closed or the owning mod unloads. Safe to
    call before the game's resource loader exists. `name` defaults to
    `<mod id>:<file name>`."""
    layer = None

    def remove() -> None:
        if layer is not None:
            fs.unmount(layer)

    registration = Registration(remove)
    try:
        layer = fs.mount_pak(Path(path), priority=priority, name=name, owner=registration.owner)
    except BaseException:
        registration.close()
        raise
    return registration


def replace(resource: str, file: str | Path) -> Registration:
    """Serve `file` whenever the game reads the resource at game path
    `resource` (`sfx/weapon/hit.wav`), on every access path (`getBytes`,
    `open`/`read`, `readBytes`). The file is read from disk as the game
    reads it (an edit shows up on the next load, no reload) and may be any
    size. First-registered wins, and beats every layer (loose directories
    and paks). The resource also shows in the listing of its directory (a
    new path is added, an existing one stays listed once) and a directory
    that exists only through replacements exists for the game. The returned
    `Registration` removes it, listing included; unloading the owning mod
    does so automatically."""
    remove = None
    registration = Registration(lambda: remove())
    remove = fs.replace(resource, Path(file), owner=registration.owner)
    return registration


def transform(pattern: str, fn: Callable[[str, bytes], bytes], *, priority: int = 0,
              max_size: int | None = None, view: bool = False) -> Registration:
    """Rewrite resources as the game reads them: for every resource whose
    path matches the `fnmatch` glob `pattern` (`*` also matches `/`), `fn(path,
    data)` receives the bytes - the game's original, or a loose or pak layer
    file that replaced it - and returns the bytes the game should see instead.

        heaps.transform("lang/*.po", lambda path, data: data + b"\\nmsgid ...")

    Transforms chain in priority order (higher first), then registration
    order. The returned `Registration` removes it, and unloading the owning
    mod does so automatically. Every way the game reads a matching resource
    - `getBytes()`, `getText()`, the entry's `open`/`read` stream,
    `readBytes` - sees the rewrite, computed once and cached (see
    `configure` for the cache).
    A transform that raises is logged and skipped - the game still gets valid
    bytes.

    Size: a resource bigger than `max_size` bytes is left alone by this
    transform (default: `configure`'s `max_transform_size`, 32 MiB), with one
    warning per resource naming the mod, the pattern and the setting. Pass a
    larger `max_size` to transform big resources on purpose. While it runs,
    the source and the result are both in memory (the result stays cached,
    and `configure`'s `cache_size` is never below the largest `max_size`),
    so a transform of a many-hundred-MiB resource costs that much RAM twice.

    `view=True` makes `fn` receive a read-only `memoryview` of the source
    instead of `bytes`: for a resource served from a mounted pak that is
    the memory-mapped archive itself, so a transform that only reads (a
    checksum, a patch of a few ranges built into a new `bytes`) does not
    first copy the source. The view is valid only during the call; do not
    keep it. Resources from loose files and from the game's own filesystem
    are read into memory either way.

    `heaps.cdb` is built on this."""
    remove = None
    registration = Registration(lambda: remove())
    remove = fs.add_transform(pattern, fn, priority=priority, owner=registration.owner, max_size=max_size,
                              view=view)
    return registration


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


_FORWARD = object()  # content mode: serve the wrapped entry untouched
_DISK = layers.DISK  # content mode: read ranges straight from the loose file


def _write_into(out, offset: int, chunk: bytes) -> None:
    """Copy `chunk` into a `haxe.io.Bytes` at `offset`, bounds-checked."""
    _, length_field, raw_field = _bytes_layout()
    pointer = getattr(out, "_hlmod_ptr", out)
    length = hlmod.get_obj_field(pointer, length_field)
    if offset < 0 or offset + len(chunk) > length:
        raise IndexError(f"Writing {len(chunk)} bytes at {offset} overruns a {length} byte buffer")
    raw = hlmod.get_obj_field(pointer, raw_field)
    hlmod.bytes_write(getattr(raw, "_hlmod_ptr", raw), offset, chunk)


_array_fields: tuple[int, int, int] | None = None
_dyn_type: int | None = None


def _array_layout() -> tuple[int, int, int]:
    """(type index, `array` field, `length` field) of `hl.types.ArrayObj`,
    what an `Array<FileEntry>` compiles to."""
    global _array_fields
    if _array_fields is None:
        array_type = hlmod.type_index_for_name("hl.types.ArrayObj")
        _array_fields = (array_type, _field_index(array_type, "array"), _field_index(array_type, "length"))
    return _array_fields


def _dynamic_type() -> int:
    """Type index of `Dynamic`, the element type of an `ArrayObj`'s backing array."""
    global _dyn_type
    if _dyn_type is None:
        index = 0
        while hlmod.inspect_native(index)["kind"] != "dyn":
            index += 1
        _dyn_type = index
    return _dyn_type


def _array_items(array) -> list:
    """The elements of a Haxe `Array<T>` of objects, as a Python list. The
    array itself is never touched: a pak entry's `iterator()` hands out its
    own internal `subs` array."""
    if array is None:
        return []
    _, array_field, length_field = _array_layout()
    pointer = getattr(array, "_hlmod_ptr", array)
    native = hlmod.get_obj_field(pointer, array_field)
    native = getattr(native, "_hlmod_ptr", native)
    return [hlmod.array_get(native, index) for index in range(hlmod.get_obj_field(pointer, length_field))]


def _make_array(items: list) -> hlmod.HlPtr:
    array_type, array_field, length_field = _array_layout()
    array = hlmod.alloc_obj(array_type)
    hlmod.set_obj_field(array, array_field, hlmod.array_new(_dynamic_type(), items))
    hlmod.set_obj_field(array, length_field, len(items))
    return array


def _iterator_children(iterator) -> list:
    if iterator is None:
        return []
    pointer = getattr(iterator, "_hlmod_ptr", iterator)
    return _array_items(hlmod.get_obj_field(pointer, _field_index(pointer.type_index, "a")))


def _make_iterator(iterator_type: int, items: list) -> hlmod.HlPtr:
    iterator = hlmod.alloc_obj(iterator_type)
    hlmod.set_obj_field(iterator, _field_index(iterator_type, "a"), _make_array(items))
    hlmod.set_obj_field(iterator, _field_index(iterator_type, "i"), 0)
    hlmod.set_obj_field(iterator, _field_index(iterator_type, "l"), len(items))
    return iterator


def _sign_of(head: bytes) -> int:
    """`FileEntry.getSign`: the first four bytes as a little-endian Int32."""
    return int.from_bytes(bytes(head[:4]).ljust(4, b"\0"), "little", signed=True)


def _literal_prefix(pattern: str) -> str:
    for index, char in enumerate(pattern):
        if char in "*?[":
            return pattern[:index]
    return pattern


def _may_hold_matches(directory: str) -> bool:
    """Whether some transform's glob could match a resource below
    `directory` (`*` matches `/` too, so only the literal prefix of the glob
    can rule a directory out)."""
    prefix = f"{directory}/" if directory else ""
    for pattern in fs.transform_patterns():
        literal = _literal_prefix(pattern)
        if literal.startswith(prefix) or prefix.startswith(literal):
            return True
    return False


def _declared_size(entry) -> int | None:
    """An original entry's size when the game's Heaps can tell without
    reading it (`FileEntry.size`), else None."""
    try:
        return _call_method(entry, "get_size")
    except Exception:  # no such method, or the entry doesn't implement it
        return None


def _produce(entry):
    """The content of an overlay file entry: its (overridden and
    transformed) bytes, `_FORWARD` when the original entry should answer
    untouched, `_DISK` for a loose file too big to cache (read in ranges) or
    `layers.VIEW` for a pak entry served straight from its memory map. Bytes
    land in the shared bounded cache, once per file version."""
    path, source = entry._path, entry._source
    if source is not None:
        entry._key = (path, source.token)
        try:
            return fs.produce(source)
        except layers.LayerClosedError as error:
            raise FileNotFoundError(str(error)) from error
    entry._key = key = (path, None)
    hit = fs.cache.get(key)
    if hit is not None:
        return hit
    wrapped = entry._wrapped
    transforms = fs.matching(path)
    if not transforms:
        return _FORWARD
    declared = _declared_size(wrapped)
    if declared is not None and not fs.eligible(path, declared, transforms):
        return _FORWARD
    data = _read_bytes(_call_method(wrapped, "getBytes"))
    if not fs.eligible(path, len(data), transforms):
        return _FORWARD
    data = fs.apply_transforms(path, data)
    fs.cache.put(key, data)
    return data


# Methods the overlay entry answers itself. Everything else on `FileEntry`
# (`path`, `watch`, `loadBitmap`, ...) is forwarded to the entry being
# wrapped, because on a real Heaps entry those are abstract and only the
# concrete class (a pak entry, a local file...) knows the answers.
# `getText` is deliberately *not* forwarded: the inherited implementation
# calls `this.getBytes()`, which must reach the overlay's rewritten bytes.
_OWN_ENTRY_METHODS = frozenset({
    "new", "getBytes", "getText", "getSign", "open", "skip", "readByte", "read", "close", "load",
    "readBytes", "get_size", "iterator", "get_isDirectory",
})


# What a loose file or directory (no entry to forward to) answers for the
# abstract `FileEntry` getters: the base class throws "path() not
# implemented" for them, and the game calls them while loading (Dead Cells'
# `Assets.init`).
_LOOSE_ENTRY_ANSWERS = {
    "get_path": lambda self: self._path,
    "get_directory": lambda self: self._path.rpartition("/")[0],
    "get_extension": lambda self: self._path.rpartition(".")[2].lower() if "." in self._path.rpartition("/")[2] else "",
    "get_isAvailable": lambda self: True,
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
    `hxd.fs.FileEntry` base: it serves its own bytes through every access
    path the entry offers (`getBytes`, the `open`/`read` stream, `readBytes`
    where the game's Heaps has it), lists directories, and forwards every
    other method to the entry it wraps, if any."""
    global _OverlayFileSystem, _OverlayFileEntry

    loader_carrier = _bind(hlmod.type_index_for_name("hxd.res.Loader"))
    entry_base = _bind(entry_type_index)
    entry_methods = {method["name"]: method for method in hlmod.inspect_native(entry_type_index)["methods"]}
    name_field = _field_index(entry_type_index, "name")
    iterator_type = entry_methods["iterator"]["return_type"]["type_index"] if "iterator" in entry_methods else None

    def entry_init(self, path: str, kind: str, source=None, wrapped=None):
        entry_base.__init__(self)
        if name_field is not None:
            hlmod.set_obj_field(self._hlmod_ptr, name_field, path.rpartition("/")[2])
        self._path = path
        self._kind = kind
        self._source = source
        self._wrapped = wrapped
        self._position = 0
        self._mode = None
        self._key = None
        self._generation = -1

    def content(self):
        """The resource's bytes, `_FORWARD`, `_DISK` or a pak view (see `_produce`)."""
        if self._generation == fs.generation:
            mode = self._mode
            if mode is layers.VIEW:
                return self._source.view()
            if mode is not None:
                return mode
            data = fs.cache.get(self._key)
            if data is not None:
                return data
        self._generation = fs.generation
        data = _produce(self)
        self._mode = data if data is _FORWARD or data is _DISK or data is layers.VIEW else None
        return self._source.view() if data is layers.VIEW else data

    def directory_passthrough(name):
        def call(self, *args):
            if self._wrapped is not None:
                return _call_method(self._wrapped, name, *args)
            return getattr(entry_base, name)(self, *args)
        return call

    def file_method(name):
        """A decorator: `fn` serves files; a directory entry sends the call
        to the directory it wraps (or the base class when it wraps nothing)."""
        passthrough = directory_passthrough(name)

        def decorate(fn):
            def method(self, *args):
                if self._kind == "dir":
                    return passthrough(self, *args)
                return fn(self, *args)
            return method
        return decorate

    def span(self, position: int, length: int) -> bytes:
        data = content(self)
        if data is _DISK:
            return self._source.read_range(position, length)
        return data[position:position + length]

    @file_method("getBytes")
    def entry_get_bytes(self):
        data = content(self)
        if data is _FORWARD:
            return _call_method(self._wrapped, "getBytes")
        if data is _DISK:
            data = self._source.view()
        return _make_bytes(data)

    @file_method("getSign")
    def entry_get_sign(self):
        if content(self) is _FORWARD:
            return _call_method(self._wrapped, "getSign")
        return _sign_of(span(self, 0, 4))

    @file_method("open")
    def entry_open(self):
        self._position = 0
        if content(self) is _FORWARD:
            _call_method(self._wrapped, "open")

    @file_method("skip")
    def entry_skip(self, count):
        if content(self) is _FORWARD:
            return _call_method(self._wrapped, "skip", count)
        self._position += count

    @file_method("readByte")
    def entry_read_byte(self):
        if content(self) is _FORWARD:
            return _call_method(self._wrapped, "readByte")
        chunk = span(self, self._position, 1)
        if not chunk:
            raise EOFError(f"readByte past the end of {self._path}")
        self._position += 1
        return chunk[0]

    @file_method("read")
    def entry_read(self, out, position, count):
        if content(self) is _FORWARD:
            return _call_method(self._wrapped, "read", out, position, count)
        chunk = span(self, self._position, count)
        if len(chunk) != count:
            raise EOFError(f"read of {count} bytes at {self._position} runs past the end of {self._path}")
        _write_into(out, position, chunk)
        self._position += count

    @file_method("close")
    def entry_close(self):
        self._position = 0
        if content(self) is _FORWARD:
            _call_method(self._wrapped, "close")

    @file_method("load")
    def entry_load(self, on_ready):
        if on_ready is not None:
            on_ready()

    @file_method("readBytes")
    def entry_read_bytes(self, out, out_position, position, count):
        if content(self) is _FORWARD:
            return _call_method(self._wrapped, "readBytes", out, out_position, position, count)
        chunk = span(self, position, count)
        _write_into(out, out_position, chunk)
        return len(chunk)

    @file_method("get_size")
    def entry_get_size(self):
        data = content(self)
        if data is _FORWARD:
            return _call_method(self._wrapped, "get_size")
        return self._source.size if data is _DISK else len(data)

    def entry_get_is_directory(self):
        return self._kind == "dir"

    def list_directory(entry) -> list:
        """A directory's children as the game should see them: the original
        filesystem's (rewritten where the overlay touches them) plus the
        layers' own files and directories, each name once."""
        overlay = _overlay_fs
        seen: set[str] = set()
        children = []
        if entry._wrapped is not None:
            for child in _iterator_children(_call_method(entry._wrapped, "iterator")):
                child_path = _call_method(child, "get_path")
                seen.add(child_path)
                children.append(overlay._wrap(child_path, child))
        for name in fs.layer_children(entry._path):
            child_path = f"{entry._path}/{name}" if entry._path else name
            if child_path not in seen:
                seen.add(child_path)
                children.append(overlay._entry(child_path, None, overlay._plan(child_path)))
        return children

    def entry_iterator(self):
        if self._kind != "dir":
            return directory_passthrough("iterator")(self)
        return _make_iterator(iterator_type, list_directory(self))

    namespace = {
        "__init__": entry_init, "getBytes": entry_get_bytes, "getSign": entry_get_sign, "open": entry_open,
        "skip": entry_skip, "readByte": entry_read_byte, "read": entry_read, "close": entry_close,
        "load": entry_load, "readBytes": entry_read_bytes, "get_size": entry_get_size,
        "get_isDirectory": entry_get_is_directory, "iterator": entry_iterator,
    }
    for name in tuple(namespace):
        if name != "__init__" and name not in entry_methods:
            del namespace[name]  # e.g. `readBytes`/`get_size` on a Heaps that predates them
    for name in entry_methods:
        if name not in _OWN_ENTRY_METHODS:
            namespace[name] = _forwarder(name, getattr(entry_base, name))
    OverlayFileEntry = HlObjectMeta("OverlayFileEntry", (entry_base,), namespace)

    class OverlayFileSystem(loader_carrier, implements=[fs_type_index]):
        def __init__(self, base_fs):
            super().__init__()
            self._base_fs = base_fs

        def _plan(self, path):
            """(winning layer file or None, layers holding a directory at
            `path`, transforms matching `path`)."""
            try:
                resolution = fs.resolve(path)
                return resolution.source, resolution.directories, fs.transforms_for(path)
            except Exception:
                _log.exception("Resource overlay lookup failed for %s; serving the game's own file", path)
                return None, [], []

        def _entry(self, path, base, plan):
            """The entry to hand the game for `path`, given the original
            `base` entry (None if the game has none) - or `base` itself when
            nothing the overlay does touches it."""
            loose, directories, transforms = plan
            if loose is not None:
                return OverlayFileEntry(path, "file", source=loose)
            if base is None:
                return OverlayFileEntry(path, "dir")
            is_directory = None
            if transforms:
                is_directory = bool(_call_method(base, "get_isDirectory"))
                if not is_directory:
                    return OverlayFileEntry(path, "file", wrapped=base)
            if (directories or _may_hold_matches(path)) and (is_directory or _call_method(base, "get_isDirectory")):
                return OverlayFileEntry(path, "dir", wrapped=base)
            return base

        def _wrap(self, path, base):
            """For listings: the overlay's view of a child the original
            filesystem already has."""
            plan = self._plan(path)
            if plan[0] is None and not plan[1] and not plan[2] and not _may_hold_matches(path):
                return base
            return self._entry(path, base, plan)

        def get(self, path):
            plan = self._plan(path)
            loose, directories, transforms = plan
            if loose is None and not transforms and not directories and not _may_hold_matches(path):
                return _call_method(self._base_fs, "get", path)
            if loose is not None or (directories and not _call_method(self._base_fs, "exists", path)):
                base = None
            else:
                # Fetch the base entry now so a missing resource still raises
                # from `get` exactly as it would without hlmod.
                base = _call_method(self._base_fs, "get", path)
            return self._entry(path, base, plan)

        def exists(self, path):
            loose, directories, _ = self._plan(path)
            return loose is not None or bool(directories) or _call_method(self._base_fs, "exists", path)

        def getRoot(self):
            base = _call_method(self._base_fs, "getRoot")
            _, directories, _ = self._plan("")
            return self._entry("", base, (None, directories, []))

        def dir(self, path):
            entry = self.get(path)
            if getattr(entry, "_kind", None) == "dir":
                return _make_array(list_directory(entry))
            return _make_array(_iterator_children(_call_method(entry, "iterator")))

        def dispose(self):
            _call_method(self._base_fs, "dispose")

    _OverlayFileEntry = OverlayFileEntry
    _OverlayFileSystem = OverlayFileSystem


class _GameBase:
    """The game's original `hxd.fs.FileSystem` as the base of `heaps.fs`."""

    def __init__(self, base_fs) -> None:
        self._fs = base_fs

    def exists(self, path: str) -> bool:
        return bool(_call_method(self._fs, "exists", path))

    def is_dir(self, path: str) -> bool:
        return self.exists(path) and bool(_call_method(_call_method(self._fs, "get", path), "get_isDirectory"))

    def read(self, path: str) -> bytes:
        return _read_bytes(_call_method(_call_method(self._fs, "get", path), "getBytes"))

    def listdir(self, path: str) -> list[tuple[str, bool]]:
        entry = _call_method(self._fs, "get", path) if path else _call_method(self._fs, "getRoot")
        children = []
        for child in _iterator_children(_call_method(entry, "iterator")):
            child_path = _call_method(child, "get_path")
            children.append((child_path.rpartition("/")[2], bool(_call_method(child, "get_isDirectory"))))
        return children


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
    global _overlay_fs
    fs.base = _GameBase(base_fs)
    _overlay_fs = _OverlayFileSystem(base_fs)
    hlmod.set_obj_field(loader_ptr, fs_field, _overlay_fs)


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
