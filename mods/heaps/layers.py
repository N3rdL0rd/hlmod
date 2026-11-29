"""The layered resource filesystem: one resolution of "which file does the
game get for this path", shared by the runtime overlay and by Python code.

Pure Python (no `hlmod`, no game), so it is unit-testable and usable from
scripts. `LayeredFS` holds, in precedence order,

1. `replace()` registrations (an exact path -> a file; first registered wins),
2. mounted layers - `.pak` archives (`add_pak`) and loose directories
   (`add_dir`) - ordered by `priority` (higher wins; a tie goes to the layer
   mounted first),
3. the optional `base`: the game's own filesystem (a thin adapter in the
   game, a dict or `PakFile` in tests).

and the transform chain (`heaps.transform`) with the size policy and the
byte cache that every access path shares. The runtime overlay in
`heaps/__init__.py` asks `LayeredFS.resolve()` for each path the game reads
and serves the resulting `Source` through `LayeredFS.produce()`; the Python
view (`exists`, `read`, `entry`, `list`, `paths`, `source_of`) uses the very
same two calls, so precedence is written once.
"""

from __future__ import annotations

import contextlib
import fnmatch
import logging
import os
import stat as _stat
import sys
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from . import _cache as _bytecache, pak as _pak
except ImportError:  # loaded by file path (framework tests)
    import importlib.util

    def _sibling(module_name: str, filename: str):
        module = sys.modules.get(module_name)
        if module is None:
            spec = importlib.util.spec_from_file_location(module_name, Path(__file__).with_name(filename))
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
        return module

    _bytecache = _sibling("heaps_layers_cache", "_cache.py")
    _pak = _sibling("heaps_layers_pak", "pak.py")

_log = logging.getLogger("heaps")

DEFAULT_PRIORITY = 0
GAME = "game"
REPLACE = "replace"
CHECKSUM_CHUNK = 1 << 20

# Files that a layer replaces wholesale, with a better way to change them.
WHOLESALE_WARNINGS = {
    "data.cdb": "replaces the game's data.cdb wholesale (every other mod's data edits that are not "
                "heaps.cdb / dcmod.data patches are lost with it); prefer heaps.cdb or dcmod.data patches, "
                "which merge with other mods and are applied on top of whatever data.cdb is served",
}

DIR = object()   # `Layer.stat` answer: the path is a directory
DISK = object()  # `produce` answer: too big to cache, read ranges from the source
VIEW = object()  # `produce` answer: serve `source.view()` itself (an untransformed pak entry: zero copy)


class LayerClosedError(OSError):
    """A resource of a layer that has been unmounted."""


def _clean(path: str) -> str:
    return path.replace("\\", "/").strip("/")


def _adler(blocks: Iterable[bytes | memoryview]) -> int:
    value = 1
    for block in blocks:
        value = zlib.adler32(block, value)
    return value & 0xFFFFFFFF


# -- sources: one file as seen through one layer ---------------------------

class Source:
    """A file, as served by `origin` (a layer name, `"replace"` or `"game"`)."""

    is_dir = False
    in_memory = False  # `view()` is a zero-copy window, valid while the layer is mounted

    def __init__(self, path: str, origin: str) -> None:
        self.path = path
        self.origin = origin

    @property
    def size(self) -> int:
        raise NotImplementedError

    @property
    def token(self) -> Any:
        """Identifies this version of the content (a cache-key part); None: never cache."""
        raise NotImplementedError

    def view(self) -> bytes | memoryview:
        raise NotImplementedError

    def read(self) -> bytes:
        return bytes(self.view())

    def read_range(self, position: int, length: int) -> bytes:
        return bytes(self.view()[position:position + length])

    def checksum(self) -> int:
        """Adler-32 of the contents (stored in a pak, computed otherwise)."""
        return _adler([self.view()])


class PakSource(Source):
    in_memory = True

    def __init__(self, path: str, layer: PakLayer, entry) -> None:
        super().__init__(path, layer.name)
        self.layer = layer
        self._entry = entry

    @property
    def size(self) -> int:
        return self._entry.size

    @property
    def token(self) -> Any:
        return (self.layer.serial,)

    def view(self) -> bytes | memoryview:
        if self.layer.closed:
            raise LayerClosedError(f"{self.path}: layer {self.layer.name!r} was unmounted")
        return self._entry.data

    def checksum(self) -> int:
        if self.layer.closed:
            raise LayerClosedError(f"{self.path}: layer {self.layer.name!r} was unmounted")
        return self._entry.compute_checksum()


class FileSource(Source):
    """A loose file on disk, read as the game reads it."""

    def __init__(self, path: str, origin: str, file: Path) -> None:
        super().__init__(path, origin)
        self.file = file

    @property
    def size(self) -> int:
        return self.file.stat().st_size

    @property
    def token(self) -> Any:
        info = self.file.stat()
        return (str(self.file), info.st_mtime_ns, info.st_size)

    def view(self) -> bytes:
        return self.file.read_bytes()

    def read_range(self, position: int, length: int) -> bytes:
        with self.file.open("rb") as handle:
            handle.seek(position)
            return handle.read(length)

    def checksum(self) -> int:
        def blocks() -> Iterator[bytes]:
            with self.file.open("rb") as handle:
                while block := handle.read(CHECKSUM_CHUNK):
                    yield block
        return _adler(blocks())


class BaseSource(Source):
    """A file of the base (the game's own filesystem); never cached."""

    def __init__(self, path: str, base) -> None:
        super().__init__(path, GAME)
        self._base = base

    @property
    def size(self) -> int:
        return len(self.view())

    @property
    def token(self) -> Any:
        return None

    def view(self) -> bytes:
        return bytes(self._base.read(self.path))


class DirEntry:
    """A directory: the union of the directories at its path in every layer."""

    is_dir = True
    size = None

    def __init__(self, path: str, origin: str) -> None:
        self.path = path
        self.origin = origin


# -- layers ----------------------------------------------------------------

class Layer:
    kind = "layer"

    def __init__(self, name: str, priority: int, owner: Any, path: Path | None, serial: int) -> None:
        self.name = name
        self.priority = priority
        self.owner = owner
        self.path = path
        self.serial = serial
        self.closed = False

    @property
    def owner_id(self) -> str | None:
        return getattr(self.owner, "id", None) if self.owner is not None else None

    def stat(self, path: str) -> Source | object | None:
        raise NotImplementedError

    def listdir(self, path: str) -> list[tuple[str, bool]]:
        raise NotImplementedError

    def paths(self) -> Iterator[str]:
        raise NotImplementedError

    def count(self) -> int:
        return sum(1 for _ in self.paths())

    def close(self) -> None:
        self.closed = True

    def describe(self) -> str:
        owner = f", mod {self.owner_id}" if self.owner_id else ""
        return f"{self.name!r} ({self.kind}, priority {self.priority}{owner})"


class PakLayer(Layer):
    """A `.pak` archive. Indexed once at mount (a path -> entry map), so a
    lookup is one dict hit however big the archive is; contents are read
    lazily from the memory map."""

    kind = "pak"

    def __init__(self, archive, name: str, priority: int, owner: Any, path: Path | None, serial: int, *,
                 owns_archive: bool) -> None:
        super().__init__(name, priority, owner, path, serial)
        self.archive = archive
        self._owns = owns_archive
        self._files: dict[str, Any] = {}
        self._dirs: dict[str, list[tuple[str, bool]]] = {}
        self._index(archive.root, "")

    def _index(self, directory, prefix: str) -> None:
        children = self._dirs[prefix] = []
        for entry in directory.children:
            full = f"{prefix}/{entry.name}" if prefix else entry.name
            if hasattr(entry, "children"):
                children.append((entry.name, True))
                self._index(entry, full)
            else:
                children.append((entry.name, False))
                self._files[full] = entry

    def stat(self, path: str) -> Source | object | None:
        entry = self._files.get(path)
        if entry is not None:
            return PakSource(path, self, entry)
        return DIR if path in self._dirs else None

    def listdir(self, path: str) -> list[tuple[str, bool]]:
        return self._dirs.get(path, [])

    def paths(self) -> Iterator[str]:
        return iter(self._files)

    def count(self) -> int:
        return len(self._files)

    def close(self) -> None:
        if self.closed:
            return
        super().close()
        self._files, self._dirs = {}, {}
        if self._owns:
            try:
                self.archive.close()
            except BufferError:
                # A slice of the map is still alive somewhere (a read in flight); the map
                # is released when that last slice goes away.
                _log.debug("Pak layer %s: archive still referenced, mmap released later", self.name)


class DirLayer(Layer):
    """A directory of loose files."""

    kind = "dir"

    def __init__(self, root: Path, name: str, priority: int, owner: Any, serial: int) -> None:
        super().__init__(name, priority, owner, root, serial)
        self.root = root

    def stat(self, path: str) -> Source | object | None:
        candidate = self.root / path if path else self.root
        try:
            mode = os.stat(candidate).st_mode
        except OSError:
            return None
        if _stat.S_ISREG(mode):
            return FileSource(path, self.name, candidate)
        if _stat.S_ISDIR(mode):
            return DIR
        return None

    def listdir(self, path: str) -> list[tuple[str, bool]]:
        try:
            with os.scandir(self.root / path if path else self.root) as scan:
                return sorted((item.name, item.is_dir()) for item in scan)
        except OSError:
            return []

    def paths(self) -> Iterator[str]:
        for directory, _, files in os.walk(self.root):
            relative = Path(directory).relative_to(self.root).as_posix()
            for name in files:
                yield name if relative == "." else f"{relative}/{name}"


class _ReplacementDirs:
    """The directories that `replace()` registrations imply: a replaced path
    below a directory lists there (and makes the directory exist) even when
    no layer or base file does. Listing-only; not a mounted layer."""

    name = REPLACE

    def __init__(self, replacements: list[_Replacement]) -> None:
        self._replacements = replacements

    def holds(self, path: str) -> bool:
        """Whether some replaced resource lies below directory `path`."""
        prefix = f"{path}/" if path else ""
        return any(item.resource.startswith(prefix) and item.resource != path for item in self._replacements)

    def listdir(self, path: str) -> list[tuple[str, bool]]:
        prefix = f"{path}/" if path else ""
        found: dict[str, bool] = {}
        for item in self._replacements:
            if item.resource.startswith(prefix):
                name, slash, _ = item.resource[len(prefix):].partition("/")
                found[name] = found.get(name, False) or bool(slash)
        return sorted(found.items())


@dataclass
class _Replacement:
    resource: str
    file: Path
    owner: Any


@dataclass(frozen=True)
class LayerInfo:
    name: str
    kind: str
    priority: int
    owner: str | None
    path: Path | None
    entries: int


@dataclass
class _Transform:
    priority: int
    id: int
    pattern: str
    fn: Callable[..., Any]
    owner: Any
    max_size: int | None  # None: the filesystem-wide `max_transform_size`
    view: bool            # `fn` takes a read-only memoryview instead of bytes


class Resolution:
    """The outcome of `LayeredFS.resolve`: a winning `source`, or the
    `directories` (layers holding a directory at the path, best first), or
    neither (the base, if any, answers)."""

    __slots__ = ("source", "directories")

    def __init__(self, source: Source | None, directories: list[Layer]) -> None:
        self.source = source
        self.directories = directories


# -- base filesystems (the lowest layer; optional) ---------------------------

class _DictBase:
    """A mapping `path -> bytes` as a base filesystem."""

    def __init__(self, files: Mapping[str, bytes]) -> None:
        self.files = {_clean(path): data for path, data in files.items()}
        self.dirs: dict[str, dict[str, bool]] = {"": {}}
        for path in self.files:
            parts = path.split("/")
            for depth in range(len(parts)):
                parent = "/".join(parts[:depth])
                self.dirs.setdefault(parent, {})[parts[depth]] = depth < len(parts) - 1
                if depth < len(parts) - 1:
                    self.dirs.setdefault("/".join(parts[:depth + 1]), {})

    def exists(self, path: str) -> bool:
        return path in self.files or path in self.dirs

    def is_dir(self, path: str) -> bool:
        return path in self.dirs

    def read(self, path: str) -> bytes:
        return self.files[path]

    def listdir(self, path: str) -> list[tuple[str, bool]]:
        return sorted(self.dirs.get(path, {}).items())

    def paths(self) -> Iterable[str]:
        return self.files


class _PakBase:
    """An opened `PakFile` as a base filesystem."""

    def __init__(self, archive) -> None:
        self.layer = PakLayer(archive, GAME, 0, None, None, 0, owns_archive=False)

    def exists(self, path: str) -> bool:
        return self.layer.stat(path) is not None

    def is_dir(self, path: str) -> bool:
        return self.layer.stat(path) is DIR

    def read(self, path: str) -> bytes:
        return self.layer.stat(path).read()

    def listdir(self, path: str) -> list[tuple[str, bool]]:
        return self.layer.listdir(path)

    def paths(self) -> Iterable[str]:
        return self.layer.paths()


def _coerce_base(base):
    if base is None or hasattr(base, "listdir"):
        return base
    if isinstance(base, Mapping):
        return _DictBase(base)
    if hasattr(base, "root") and hasattr(base, "entry"):
        return _PakBase(base)
    raise TypeError("base must be a mapping of path -> bytes, a PakFile, or an object with "
                    "exists/is_dir/read/listdir")


# -- the filesystem ------------------------------------------------------------

class LayeredFS:
    """See the module docstring. Paths are the game's resource paths
    (`sfx/hit.wav`, `/` separated, no leading slash; `""` is the root)."""

    def __init__(self, base=None, *, max_transform_size: int = _bytecache.DEFAULT_MAX_TRANSFORM_SIZE,
                 cache_size: int = _bytecache.DEFAULT_CACHE_SIZE) -> None:
        self.max_transform_size = max_transform_size
        self._cache_size = cache_size
        self.cache = _bytecache.ByteCache(max(cache_size, max_transform_size))
        self.generation = 0
        self.activate: Callable[[Any], Any] = lambda owner: contextlib.nullcontext()
        self._layers: list[Layer] = []
        self._replacements: list[_Replacement] = []
        self._replacement_dirs = _ReplacementDirs(self._replacements)
        self._transforms: list[_Transform] = []
        self._serial = 0
        self._transform_sequence = 0
        self._checked: set[str] = set()
        self._warned: set[tuple] = set()
        self._skip_logged: set[tuple[str, int]] = set()
        self.base = base

    @property
    def base(self):
        return self._base

    @base.setter
    def base(self, value) -> None:
        self._base = _coerce_base(value)
        self.invalidate()

    # -- cache and policy ---------------------------------------------------

    def configure(self, *, max_transform_size: int | None = None, cache_size: int | None = None) -> None:
        if max_transform_size is not None:
            self.max_transform_size = max(0, int(max_transform_size))
            self._skip_logged.clear()
        if cache_size is not None:
            self._cache_size = max(0, int(cache_size))
        self._fit_cache()
        self.invalidate()

    def _fit_cache(self) -> None:
        """The cache bound is the requested size, but never below the largest
        resource a transform may produce (it would be recomputed on every read)."""
        largest = max([self.max_transform_size] + [item.max_size for item in self._transforms
                                                   if item.max_size is not None])
        self.cache.set_limit(max(self._cache_size, largest))

    def invalidate(self) -> None:
        self.generation += 1
        self.cache.clear()

    # -- mounting -----------------------------------------------------------

    def _next_serial(self) -> int:
        self._serial += 1
        return self._serial

    def _default_name(self, path: Path, owner: Any) -> str:
        label = path.name or str(path)
        owner_id = getattr(owner, "id", None)
        return f"{owner_id}:{label}" if owner_id else label

    def _insert(self, layer: Layer) -> None:
        index = next((i for i, other in enumerate(self._layers) if other.priority < layer.priority),
                     len(self._layers))
        self._layers.insert(index, layer)
        self._checked.clear()
        self.invalidate()

    def mount_pak(self, archive, *, priority: int = DEFAULT_PRIORITY, name: str | None = None,
                  owner: Any = None) -> PakLayer:
        """Mount a `.pak` as a layer. `archive` is a path (opened here with
        `PakFile.open`, closed when the layer is unmounted) or an already-open
        `PakFile` (left open: the caller closes it). Raises `FileNotFoundError`
        for a missing file and `PakError` for a file that is not a valid pak."""
        if isinstance(archive, (str, os.PathLike)):
            path = Path(archive)
            archive = self._open_pak(path)
            owns = True
        else:
            path, owns = None, False
        layer = PakLayer(archive, name or self._default_name(path or Path("pak"), owner), int(priority), owner,
                         path, self._next_serial(), owns_archive=owns)
        try:
            self._insert(layer)
            self._announce(layer)
        except BaseException:
            self.unmount(layer)
            raise
        return layer

    @staticmethod
    def _open_pak(path: Path):
        if not path.exists():
            raise FileNotFoundError(f"pak {path} does not exist")
        if not path.is_file():
            raise _pak.PakError(f"{path} is not a file")
        try:
            return _pak.PakFile.open(path)
        except _pak.PakError as error:
            raise _pak.PakError(f"{path} is not a usable pak: {error}") from error
        except (ValueError, OSError) as error:  # an empty file cannot be mapped, bad UTF-8 names...
            raise _pak.PakError(f"{path} is not a usable pak: {error}") from error

    def mount_dir(self, directory: str | Path, *, priority: int = DEFAULT_PRIORITY, name: str | None = None,
                  owner: Any = None) -> DirLayer:
        root = Path(directory)
        layer = DirLayer(root, name or self._default_name(root, owner), int(priority), owner, self._next_serial())
        self._insert(layer)
        return layer

    def unmount(self, layer: Layer) -> None:
        """Remove a layer (idempotent), close its archive if this filesystem opened it, and drop
        every cached resource. Entries the game already loaded stay loaded."""
        if layer in self._layers:
            self._layers.remove(layer)
        layer.close()
        self._checked.clear()
        self.invalidate()

    def replace(self, resource: str, file: str | Path, owner: Any = None) -> Callable[[], None]:
        """`replace()` semantics: serve `file` for the exact path `resource`, above every layer. Returns the undo."""
        source = Path(file)
        if not source.is_file():
            raise FileNotFoundError(f"{source} does not exist")
        item = _Replacement(_clean(resource), source, owner)
        self._replacements.append(item)
        self.invalidate()

        def remove() -> None:
            if item in self._replacements:
                self._replacements.remove(item)
                self.invalidate()

        return remove

    # -- transforms ---------------------------------------------------------

    def add_transform(self, pattern: str, fn: Callable[..., bytes], *, priority: int = 0, owner: Any = None,
                      max_size: int | None = None, view: bool = False) -> Callable[[], None]:
        """Chain `fn(path, data) -> bytes` for paths matching the `fnmatch`
        glob `pattern`: higher priority first, then registration order.
        `max_size` (bytes) overrides `max_transform_size` for this transform;
        `view=True` hands `fn` a read-only `memoryview` instead of `bytes`."""
        self._transform_sequence += 1
        entry_id = self._transform_sequence
        item = _Transform(priority, entry_id, pattern, fn, owner, None if max_size is None else max(0, int(max_size)),
                          bool(view))
        index = next((i for i, other in enumerate(self._transforms) if other.priority < priority),
                     len(self._transforms))
        self._transforms.insert(index, item)
        self._fit_cache()
        self.invalidate()

        def remove() -> None:
            before = len(self._transforms)
            self._transforms = [other for other in self._transforms if other.id != entry_id]
            if len(self._transforms) != before:
                self._fit_cache()
                self.invalidate()

        return remove

    def matching(self, path: str) -> list[_Transform]:
        return [item for item in self._transforms if fnmatch.fnmatchcase(path, item.pattern)]

    def transforms_for(self, path: str) -> list[tuple[Callable[..., bytes], Any]]:
        return [(item.fn, item.owner) for item in self.matching(path)]

    def transform_patterns(self) -> list[str]:
        return [item.pattern for item in self._transforms]

    def limit_of(self, item: _Transform) -> int:
        """The largest resource `item` is applied to."""
        return self.max_transform_size if item.max_size is None else item.max_size

    def eligible(self, path: str, size: int, matching: list[_Transform] | None = None) -> bool:
        """Whether any transform matching `path` takes a resource of `size`
        bytes; each one that does not is reported once (`skip_transform`)."""
        found = False
        for item in self.matching(path) if matching is None else matching:
            if size > self.limit_of(item):
                self.skip_transform(item, path, size)
            else:
                found = True
        return found

    def apply_transforms(self, path: str, data: bytes | memoryview) -> bytes:
        """Run the chain over `data`. A transform whose size limit is below
        the current size is skipped (and reported); a `view` transform sees a
        memoryview, so the original is not copied for it; the other kinds get
        `bytes`."""
        for item in self.matching(path):
            if len(data) > self.limit_of(item):
                self.skip_transform(item, path, len(data))
                continue
            owner = item.owner
            argument = memoryview(data).toreadonly() if item.view else bytes(data)
            with self.activate(owner):
                try:
                    result = item.fn(path, argument)
                except Exception:
                    _log.exception("Resource transform from mod %s failed on %s; skipped",
                                   getattr(owner, "id", "<unowned>"), path)
                    continue
            if not isinstance(result, (bytes, bytearray, memoryview)):
                _log.error("Resource transform for %s returned %s, not bytes; skipped", path, type(result).__name__)
                continue
            data = bytes(result)
        return data if isinstance(data, bytes) else bytes(data)

    def skip_transform(self, item: _Transform, path: str, size: int) -> None:
        key = (path, item.id)
        if key in self._skip_logged:
            return
        self._skip_logged.add(key)
        owner = getattr(item.owner, "id", None) or "<unowned>"
        limit = self.limit_of(item)
        setting = (f"its max_size={limit}" if item.max_size is not None
                   else f"max_transform_size={limit}")
        _log.warning("Not applying resource transform %r from mod %s to %s: %d bytes is over %s "
                     "(raise it with heaps.configure(max_transform_size=...) or heaps.transform(..., max_size=...)); "
                     "the game gets the resource without it", item.pattern, owner, path, size, setting)

    # -- resolution (the one place precedence lives) -------------------------

    def resolve(self, path: str) -> Resolution:
        """The layers' answer for `path`: a file `Source` (a replacement, else
        the best layer holding a file there), or the layers holding a
        directory there. The base is not consulted."""
        path = _clean(path)
        if ".." in path.split("/"):
            return Resolution(None, [])
        for item in self._replacements:
            if item.resource == path:
                return Resolution(FileSource(path, REPLACE, item.file), [])
        if path not in self._checked and len(self._layers) > 1:
            self._checked.add(path)
            self._check_collisions(path)
        directories: list[Layer] = [self._replacement_dirs] if self._replacement_dirs.holds(path) else []
        for layer in self._layers:
            found = layer.stat(path)
            if found is None:
                continue
            if found is DIR:
                directories.append(layer)
            elif not directories:
                return Resolution(found, [])
        return Resolution(None, directories)

    def _check_collisions(self, path: str) -> None:
        """One warning for a path several layers hold with differing content."""
        hits = [(layer, found) for layer in self._layers
                if isinstance(found := layer.stat(path), Source)]
        if len(hits) < 2:
            return
        winner_layer, winner = hits[0]
        shadowed = []
        for layer, source in hits[1:]:
            if not self._identical(winner, source):
                shadowed.append(layer)
        key = (path, winner_layer.serial, tuple(layer.serial for layer in shadowed))
        if shadowed and key not in self._warned:
            self._warned.add(key)
            _log.warning("Resource %s is in several layers: %s wins over %s", path, winner_layer.describe(),
                         ", ".join(layer.describe() for layer in shadowed))

    @staticmethod
    def _identical(first: Source, second: Source) -> bool:
        try:
            return first.size == second.size and first.checksum() == second.checksum()
        except OSError:
            return False

    def _announce(self, layer: Layer) -> None:
        """Mount-time diagnostics: collisions with the other layers, and files
        that replace something whole."""
        if len(self._layers) > 1:
            for path in layer.paths():
                self._checked.add(path)
                self._check_collisions(path)
        for path, advice in WHOLESALE_WARNINGS.items():
            if isinstance(layer.stat(path), Source):
                _log.warning("Layer %s contains %s, which %s", layer.describe(), path, advice)

    # -- serving ------------------------------------------------------------

    def produce(self, source: Source, *, transform: bool = True) -> bytes | object:
        """The final content of a layer file: transformed bytes (cached),
        `VIEW` for an untransformed pak entry (serve `source.view()`, a zero-copy
        window on the memory map), or `DISK` for an untransformed loose file too
        big for the cache (read it in ranges)."""
        path = source.path
        if not transform:
            return VIEW
        transforms = self.matching(path)
        token = source.token
        key = (path, token)
        if token is not None:
            hit = self.cache.get(key)
            if hit is not None:
                return hit
        size = source.size
        if transforms and not self.eligible(path, size, transforms):
            transforms = []
        if not transforms:
            if source.in_memory:
                return VIEW
            if size > self.cache.limit:
                return DISK
            data = source.view()
        else:
            data = self.apply_transforms(path, source.view())
        if token is not None:
            self.cache.put(key, data)
        return data

    def layer_children(self, path: str) -> list[str]:
        """Names directly below directory `path` across every layer holding it,
        each once, sorted. (The base's children are not included.)"""
        names: set[str] = set()
        for layer in self.resolve(path).directories:
            names.update(name for name, _ in layer.listdir(_clean(path)))
        return sorted(names)

    # -- the Python view ----------------------------------------------------

    def entry(self, path: str) -> Source | DirEntry | None:
        """What `path` is: a `Source` (`.origin`, `.size`, `.read()`, `.view()`,
        `.checksum()`), a `DirEntry`, or None."""
        path = _clean(path)
        resolution = self.resolve(path)
        if resolution.source is not None:
            return resolution.source
        if resolution.directories:
            return DirEntry(path, resolution.directories[0].name)
        base = self._base
        if base is not None and (path == "" or base.exists(path)):
            return DirEntry(path, GAME) if path == "" or base.is_dir(path) else BaseSource(path, base)
        return None

    def exists(self, path: str) -> bool:
        return self.entry(path) is not None

    def is_dir(self, path: str) -> bool:
        found = self.entry(path)
        return found is not None and found.is_dir

    def source_of(self, path: str) -> str | None:
        """`"replace"`, a layer name, `"game"` (the base), or None when nothing has `path`."""
        found = self.entry(path)
        return None if found is None else found.origin

    def read(self, path: str, *, transform: bool = True) -> bytes:
        """The bytes the game would get for `path`: precedence applied and,
        unless `transform=False`, the transform chain (with the size policy)."""
        found = self.entry(path)
        if found is None:
            raise FileNotFoundError(path)
        if found.is_dir:
            raise IsADirectoryError(path)
        if isinstance(found, BaseSource):
            data = found.read()
            if transform and self.eligible(found.path, len(data)):
                data = self.apply_transforms(found.path, data)
            return data
        data = self.produce(found, transform=transform)
        return found.read() if data is DISK or data is VIEW else data

    def list(self, directory: str = "") -> list[str]:
        """Child paths of `directory` over every layer and the base, each once, sorted."""
        directory = _clean(directory)
        found = self.entry(directory)
        if found is None:
            raise FileNotFoundError(directory)
        if not found.is_dir:
            raise NotADirectoryError(directory)
        names = set(self.layer_children(directory))
        if self._base is not None and (directory == "" or self._base.is_dir(directory)):
            names.update(name for name, _ in self._base.listdir(directory))
        return sorted(f"{directory}/{name}" if directory else name for name in names)

    def paths(self, pattern: str | None = None) -> list[str]:
        """Every file path (replacements, layers and base), each once, sorted,
        optionally filtered by an `fnmatch` glob (`*` also matches `/`)."""
        found = {item.resource for item in self._replacements}
        for layer in self._layers:
            found.update(layer.paths())
        if self._base is not None:
            found.update(self._base_paths())
        return sorted(path for path in found if pattern is None or fnmatch.fnmatchcase(path, pattern))

    def _base_paths(self) -> Iterable[str]:
        base = self._base
        if hasattr(base, "paths"):
            return base.paths()
        out: list[str] = []
        pending = [""]
        while pending:
            directory = pending.pop()
            for name, is_dir in base.listdir(directory):
                child = f"{directory}/{name}" if directory else name
                (pending if is_dir else out).append(child)
        return out

    def layers(self) -> list[LayerInfo]:
        """The mounted layers, highest precedence first."""
        return [LayerInfo(layer.name, layer.kind, layer.priority, layer.owner_id, layer.path, layer.count())
                for layer in self._layers]

    def close(self) -> None:
        """Unmount every layer (closing the archives this filesystem opened)."""
        for layer in list(self._layers):
            self.unmount(layer)
