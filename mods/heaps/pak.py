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
    __slots__ = ("data", "checksum")

    def __init__(self, name: str, data: bytes | memoryview, checksum: int | None = None) -> None:
        super().__init__(name)
        self.data = data
        self.checksum = checksum

    def compute_checksum(self) -> int:
        if self.checksum is None:
            self.checksum = zlib.adler32(self.data) & 0xFFFFFFFF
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
                pak.add(file.relative_to(base).as_posix(), file.read_bytes())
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
            start = header_size + offset
            if offset < 0 or size < 0 or start + size > len(view):
                raise PakError(f"Entry {name!r} points outside the archive")
            return PakFileEntry(name, view[start:start + size], checksum)

        root = read_entry()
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
                if isinstance(entry, PakFileEntry) and isinstance(entry.data, memoryview):
                    entry.data.release()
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
            if isinstance(entry, PakFileEntry) and isinstance(entry.data, memoryview):
                entry.data = bytes(entry.data)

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
        return [path for path, entry in self._walk(self.root, ())
                if isinstance(entry, PakFileEntry) and entry.checksum is not None
                and zlib.adler32(entry.data) & 0xFFFFFFFF != entry.checksum]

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

    def add(self, path: str, data: bytes | memoryview, *, replace: bool = True) -> None:
        """Add or replace a file, creating parent directories."""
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
        directory.children.append(PakFileEntry(name, data))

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
        are referenced, not copied, so keep it open until this is written."""
        for path, entry in other._walk(other.root, ()):
            if isinstance(entry, PakFileEntry) and (overwrite or path not in self):
                self.add(path, entry.data)

    def extract(self, destination: str | Path, pattern: str | None = None) -> int:
        """Write files (optionally those matching `pattern`) under
        `destination`. Returns how many were written."""
        base = Path(destination)
        count = 0
        for path in self.paths(pattern):
            target = base / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.view(path))
            count += 1
        return count

    # -- writing ---------------------------------------------------------

    def write(self, destination: str | Path | BinaryIO) -> None:
        """Serialise the archive. Writing to a path is atomic. Writing over the file this
        archive is memory-mapped from detaches the tree and closes the map first (Windows
        cannot replace a mapped file)."""
        if isinstance(destination, (str, Path)):
            path = Path(destination)
            if self._source is not None and _same_file(self._source.name, path):
                # Writing over the archive this tree is mapped from: Windows cannot
                # replace a mapped file, and the tree must not read a file it replaces.
                self.detach()
                self.close()
            temporary = path.with_name(path.name + ".tmp")
            with open(temporary, "wb") as out:
                self._write(out)
            try:
                os.replace(temporary, path)
            except PermissionError as error:
                # Windows: the destination is open or memory-mapped elsewhere (another
                # PakFile.open of it, the game itself).
                temporary.unlink(missing_ok=True)
                raise PakError(f"Cannot replace {str(path)!r}: it is open or memory-mapped by another "
                               f"PakFile or process (close it first): {error}") from error
        else:
            self._write(destination)

    def _write(self, out: BinaryIO) -> None:
        stamp = self.stamp
        if stamp is not None and len(stamp) != STAMP_SIZE:
            raise PakError(f"Pak stamp must be exactly {STAMP_SIZE} bytes")
        header = bytearray(b"PAK" + bytes([1 if stamp is not None else 0]) + b"\0" * 8)
        if stamp is not None:
            header += stamp
        contents: list[bytes | memoryview] = []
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
            size = len(entry.data)
            if size > 0x7FFFFFFF:
                raise PakError(f"{entry.name!r} is too large for a pak entry")
            if offset > 0x7FFFFFFF:
                header.append(_WIDE_OFFSET)
                header.extend(struct.pack("<q", offset))
            else:
                header.append(0)
                header.extend(struct.pack("<i", offset))
            header.extend(struct.pack("<iI", size, entry.compute_checksum()))
            contents.append(entry.data)
            offset += size

        write_entry(self.root)
        header.extend(b"DATA")
        struct.pack_into("<ii", header, 4, len(header), offset & 0x7FFFFFFF)
        out.write(header)
        for chunk in contents:
            out.write(chunk)
