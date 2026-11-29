"""Pak size limits and streaming: mocked sizes for the refusal rules, and
sparse files of 2.5 GB for the real >2 GiB paths (skipped when the filesystem
cannot make sparse files). Nothing here writes gigabytes to disk: output goes
to a sink that keeps only the header."""

import importlib.util
import os
import struct
import sys
import tracemalloc
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pak = _load("heaps_pak_large_test", "mods/heaps/pak.py")
GIB = 1 << 30
BIG = 1_250_000_000  # two of these plus a tail pass 2^31 (2.5 GB in total)


class Sink:
    """A write target that discards the data but remembers the header (the first write)."""

    def __init__(self):
        self.header = None
        self.total = 0
        self.tail = b""

    def write(self, data):
        if self.header is None:
            self.header = bytes(data)
        self.total += len(data)
        self.tail = (self.tail + bytes(data[-64:]))[-64:]
        return len(data)


def mocked(size, checksum=0):
    """An entry that claims `size` bytes without any file behind it."""
    return pak.PakFileEntry("x", path="/nonexistent/never-read", size=size, checksum=checksum)


def archive_of(*sizes):
    archive = pak.PakFile()
    for number, size in enumerate(sizes):
        entry = mocked(size)
        entry.name = f"f{number}"
        archive.root.children.append(entry)
    return archive


def sparse_file(path, size):
    with open(path, "wb") as handle:
        handle.truncate(size)
    blocks = getattr(os.stat(path), "st_blocks", None)  # not available on Windows
    if blocks is None or blocks * 512 > 64 << 20:
        raise unittest.SkipTest("cannot rely on sparse files on this platform or filesystem")


def parse_entries(header):
    """(kind, offset, size) of each file of a one-level archive header."""
    position = 12 + (64 if header[3] == 1 else 0)
    assert header[position] == 0 and header[position + 1] == 1  # unnamed root directory
    (count,) = struct.unpack_from("<i", header, position + 2)
    position += 6
    entries = []
    for _ in range(count):
        position += 1 + header[position]
        kind = header[position]
        position += 1
        if kind & 2:
            (offset,) = struct.unpack_from("<q", header, position)
            position += 8
        else:
            (offset,) = struct.unpack_from("<i", header, position)
            position += 4
        (size,) = struct.unpack_from("<i", header, position)
        position += 8
        entries.append((kind, offset, size))
    return entries


def sparse_pak(path, entries):
    """A real pak file with an int32/int64-offset header and sparse contents
    (`entries`: name -> (size, tail bytes written at the very end of the entry))."""
    names = list(entries)
    header = bytearray(b"PAK\0" + b"\0" * 8)
    header += b"\0\1" + struct.pack("<i", len(names))
    offset = 0
    for name in names:
        size = entries[name][0]
        header += bytes([len(name)]) + name.encode()
        header += b"\2" + struct.pack("<q", offset) if offset > 0x7FFFFFFF else b"\0" + struct.pack("<i", offset)
        header += struct.pack("<iI", size, 0)
        offset += size
    header += b"DATA"
    struct.pack_into("<ii", header, 4, len(header), offset & 0x7FFFFFFF)
    with open(path, "wb") as out:
        out.write(header)
        out.truncate(len(header) + offset)
        position = len(header)
        for name in names:
            size, tail = entries[name]
            out.seek(position + size - len(tail))
            out.write(tail)
            position += size


class LimitTests(unittest.TestCase):
    def test_game_limits_are_refused_without_truncation(self):
        for sizes, text in (((1 << 31,), "int32"),                       # one entry too large for any pak
                            ((GIB + GIB // 2, GIB + GIB // 2), "caps a pak"),   # total 3 GiB
                            (((1 << 31) - 1, 2), "caps a pak")):        # total just over int32
            sink = Sink()
            with self.assertRaisesRegex(pak.PakError, text):
                archive_of(*sizes).write(sink)
            self.assertEqual(sink.total, 0, "nothing may be written before the refusal")

    def test_entry_size_limit_applies_to_wide_archives_too(self):
        with self.assertRaisesRegex(pak.PakError, "int32"):
            archive_of(1 << 31).write(Sink(), wide=True)

    def test_start_past_int32_needs_wide_offsets(self):
        # Three entries; the third would start at 2^32 - 2: strict writing names the offset rule.
        with self.assertRaisesRegex(pak.PakError, "past 2 GiB"):
            archive_of((1 << 31) - 1, (1 << 31) - 1, 5).write(Sink())

    def test_reader_rejects_negative_int32_fields(self):
        archive = pak.PakFile()
        archive.add("a.txt", b"hello")
        sink = Sink()
        archive.write(sink)
        raw = bytearray(sink.header + b"hello")
        position = raw.index(b"a.txt") + 5 + 1  # past the name and kind byte
        struct.pack_into("<i", raw, position, -5)  # offset of a 32-bit value past 2 GiB
        with self.assertRaisesRegex(pak.PakError, "negative"):
            pak.PakFile.from_bytes(bytes(raw))

    def test_data_size_header_field_is_the_real_total_for_normal_paks(self):
        archive = pak.PakFile()
        archive.add("a", b"12345")
        archive.add("b", b"678")
        sink = Sink()
        archive.write(sink)
        header_size, data_size = struct.unpack_from("<ii", sink.header, 4)
        self.assertEqual((header_size, data_size), (len(sink.header), 8))

    def test_checksums_are_streamed_and_match_whole_buffer_adler(self):
        import zlib
        with TemporaryDirectory() as directory:
            source = Path(directory) / "blob"
            blob = os.urandom(pak.CHUNK_SIZE * 2 + 123)
            source.write_bytes(blob)
            archive = pak.PakFile()
            archive.add_file("blob.bin", source)
            archive.write(Path(directory) / "out.pak")
            with pak.PakFile.open(Path(directory) / "out.pak") as loaded:
                self.assertEqual(loaded.read("blob.bin"), blob)
                self.assertEqual(loaded.entry("blob.bin").checksum, zlib.adler32(blob))
                self.assertEqual(loaded.verify(), [])

    def test_a_file_that_changes_while_packing_is_an_error_and_leaves_no_output(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "f"
            source.write_bytes(b"1234")
            archive = pak.PakFile()
            archive.add_file("f", source)
            source.write_bytes(b"123456789")
            with self.assertRaises(pak.PakError):
                archive.write(Path(directory) / "out.pak")
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), ["f"])


class SparseTests(unittest.TestCase):
    def test_wide_pack_of_2_5_gb_streams_in_constant_memory(self):
        with TemporaryDirectory() as directory:
            first, second = Path(directory) / "a.bin", Path(directory) / "b.bin"
            sparse_file(first, BIG)
            sparse_file(second, BIG)
            archive = pak.PakFile.from_dir(directory)
            archive.add("tail.txt", b"the end")
            with self.assertRaisesRegex(pak.PakError, r"wide=True"):
                archive.write(Sink())
            sink = Sink()
            tracemalloc.start()
            try:
                archive.write(sink, wide=True)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            self.assertLess(peak, 16 << 20, f"peak {peak} bytes")
            self.assertEqual(sink.total, len(sink.header) + 2 * BIG + 7)
            self.assertTrue(sink.tail.endswith(b"the end"))
            entries = parse_entries(sink.header)
            self.assertEqual([(kind & 2, offset, size) for kind, offset, size in entries],
                             [(0, 0, BIG), (0, BIG, BIG), (2, 2 * BIG, 7)])

    def test_reading_and_merging_paks_past_2_gib(self):
        with TemporaryDirectory() as directory:
            one, two = Path(directory) / "one.pak", Path(directory) / "two.pak"
            sparse_pak(one, {"x.bin": (BIG, b"x-tail"), "y.bin": (BIG, b"y-tail"), "z.txt": (4, b"zzzz")})
            sparse_pak(two, {"w.bin": (BIG, b"w-tail")})
            with pak.PakFile.open(one) as first, pak.PakFile.open(two) as second:
                self.assertEqual(first.read("z.txt"), b"zzzz")  # starts at 2.5e9 > 2^31 via a 64-bit offset
                self.assertEqual(bytes(first.view("y.bin")[-6:]), b"y-tail")
                self.assertEqual(len(first.view("y.bin")), BIG)
                merged = pak.PakFile()
                merged.merge(first)
                merged.merge(second)
                with self.assertRaisesRegex(pak.PakError, r"wide=True"):
                    merged.write(Sink())
                sink = Sink()
                tracemalloc.start()
                try:
                    merged.write(sink, wide=True)
                    peak = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
                self.assertLess(peak, 16 << 20, f"peak {peak} bytes")
                self.assertEqual(sink.total, len(sink.header) + 3 * BIG + 4)
                self.assertEqual([size for _, _, size in parse_entries(sink.header)], [BIG, BIG, 4, BIG])
                self.assertEqual([kind & 2 for kind, _, _ in parse_entries(sink.header)], [0, 0, 2, 2])


if __name__ == "__main__":
    unittest.main()
