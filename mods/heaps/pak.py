"""Reader and writer for Heaps `.pak` archives (`hxd.fmt.pak`).

Pure Python with no dependency on the running game, so it works from a mod,
the REPL, or a standalone script (see `tools/res.py`). Reads are zero-copy
over an `mmap`, which matters: a real game's `res.pak` is gigabytes.

    from heaps.pak import PakFile

    with PakFile.open("res.pak") as pak:
        text = pak.read("data.cdb")
        for path in pak.paths("atlas/*.png"):
            ...

    pak = PakFile.from_dir("my_assets")
    pak.add("hello.txt", b"hi")
    pak.write("mod.pak")

Layout (all integers little-endian): `PAK`, version byte (1 = a 64-byte
build stamp follows the header), int32 header size, int32 data size,
[stamp], the entry tree, `DATA`, then file contents. An entry is a name
length byte, name, a kind byte (bit 0 = directory, bit 1 = 64-bit data
offset), then either an int32 child count or {offset, int32 size, int32
Adler-32}.

Size limits (what the format and the game really allow). Dead Cells' own
reader (`hxd.fmt.pak.Reader`, checked in `hlboot.dat`) reads the header size,
data size, every entry size and every data offset as signed int32 and then
seeks with `headerSize + offset` in Haxe `Int`, so a pak the *game* can load
must keep every entry start (`headerSize + offset`), every entry size and the
total data size at or below 2^31 - 1 (`MAX_GAME_PAK`). The game ignores the
kind-byte bit 1: an entry using it desynchronises its reader. That bit is a
wide-offset extension (read by DCCM and by this module) for archives that
only tools consume. So:

* `PakFile.write()` (strict, the default) raises `PakError` when the archive
  could not be loaded by the game; nothing is truncated or wrapped.
* `PakFile.write(wide=True)` also accepts archives past 2 GiB by writing
  64-bit offsets for entries starting beyond 2^31 - 1. A single entry is still
  limited to 2^31 - 1 bytes (int32 size field) and the header-size field is an
  int32 too. The int32 data-size header field cannot hold a larger total; it is
  informational (neither the game nor this reader uses it) and is stored as the
  total modulo 2^32.
* Reading is bounded only by the file: offsets are Python ints over an `mmap`.
  A negative int32 offset/size (a 32-bit value past 2 GiB) is reported as
  corrupt rather than reinterpreted.

Memory: reads are zero-copy; `write()` streams every entry in `CHUNK_SIZE`
(1 MiB) pieces, never holding an entry in RAM. Peak heap use is the serialised
header (about 35 bytes per entry; about 250 KB for the game's own pak) plus
one chunk, whether the archive is 1 MB or 4 GB. File-backed entries
(`add_file()`, `from_dir()`) are read in chunks too; entries that came from an
opened pak are `mmap` slices, so only reclaimable page cache grows.
"""

from __future__ import annotations

import fnmatch
import mmap
import os
import struct
import zlib
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import BinaryIO

STAMP_SIZE = 64
CHUNK_SIZE = 1 << 20
MAX_GAME_PAK = 0x7FFFFFFF
_INT32_MAX = 0x7FFFFFFF
_DIRECTORY = 1
_WIDE_OFFSET = 2


class PakError(ValueError):
    """The data is not a valid `.pak`, or an operation cannot apply to it."""


class PakEntry:
    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name


class PakDir(PakEntry):
    __slots__ = ("children",)

    def __init__(self, name: str = "") -> None:
        super().__init__(name)
        self.children: list[PakEntry] = []

    def child(self, name: str) -> PakEntry | None:
        for entry in self.children:
            if entry.name == name:
                return entry
        return None


class PakFileEntry(PakEntry):
    """A file. Its bytes are `data` (bytes or a memoryview) or, for entries
    added with `PakFile.add_file`, live on disk at `path` and are only read
    in chunks (`chunks()`); `.data` then maps the file on demand."""

    __slots__ = ("_data", "path", "_size", "checksum")

    def __init__(self, name: str, data: bytes | memoryview = b"", checksum: int | None = None, *,
                 path: str | Path | None = None, size: int | None = None) -> None:
        super().__init__(name)
        self._data = data
        self.path = None if path is None else Path(path)
        self._size = size
        self.checksum = checksum

    @property
    def data(self) -> bytes | memoryview:
        if self.path is None:
            return self._data
        if self._size == 0:
            return b""
        with open(self.path, "rb") as source:
            return memoryview(mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ))

    @data.setter
    def data(self, value: bytes | memoryview) -> None:
        self._data = value
        self.path = None
        self._size = None

    @property
    def size(self) -> int:
        return len(self._data) if self.path is None else self._size

    def chunks(self, chunk_size: int = CHUNK_SIZE) -> Iterator[bytes | memoryview]:
        """The contents in pieces of at most `chunk_size` bytes."""
        if self.path is None:
            view = memoryview(self._data).cast("B")
            for start in range(0, len(view), chunk_size):
                yield view[start:start + chunk_size]
            return
        total = 0
        with open(self.path, "rb") as source:
            while True:
                block = source.read(chunk_size)
                if not block:
                    break
                total += len(block)
                yield block
        if total != self._size:
            raise PakError(f"{str(self.path)!r} changed size while packing ({self._size} -> {total} bytes)")

    def compute_checksum(self) -> int:
        if self.checksum is None:
            value = 1
            for block in self.chunks():
                value = zlib.adler32(block, value)
            self.checksum = value & 0xFFFFFFFF
        return self.checksum


def _split(path: str) -> list[str]:
    parts = [part for part in PurePosixPath(path.replace("\\", "/")).parts if part not in ("/", ".")]
    if not parts or ".." in parts:
        raise PakError(f"Invalid pak path: {path!r}")
    return parts


def _same_file(first: str | Path, second: str | Path) -> bool:
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


class PakFile:
    """An in-memory entry tree whose file contents may still live in a
    memory-mapped source archive."""

    def __init__(self) -> None:
        self.root = PakDir()
        self.stamp: bytes | None = None
        self._source: BinaryIO | None = None
        self._map: mmap.mmap | None = None
        self._view: memoryview | None = None

    # -- loading ---------------------------------------------------------

    @classmethod
    def open(cls, path: str | Path) -> "PakFile":
        """Memory-map `path`. File contents stay valid until `close()`."""
        pak = cls()
        source = open(path, "rb")
        try:
            pak._map = mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ)
            pak._source = source
            pak._view = memoryview(pak._map)
            pak._parse(pak._view)
        except BaseException:
            pak.close()
            source.close()
            raise
        return pak

    @classmethod
    def from_bytes(cls, data: bytes) -> "PakFile":
        pak = cls()
        pak._parse(memoryview(data))
        return pak

    @classmethod
    def from_dir(cls, directory: str | Path) -> "PakFile":
        """Pack every file under `directory` (paths relative to it)."""
        pak = cls()
        base = Path(directory)
        for file in sorted(base.rglob("*")):
            if file.is_file():
                pak.add_file(file.relative_to(base).as_posix(), file)
        return pak

    def _parse(self, view: memoryview) -> None:
        if len(view) < 15 or bytes(view[:3]) != b"PAK":
            raise PakError("Not a Heaps pak: missing PAK signature")
        version = view[3]
        header_size, _data_size = struct.unpack_from("<ii", view, 4)
        position = 12
        if version == 1:
            self.stamp = bytes(view[position:position + STAMP_SIZE])
            position += STAMP_SIZE
        elif version != 0:
            raise PakError(f"Unsupported pak version {version}")
        if header_size < position or header_size > len(view):
            raise PakError(f"Pak header size {header_size} is outside the archive")

        def read_entry() -> PakEntry:
            nonlocal position
            name_length = view[position]
            name = bytes(view[position + 1:position + 1 + name_length]).decode("utf-8")
            position += 1 + name_length
            kind = view[position]
            position += 1
            if kind & _DIRECTORY:
                directory = PakDir(name)
                (count,) = struct.unpack_from("<i", view, position)
                position += 4
                for _ in range(count):
                    directory.children.append(read_entry())
                return directory
            if kind & _WIDE_OFFSET:
                (offset,) = struct.unpack_from("<q", view, position)
                position += 8
            else:
                (offset,) = struct.unpack_from("<i", view, position)
                position += 4
            size, checksum = struct.unpack_from("<iI", view, position)
            position += 8
            if offset < 0 or size < 0:
                raise PakError(f"Entry {name!r} has a negative offset or size ({offset}, {size}); "
                               "32-bit fields cannot address past 2 GiB")
            start = header_size + offset
            if start + size > len(view):
                raise PakError(f"Entry {name!r} points outside the archive")
            return PakFileEntry(name, view[start:start + size], checksum)

        try:
            root = read_entry()
        except (struct.error, IndexError) as error:
            raise PakError("Pak header is truncated") from error
        if not isinstance(root, PakDir):
            raise PakError("Pak root is not a directory")
        self.root = root
        if bytes(view[position:position + 4]) != b"DATA":
            raise PakError("Pak header is corrupt: missing DATA marker")

    def close(self) -> None:
        """Release the memory map. Entries read from the archive become
        invalid; call `detach()` first to keep a copy of what you need."""
        if self._map is not None:
            # Slices export the mapping; release them (later use raises
            # "operation forbidden on released memoryview") or it cannot close.
            for _, entry in self._walk(self.root, ()):
                if isinstance(entry, PakFileEntry) and entry.path is None and isinstance(entry._data, memoryview):
                    entry._data.release()
            if self._view is not None:
                self._view.release()
                self._view = None
            self._map.close()
            self._map = None
        if self._source is not None:
            self._source.close()
            self._source = None

    def detach(self) -> None:
        """Copy every memory-mapped file into ordinary bytes so the archive
        can be closed while this tree stays usable."""
        for _, entry in self._walk(self.root, ()):
            if isinstance(entry, PakFileEntry) and entry.path is None and isinstance(entry._data, memoryview):
                entry.data = bytes(entry._data)

    def __enter__(self) -> "PakFile":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- queries ---------------------------------------------------------

    def _walk(self, directory: PakDir, prefix: tuple[str, ...]) -> Iterator[tuple[str, PakEntry]]:
        for entry in directory.children:
            path = prefix + (entry.name,)
            yield "/".join(path), entry
            if isinstance(entry, PakDir):
                yield from self._walk(entry, path)

    def entry(self, path: str) -> PakEntry | None:
        current: PakEntry = self.root
        for part in _split(path):
            if not isinstance(current, PakDir):
                return None
            found = current.child(part)
            if found is None:
                return None
            current = found
        return current

    def paths(self, pattern: str | None = None) -> Iterator[str]:
        """File paths (not directories), optionally filtered by an
        `fnmatch` glob (`*` also matches `/`)."""
        for path, entry in self._walk(self.root, ()):
            if isinstance(entry, PakFileEntry) and (pattern is None or fnmatch.fnmatchcase(path, pattern)):
                yield path

    def __contains__(self, path: object) -> bool:
        return isinstance(path, str) and isinstance(self.entry(path), PakFileEntry)

    def __len__(self) -> int:
        return sum(1 for _ in self.paths())

    def read(self, path: str) -> bytes:
        """A file's contents as bytes (a copy)."""
        return bytes(self.view(path))

    def view(self, path: str) -> bytes | memoryview:
        """A file's contents without copying (valid until `close()`)."""
        entry = self.entry(path)
        if not isinstance(entry, PakFileEntry):
            raise KeyError(path)
        return entry.data

    def verify(self) -> list[str]:
        """Paths whose stored Adler-32 does not match their contents."""
        bad = []
        for path, entry in self._walk(self.root, ()):
            if isinstance(entry, PakFileEntry) and entry.checksum is not None:
                value = 1
                for block in entry.chunks():
                    value = zlib.adler32(block, value)
                if value & 0xFFFFFFFF != entry.checksum:
                    bad.append(path)
        return bad

    # -- editing ---------------------------------------------------------

    def _directory(self, parts: list[str]) -> PakDir:
        current = self.root
        for part in parts:
            found = current.child(part)
            if found is None:
                found = PakDir(part)
                current.children.append(found)
            elif not isinstance(found, PakDir):
                raise PakError(f"{part!r} is a file, not a directory")
            current = found
        return current

    def add(self, path: str, data: bytes | memoryview, *, replace: bool = True,
            checksum: int | None = None) -> None:
        """Add or replace a file, creating parent directories. `checksum`
        (Adler-32) is computed when omitted."""
        self._insert(path, replace, lambda name: PakFileEntry(name, data, checksum))

    def add_file(self, path: str, source: str | Path, *, replace: bool = True) -> None:
        """Add a file that stays on disk until `write()` streams it (never held
        in memory). The file must not change before then."""
        size = Path(source).stat().st_size
        self._insert(path, replace, lambda name: PakFileEntry(name, path=source, size=size))

    def _insert(self, path: str, replace: bool, make) -> None:
        *parents, name = _split(path)
        if len(name.encode("utf-8")) > 255:
            raise PakError(f"Pak entry name is longer than 255 bytes: {name!r}")
        directory = self._directory(parents)
        existing = directory.child(name)
        if existing is not None:
            if not replace:
                raise PakError(f"{path!r} already exists")
            if isinstance(existing, PakDir):
                raise PakError(f"{path!r} is a directory")
            directory.children.remove(existing)
        directory.children.append(make(name))

    def remove(self, path: str) -> None:
        *parents, name = _split(path)
        directory = self.root
        for part in parents:
            found = directory.child(part)
            if not isinstance(found, PakDir):
                raise KeyError(path)
            directory = found
        entry = directory.child(name)
        if entry is None:
            raise KeyError(path)
        directory.children.remove(entry)

    def merge(self, other: "PakFile", *, overwrite: bool = True) -> None:
        """Copy every file of `other` into this archive. `other`'s contents
        are referenced, not copied (stored checksums are kept), so keep it
        open until this is written."""
        for path, entry in other._walk(other.root, ()):
            if isinstance(entry, PakFileEntry) and (overwrite or path not in self):
                self._insert(path, True, lambda name, entry=entry: PakFileEntry(
                    name, entry._data, entry.checksum, path=entry.path, size=entry._size))

    def extract(self, destination: str | Path, pattern: str | None = None) -> int:
        """Write files (optionally those matching `pattern`) under
        `destination`, streaming each one. Returns how many were written."""
        base = Path(destination)
        count = 0
        for path in self.paths(pattern):
            target = base / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as out:
                for block in self.entry(path).chunks():
                    out.write(block)
            count += 1
        return count

    # -- writing ---------------------------------------------------------

    def write(self, destination: str | Path | BinaryIO, *, wide: bool = False) -> None:
        """Serialise the archive, streaming file contents. Writing to a path
        is atomic. `wide=False` refuses archives the game could not load (see
        the module docstring); `wide=True` allows up to the format's own
        limits using 64-bit offsets. Raises `PakError` rather than truncate.
        Writing over the file this archive is memory-mapped from detaches the
        tree and closes the map first (Windows cannot replace a mapped file)."""
        if isinstance(destination, (str, Path)):
            path = Path(destination)
            if self._source is not None and _same_file(self._source.name, path):
                # Writing over the archive this tree is mapped from: Windows cannot
                # replace a mapped file, and the tree must not read a file it replaces.
                self.detach()
                self.close()
            temporary = path.with_name(path.name + ".tmp")
            try:
                with open(temporary, "wb") as out:
                    self._write(out, wide)
                try:
                    os.replace(temporary, path)
                except PermissionError as error:
                    # Windows: the destination is open or memory-mapped elsewhere (another
                    # PakFile.open of it, the game itself).
                    raise PakError(f"Cannot replace {str(path)!r}: it is open or memory-mapped by another "
                                   f"PakFile or process (close it first): {error}") from error
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
        else:
            self._write(destination, wide)

    def _write(self, out: BinaryIO, wide: bool) -> None:
        stamp = self.stamp
        if stamp is not None and len(stamp) != STAMP_SIZE:
            raise PakError(f"Pak stamp must be exactly {STAMP_SIZE} bytes")
        header = bytearray(b"PAK" + bytes([1 if stamp is not None else 0]) + b"\0" * 8)
        if stamp is not None:
            header += stamp
        files: list[PakFileEntry] = []
        starts: list[int] = []
        offset = 0

        def write_entry(entry: PakEntry) -> None:
            nonlocal offset
            name = entry.name.encode("utf-8")
            if len(name) > 255:
                raise PakError(f"Pak entry name is longer than 255 bytes: {entry.name!r}")
            header.append(len(name))
            header.extend(name)
            if isinstance(entry, PakDir):
                header.append(_DIRECTORY)
                header.extend(struct.pack("<i", len(entry.children)))
                for child in entry.children:
                    write_entry(child)
                return
            assert isinstance(entry, PakFileEntry)
            size = entry.size
            if size > _INT32_MAX:
                raise PakError(f"{entry.name!r} is {size} bytes; a pak entry size is an int32 "
                               f"(at most {_INT32_MAX} bytes)")
            if offset > _INT32_MAX:
                if not wide:
                    raise PakError(f"{entry.name!r} would start at data offset {offset}, past 2 GiB: the game's "
                                   "reader (int32 offsets) cannot load such a pak; write(wide=True) "
                                   "stores 64-bit offsets for tools that understand them")
                header.append(_WIDE_OFFSET)
                header.extend(struct.pack("<q", offset))
            else:
                header.append(0)
                header.extend(struct.pack("<i", offset))
            header.extend(struct.pack("<iI", size, entry.compute_checksum()))
            files.append(entry)
            starts.append(offset)
            offset += size

        write_entry(self.root)
        header.extend(b"DATA")
        header_size = len(header)
        if header_size > _INT32_MAX:
            raise PakError("Pak header is larger than 2 GiB")
        if not wide:
            if offset > MAX_GAME_PAK:
                raise PakError(f"Pak data is {offset} bytes; the game's int32 data size caps a pak at "
                               f"{MAX_GAME_PAK} bytes. Split the content over several paks "
                               "or use write(wide=True) for tool-only archives")
            if starts and header_size + starts[-1] > MAX_GAME_PAK:
                raise PakError(f"An entry would start at file offset {header_size + starts[-1]}, past the "
                               "2^31-1 the game can seek to; split the content over several paks "
                               "or use write(wide=True)")
        struct.pack_into("<iI", header, 4, header_size, offset & 0xFFFFFFFF)
        out.write(header)
        for entry in files:
            for block in entry.chunks():
                out.write(block)
