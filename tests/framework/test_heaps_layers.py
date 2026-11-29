"""`heaps.layers.LayeredFS`: precedence, ties, collision warnings, listing merge,
unmount, transforms and the large-entry policy, over synthetic paks written
with `PakFile` (no game)."""

import importlib.util
import logging
import sys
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


layers = _load("heaps_layers_test", "mods/heaps/layers.py")
pak = layers._pak


class Owner:
    def __init__(self, id):
        self.id = id


def make_pak(directory: Path, name: str, files: dict[str, bytes]) -> Path:
    archive = pak.PakFile()
    for path, data in files.items():
        archive.add(path, data)
    target = directory / name
    archive.write(target)
    return target


class LayerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.dir = Path(self.temporary.name)
        self.fs = layers.LayeredFS({"a.txt": b"game a", "d/g.txt": b"game g", "d/shared.txt": b"game shared"})
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.fs.close)
        self.warnings()  # keep expected warnings off stderr

    def warnings(self):
        class Capture(logging.Handler):
            records: list[str] = []

            def emit(self, record):
                self.records.append(record.getMessage())

        handler = Capture(level=logging.WARNING)
        handler.records = []
        logger = logging.getLogger("heaps")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        return handler.records

    def loose(self, name: str, files: dict[str, bytes]) -> Path:
        root = self.dir / name
        for path, data in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(data)
        return root

    def test_game_is_the_base_and_layers_beat_it(self):
        self.fs.mount_pak(make_pak(self.dir, "m.pak", {"a.txt": b"pak a", "n.txt": b"new"}), name="m")
        self.assertEqual(self.fs.read("a.txt"), b"pak a")
        self.assertEqual(self.fs.source_of("a.txt"), "m")
        self.assertEqual(self.fs.read("d/g.txt"), b"game g")
        self.assertEqual(self.fs.source_of("d/g.txt"), "game")
        self.assertEqual(self.fs.source_of("n.txt"), "m")
        self.assertIsNone(self.fs.source_of("none.txt"))
        self.assertTrue(self.fs.exists("n.txt") and not self.fs.exists("none.txt"))

    def test_priority_then_first_registered_wins(self):
        low = make_pak(self.dir, "low.pak", {"x.txt": b"low"})
        high = make_pak(self.dir, "high.pak", {"x.txt": b"high"})
        tie = make_pak(self.dir, "tie.pak", {"x.txt": b"tie"})
        self.fs.mount_pak(low, name="low", priority=-5)
        self.fs.mount_pak(tie, name="first")
        self.fs.mount_pak(make_pak(self.dir, "tie2.pak", {"x.txt": b"second"}), name="second")
        self.assertEqual(self.fs.source_of("x.txt"), "first")
        self.fs.mount_pak(high, name="high", priority=10)
        self.assertEqual(self.fs.read("x.txt"), b"high")
        self.assertEqual([info.name for info in self.fs.layers()], ["high", "first", "second", "low"])

    def test_loose_directories_order_with_paks_and_replace_wins_over_all(self):
        directory = self.loose("loose", {"x.txt": b"loose", "y.txt": b"loose y"})
        replacement = self.dir / "r.bin"
        replacement.write_bytes(b"replaced")
        self.fs.mount_pak(make_pak(self.dir, "p.pak", {"x.txt": b"pak"}), name="p", priority=5)
        self.fs.mount_dir(directory, name="loose")
        self.assertEqual(self.fs.read("x.txt"), b"pak")  # priority 5 beats the directory's default 0
        self.assertEqual(self.fs.read("y.txt"), b"loose y")
        self.fs.mount_dir(self.loose("loose2", {"x.txt": b"hi"}), name="loose2", priority=9)
        self.assertEqual(self.fs.read("x.txt"), b"hi")
        self.fs.replace("x.txt", replacement)
        self.assertEqual(self.fs.read("x.txt"), b"replaced")
        self.assertEqual(self.fs.source_of("x.txt"), "replace")

    def test_collision_warns_once_naming_both_layers(self):
        records = self.warnings()
        self.fs.mount_pak(make_pak(self.dir, "a.pak", {"x.txt": b"one", "ok.txt": b"u"}), name="alpha",
                          owner=Owner("modA"))
        self.fs.mount_pak(make_pak(self.dir, "b.pak", {"x.txt": b"two", "ok.txt": b"u"}), name="beta",
                          owner=Owner("modB"))
        self.fs.read("x.txt")
        self.fs.read("x.txt")
        found = [text for text in records if "x.txt" in text]
        self.assertEqual(len(found), 1, records)
        for needle in ("alpha", "beta", "modA", "modB"):
            self.assertIn(needle, found[0])

    def test_identical_content_is_silent(self):
        records = self.warnings()
        self.fs.mount_pak(make_pak(self.dir, "a.pak", {"same.txt": b"payload"}), name="alpha")
        self.fs.mount_pak(make_pak(self.dir, "b.pak", {"same.txt": b"payload"}), name="beta")
        self.fs.mount_dir(self.loose("l", {"same.txt": b"payload", "diff.txt": b"1"}), name="loose")
        self.fs.read("same.txt")
        self.assertEqual([text for text in records if "same.txt" in text], [])

    def test_loose_vs_pak_collision_is_found_lazily(self):
        records = self.warnings()
        self.fs.mount_dir(self.loose("l", {"diff.txt": b"loose version"}), name="loose")
        self.fs.mount_pak(make_pak(self.dir, "b.pak", {"diff.txt": b"pak version"}), name="p", priority=-1)
        self.assertEqual(len([t for t in records if "diff.txt" in t]), 1)  # mount-time scan found it

    def test_data_cdb_in_a_pak_warns(self):
        records = self.warnings()
        self.fs.mount_pak(make_pak(self.dir, "d.pak", {"data.cdb": b"{}"}), name="d")
        self.assertTrue(any("data.cdb" in text and "heaps.cdb" in text for text in records), records)

    def test_listing_merges_layers_and_base(self):
        self.fs.mount_pak(make_pak(self.dir, "a.pak", {"d/p.txt": b"1", "d/shared.txt": b"2", "only/o.txt": b"3"}),
                          name="a")
        self.fs.mount_dir(self.loose("l", {"d/l.txt": b"4", "d/sub/deep.txt": b"5"}), name="l")
        self.assertEqual(self.fs.list("d"), ["d/g.txt", "d/l.txt", "d/p.txt", "d/shared.txt", "d/sub"])
        self.assertEqual(self.fs.list(""), ["a.txt", "d", "only"])
        self.assertEqual(self.fs.list("only"), ["only/o.txt"])
        self.assertTrue(self.fs.is_dir("d/sub") and not self.fs.is_dir("a.txt"))
        self.assertEqual(self.fs.paths("d/*.txt"), ["d/g.txt", "d/l.txt", "d/p.txt", "d/shared.txt", "d/sub/deep.txt"])
        self.assertEqual(self.fs.paths("d/?.txt"), ["d/g.txt", "d/l.txt", "d/p.txt"])
        self.assertEqual(self.fs.paths()[0], "a.txt")
        with self.assertRaises(NotADirectoryError):
            self.fs.list("a.txt")
        with self.assertRaises(FileNotFoundError):
            self.fs.list("nope")

    def test_unmount_restores_lower_layers_and_closes_the_archive(self):
        path = make_pak(self.dir, "m.pak", {"a.txt": b"pak a", "n.txt": b"new"})
        layer = self.fs.mount_pak(path, name="m")
        archive = layer.archive
        source = self.fs.entry("a.txt")
        self.assertEqual(self.fs.read("a.txt"), b"pak a")
        self.fs.unmount(layer)
        self.fs.unmount(layer)  # idempotent
        self.assertEqual(self.fs.read("a.txt"), b"game a")
        self.assertFalse(self.fs.exists("n.txt"))
        self.assertIsNone(archive._map)
        with self.assertRaises(layers.LayerClosedError):
            source.view()
        # remounting after a hot reload serves again (and can rewrite the file first)
        make_pak(self.dir, "m.pak", {"a.txt": b"pak a v2"})
        self.fs.mount_pak(path, name="m")
        self.assertEqual(self.fs.read("a.txt"), b"pak a v2")

    def test_bad_paks_raise_at_mount(self):
        with self.assertRaisesRegex(FileNotFoundError, "missing.pak"):
            self.fs.mount_pak(self.dir / "missing.pak")
        (self.dir / "junk.pak").write_bytes(b"not a pak at all, definitely not")
        with self.assertRaises(pak.PakError):
            self.fs.mount_pak(self.dir / "junk.pak")
        (self.dir / "empty.pak").write_bytes(b"")
        with self.assertRaises(pak.PakError):
            self.fs.mount_pak(self.dir / "empty.pak")
        self.assertEqual(self.fs.layers(), [])

    def test_transforms_apply_to_every_source_and_chain_by_priority(self):
        self.fs.mount_pak(make_pak(self.dir, "m.pak", {"t.txt": b"pak"}), name="m")
        self.fs.add_transform("*.txt", lambda path, data: data + b"+1")
        self.fs.add_transform("t.txt", lambda path, data: data.upper(), priority=5)
        self.assertEqual(self.fs.read("t.txt"), b"PAK+1")
        self.assertEqual(self.fs.read("t.txt", transform=False), b"pak")
        self.assertEqual(self.fs.read("a.txt"), b"game a+1")  # base content too
        remove = self.fs.add_transform("t.txt", lambda path, data: data + b"!")
        self.assertEqual(self.fs.read("t.txt"), b"PAK+1!")
        remove()
        self.assertEqual(self.fs.read("t.txt"), b"PAK+1")

    def test_transform_results_are_cached_per_layer_version(self):
        calls = []
        self.fs.add_transform("t.txt", lambda path, data: calls.append(1) or data + b"x")
        layer = self.fs.mount_pak(make_pak(self.dir, "m.pak", {"t.txt": b"v1"}), name="m")
        source = self.fs.entry("t.txt")
        for _ in range(3):
            self.assertEqual(self.fs.produce(source), b"v1x")
        self.assertEqual(len(calls), 1)
        self.fs.unmount(layer)
        self.fs.mount_pak(make_pak(self.dir, "m2.pak", {"t.txt": b"v2"}), name="m2")
        self.assertEqual(self.fs.read("t.txt"), b"v2x")

    def test_untransformed_pak_entries_are_zero_copy_and_uncached(self):
        self.fs.mount_pak(make_pak(self.dir, "m.pak", {"big.bin": b"z" * 1000}), name="m")
        source = self.fs.entry("big.bin")
        self.assertIs(self.fs.produce(source), layers.VIEW)
        self.assertIsInstance(source.view(), memoryview)
        self.assertEqual(len(self.fs.cache), 0)
        self.assertEqual(source.read_range(10, 3), b"zzz")

    def test_large_entry_policy(self):
        records = self.warnings()
        self.fs.configure(max_transform_size=100, cache_size=200)
        self.fs.mount_pak(make_pak(self.dir, "m.pak", {"big.txt": b"B" * 300, "small.txt": b"s"}), name="m")
        self.fs.mount_dir(self.loose("l", {"loosebig.txt": b"L" * 400}), name="l")
        self.fs.add_transform("*", lambda path, data: data + b"X")
        self.assertEqual(self.fs.read("big.txt"), b"B" * 300)  # over the limit: left alone, warned once
        self.assertEqual(self.fs.read("big.txt"), b"B" * 300)
        self.assertEqual(self.fs.read("small.txt"), b"sX")
        self.assertEqual(self.fs.read("loosebig.txt"), b"L" * 400)
        skipped = [text for text in records if "Not applying resource transform" in text]
        self.assertEqual(len(skipped), 2, skipped)
        # a loose file over the cache bound (no transform) is read from disk in ranges
        plain = layers.LayeredFS()
        plain.configure(max_transform_size=100, cache_size=200)
        plain.mount_dir(self.dir / "l", name="l")
        source = plain.entry("loosebig.txt")
        self.assertIs(plain.produce(source), layers.DISK)
        self.assertEqual(source.read_range(398, 10), b"LL")

    def test_per_transform_max_size_and_skip_warning(self):
        records = self.warnings()
        self.fs.configure(max_transform_size=100, cache_size=100)
        self.fs.mount_pak(make_pak(self.dir, "m.pak", {"big.bin": b"B" * 300, "small.bin": b"s"}), name="m")
        owner = Owner("modX")
        self.fs.add_transform("*.bin", lambda path, data: data + b"1", owner=owner)
        self.fs.add_transform("big.bin", lambda path, data: data + b"2", owner=owner, max_size=400)
        # the default-limit transform is skipped, the explicit one applies
        self.assertEqual(self.fs.read("big.bin"), b"B" * 300 + b"2")
        self.assertEqual(self.fs.read("big.bin"), b"B" * 300 + b"2")
        self.assertEqual(self.fs.read("small.bin"), b"s1")
        skipped = [text for text in records if "Not applying resource transform" in text]
        self.assertEqual(len(skipped), 1, skipped)  # once per path and transform, not per read
        for part in ("modX", "big.bin", "300 bytes", "max_transform_size=100", "'*.bin'"):
            self.assertIn(part, skipped[0])
        # an explicit max_size raises the cache floor: the big result is cached, not recomputed
        calls = []
        self.fs.add_transform("big.bin", lambda path, data: calls.append(1) or data, max_size=400)
        for _ in range(3):
            self.fs.produce(self.fs.entry("big.bin"))
        self.assertEqual(len(calls), 1)
        # a transform over its own limit names that setting
        records.clear()
        self.fs.add_transform("small.bin", lambda path, data: data, max_size=0, owner=owner)
        self.assertEqual(self.fs.read("small.bin"), b"s1")
        self.assertTrue(any("max_size=0" in text and "small.bin" in text for text in records), records)

    def test_chain_checks_the_limit_against_the_current_size(self):
        self.fs.configure(max_transform_size=10)
        self.fs.add_transform("a.txt", lambda path, data: data * 5, max_size=10)   # 6 -> 30 bytes
        self.fs.add_transform("a.txt", lambda path, data: data + b"!")             # now over 10: skipped
        self.fs.mount_pak(make_pak(self.dir, "m.pak", {"a.txt": b"abcdef"}), name="m")
        self.assertEqual(self.fs.read("a.txt"), b"abcdef" * 5)

    def test_view_transforms_get_a_readonly_memoryview(self):
        seen = []

        def peek(path, data):
            seen.append(type(data))
            self.assertTrue(data.readonly)
            return bytes(data[:3]) + b"|"

        self.fs.mount_pak(make_pak(self.dir, "m.pak", {"p.bin": b"abcdef"}), name="m")
        self.fs.add_transform("p.bin", peek, view=True)
        self.fs.add_transform("p.bin", lambda path, data: seen.append(type(data)) or data + b"?")
        self.assertEqual(self.fs.read("p.bin"), b"abc|?")
        self.assertEqual(seen, [memoryview, bytes])
        # a view transform may return its own view; the result is still plain bytes
        self.fs.add_transform("p.bin", lambda path, data: data, view=True, priority=9)
        self.assertEqual(self.fs.read("p.bin"), b"abc|?")
        self.assertIs(type(self.fs.read("p.bin")), bytes)

    def test_replacements_appear_in_listings(self):
        source = self.dir / "r.txt"
        source.write_bytes(b"replacement")
        remove_new = self.fs.replace("d/new.txt", source)
        remove_existing = self.fs.replace("a.txt", source)
        remove_nested = self.fs.replace("fresh/sub/n.txt", source)
        self.assertEqual(self.fs.list("d"), ["d/g.txt", "d/new.txt", "d/shared.txt"])
        self.assertEqual(self.fs.list(), ["a.txt", "d", "fresh"])  # a.txt once
        self.assertEqual(self.fs.list("fresh"), ["fresh/sub"])
        self.assertEqual(self.fs.list("fresh/sub"), ["fresh/sub/n.txt"])
        self.assertTrue(self.fs.is_dir("fresh/sub") and self.fs.exists("d/new.txt"))
        self.assertEqual(self.fs.read("d/new.txt"), b"replacement")
        self.assertEqual(self.fs.read("a.txt"), b"replacement")
        self.assertEqual(self.fs.paths("d/*"), ["d/g.txt", "d/new.txt", "d/shared.txt"])
        # a replacement beats a layer file in the same directory without duplicating it
        self.fs.mount_pak(make_pak(self.dir, "m.pak", {"d/new.txt": b"pak"}), name="m")
        self.assertEqual(self.fs.list("d"), ["d/g.txt", "d/new.txt", "d/shared.txt"])
        self.assertEqual(self.fs.read("d/new.txt"), b"replacement")
        remove_new()
        self.assertEqual(self.fs.read("d/new.txt"), b"pak")
        remove_existing()
        remove_nested()
        self.assertEqual(self.fs.list(), ["a.txt", "d"])
        self.assertFalse(self.fs.exists("fresh"))
        self.assertFalse(self.fs.exists("fresh/sub/n.txt"))

    def test_pak_base_and_dict_base(self):
        base = pak.PakFile()
        base.add("res/x.txt", b"x")
        fs = layers.LayeredFS(base)
        self.assertEqual(fs.read("res/x.txt"), b"x")
        self.assertEqual(fs.list("res"), ["res/x.txt"])
        self.assertEqual(layers.LayeredFS().layers(), [])
        self.assertFalse(layers.LayeredFS().exists("anything"))

    def test_layer_info(self):
        self.fs.mount_pak(make_pak(self.dir, "a.pak", {"a": b"1", "b/c": b"2"}), owner=Owner("modA"), priority=3)
        info = self.fs.layers()[0]
        self.assertEqual((info.name, info.kind, info.priority, info.owner, info.entries),
                         ("modA:a.pak", "pak", 3, "modA", 2))
        self.assertEqual(info.path, self.dir / "a.pak")


if __name__ == "__main__":
    unittest.main()
