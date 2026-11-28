"""Generic library contracts: storage, scheduler, and the pure-Python Heaps
pak / CastleDB models (loaded by file path - `heaps/__init__` needs the
native `hlmod` module, these two files deliberately do not)."""

import importlib.util
import io
import json
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mods"))

from modcore import scheduler, storage
from modcore.scheduler import Scheduler


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pak = _load("heaps_pak", "mods/heaps/pak.py")
cdb = _load("heaps_cdb", "mods/heaps/cdb.py")


class StorageTests(unittest.TestCase):
    def test_store_round_trips_and_detects_nested_mutation(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "s.json"
            store = storage.Store(path, autosave=False)
            store["levels"] = [1, 2]
            self.assertTrue(store.save())
            self.assertFalse(store.save())
            store["levels"].append(3)  # no setter involved
            self.assertTrue(store.save())
            self.assertEqual(storage.Store(path, autosave=False)["levels"], [1, 2, 3])

    def test_autosave_store_registers_for_shutdown_flush(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "s.json"
            store = storage.Store(path)  # a Mapping is unhashable; registration must not need hashing
            store["a"] = 1
            storage._flush_all()
            self.assertEqual(json.loads(path.read_text()), {"a": 1})
            store.close()

    def test_corrupt_file_is_quarantined_not_overwritten(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "s.json"
            path.write_text("{not json", encoding="utf-8")
            store = storage.Store(path, autosave=False)
            self.assertEqual(dict(store), {})
            self.assertEqual((Path(directory) / "s.json.corrupt").read_text(), "{not json")

    def test_data_dir_rejects_path_escapes(self):
        for bad in ("../x", "a/b", "", ".."):
            with self.assertRaises(ValueError):
                storage.data_dir(bad, create=False)
        with self.assertRaises(RuntimeError):
            storage.data_dir()


class SchedulerPauseTests(unittest.TestCase):
    def test_pause_stops_seconds_clock_only(self):
        s = Scheduler()
        paused = [True]
        s.pause_when(lambda: paused[0])
        seen = []
        s.after(1.0, lambda: seen.append("timed"))
        s.after(2, lambda: seen.append("frames"), frames=True)
        s.next_tick(lambda: seen.append("next"))
        for _ in range(3):
            s.tick(5.0)
        self.assertEqual(seen, ["next", "frames"])
        paused[0] = False
        s.tick(1.0)
        self.assertEqual(seen, ["next", "frames", "timed"])

    def test_pause_predicate_errors_count_as_unpaused_and_can_be_closed(self):
        s = Scheduler()
        s.pause_when(lambda: 1 / 0)
        seen = []
        s.after(1.0, lambda: seen.append(1))
        with self.assertLogs("modcore.scheduler", "ERROR"):
            s.tick(2.0)
        self.assertEqual(seen, [1])
        reg = s.pause_when(lambda: True)
        reg.close()
        self.assertEqual(len(s._pause_predicates), 1)  # only the failing one remains


class SchedulerTests(unittest.TestCase):
    def test_after_every_and_frames(self):
        clock = Scheduler()
        seen = []
        clock.after(1.0, lambda: seen.append("after"))
        clock.every(0.5, lambda: seen.append("every"))
        clock.after(2, lambda: seen.append("frames"), frames=True)
        clock.tick(0.4)
        self.assertEqual(seen, [])
        clock.tick(0.4)  # t=0.8
        self.assertCountEqual(seen, ["every", "frames"])
        clock.tick(0.4)  # t=1.2, frame 3
        self.assertCountEqual(seen, ["every", "frames", "after"])

    def test_slow_tick_does_not_burst(self):
        clock = Scheduler()
        seen = []
        clock.every(0.1, lambda: seen.append(1))
        clock.tick(5.0)
        self.assertEqual(len(seen), 1)

    def test_cancel_and_zero_delay_inside_callback(self):
        clock = Scheduler()
        seen = []
        handle = clock.after(1, lambda: seen.append("never"))
        handle.close()

        def reschedule():
            seen.append("outer")
            clock.after(0, lambda: seen.append("inner"))

        clock.after(0, reschedule)
        clock.tick(0.0)
        self.assertEqual(seen, ["outer"])  # inner waits for the next tick
        clock.tick(0.0)
        self.assertEqual(seen, ["outer", "inner"])

    def test_until_and_timeout_and_failure_isolation(self):
        clock = Scheduler()
        state = {"ready": False}
        seen = []
        clock.until(lambda: state["ready"], lambda: seen.append("go"))
        clock.until(lambda: False, lambda: seen.append("never"), timeout=1.0)
        clock.after(0, lambda: 1 / 0)
        clock.after(0, lambda: seen.append("survived"))
        with self.assertLogs("modcore.scheduler", level="ERROR"):
            clock.tick(0.5)
        self.assertEqual(seen, ["survived"])
        state["ready"] = True
        clock.tick(1.0)
        clock.tick(1.0)
        self.assertEqual(seen, ["survived", "go"])
        self.assertEqual(len(clock), 0)

    def test_module_functions_share_one_scheduler(self):
        seen = []
        handle = scheduler.after(0, lambda: seen.append(1), frames=True)
        scheduler.tick(0.0)
        self.assertEqual(seen, [1])
        self.assertTrue(handle.closed)


class PakTests(unittest.TestCase):
    def test_round_trip_with_stamp_directories_and_checksums(self):
        archive = pak.PakFile()
        archive.stamp = bytes(range(64))
        archive.add("a/b/c.txt", b"hello")
        archive.add("root.bin", b"\x00\x01")
        archive.add("é.txt", b"unicode")
        out = io.BytesIO()
        archive.write(out)
        loaded = pak.PakFile.from_bytes(out.getvalue())
        self.assertEqual(sorted(loaded.paths()), ["a/b/c.txt", "root.bin", "é.txt"])
        self.assertEqual(loaded.read("a/b/c.txt"), b"hello")
        self.assertEqual(loaded.stamp, bytes(range(64)))
        self.assertEqual(loaded.verify(), [])
        self.assertEqual(list(loaded.paths("a/*")), ["a/b/c.txt"])

    def test_corruption_and_bad_input_are_reported(self):
        archive = pak.PakFile()
        archive.add("x.txt", b"data")
        out = io.BytesIO()
        archive.write(out)
        raw = bytearray(out.getvalue())
        raw[-1] ^= 0xFF
        self.assertEqual(pak.PakFile.from_bytes(bytes(raw)).verify(), ["x.txt"])
        with self.assertRaises(pak.PakError):
            pak.PakFile.from_bytes(b"NOPE" + b"\0" * 32)
        # A size that points past the end of the archive must not be trusted.
        header_end = struct.unpack_from("<i", out.getvalue(), 4)[0]
        truncated = out.getvalue()[:header_end]
        with self.assertRaises(pak.PakError):
            pak.PakFile.from_bytes(truncated)
        with self.assertRaises(pak.PakError):
            archive.add("../escape.txt", b"")

    def test_merge_overwrites_and_extracts(self):
        base, extra = pak.PakFile(), pak.PakFile()
        base.add("keep.txt", b"1")
        base.add("both.txt", b"old")
        extra.add("both.txt", b"new")
        base.merge(extra)
        self.assertEqual(base.read("both.txt"), b"new")
        with TemporaryDirectory() as directory:
            self.assertEqual(base.extract(directory), 2)
            self.assertEqual((Path(directory) / "both.txt").read_bytes(), b"new")


def _sheet():
    return {
        "name": "item",
        "columns": [{"name": "id", "typeStr": "0"}, {"name": "name", "typeStr": "1"}],
        "lines": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}, {"id": "c", "name": "C"}],
        "separators": [0, 2],
        "props": {"separatorTitles": ["First", "Second"]},
    }


class CastleDBTests(unittest.TestCase):
    def make(self):
        return cdb.CastleDB({"sheets": [_sheet()]})

    def test_separators_follow_inserts_and_removals(self):
        db = self.make()
        sheet = db["item"]
        sheet.add({"id": "g", "name": "G"}, group="First")
        self.assertEqual(sheet.ids(), ["a", "b", "g", "c"])
        self.assertEqual(sheet.data["separators"], [0, 3])
        sheet.add({"id": "z", "name": "Z"})
        self.assertEqual(sheet.ids()[-1], "z")
        sheet.remove("a")
        self.assertEqual(sheet.data["separators"], [0, 2])
        with self.assertRaises(cdb.CdbError):
            sheet.add({"id": "b", "name": "dup"})
        sheet.add({"id": "b", "name": "replaced"}, replace=True)
        self.assertEqual(sheet["b"]["name"], "replaced")

    def test_key_falls_back_for_reference_keyed_sheets(self):
        weapon = cdb.Sheet({"name": "weapon", "columns": [{"name": "item", "typeStr": "6:item"}],
                            "lines": [{"item": "Sword"}]})
        self.assertEqual(weapon.key, "item")
        self.assertIn("Sword", weapon)

    def test_diff_apply_round_trip(self):
        base = self.make()
        modified = cdb.CastleDB(json.loads(base.dumps()))
        modified["item"].modify("a", name="A2")
        modified["item"].remove("b")
        modified["item"].add({"id": "d", "name": "D"})
        patch = base.diff(modified)
        self.assertEqual(patch, {"item": {"add": [{"id": "d", "name": "D"}],
                                          "modify": {"a": {"name": "A2"}}, "remove": ["b"]}})
        base.apply(patch)
        self.assertEqual(sorted(base["item"].ids()), ["a", "c", "d"])
        self.assertEqual(base["item"]["a"]["name"], "A2")

    def test_apply_names_what_is_wrong(self):
        db = self.make()
        with self.assertRaisesRegex(cdb.CdbError, "unknown sheet 'nope'"):
            db.apply({"nope": {}})
        with self.assertRaisesRegex(cdb.CdbError, "unknown line 'q'"):
            db.apply({"item": {"modify": {"q": {}}}})

    def test_apply_patches_rolls_back_failures_and_orders_by_priority(self):
        db_text = self.make().dumps().encode()

        def good(db):
            db["item"].modify("a", name="patched")

        def bad(db):
            db["item"].remove("c")
            raise RuntimeError("boom")

        cdb._patches["t.cdb"] = [(0, 1, bad, None), (0, 2, good, None)]
        try:
            with self.assertLogs("heaps.cdb", level="ERROR"):
                result = json.loads(cdb.apply_patches("t.cdb", db_text))
        finally:
            del cdb._patches["t.cdb"]
        lines = result["sheets"][0]["lines"]
        self.assertEqual([line["id"] for line in lines], ["a", "b", "c"])
        self.assertEqual(lines[0]["name"], "patched")
        self.assertEqual(cdb.apply_patches("untouched.cdb", b"raw"), b"raw")


class OverlayByteCacheTests(unittest.TestCase):
    """The bound on rewritten resources the heaps overlay keeps in memory."""

    def setUp(self):
        self.cache = _load("heaps_cache", "mods/heaps/_cache.py").ByteCache(10)

    def test_evicts_least_recently_used_to_stay_within_the_bound(self):
        self.cache.put("a", b"aaaa")
        self.cache.put("b", b"bbbb")
        self.cache.get("a")
        self.cache.put("c", b"cccc")
        self.assertIsNone(self.cache.get("b"))
        self.assertEqual((self.cache.get("a"), self.cache.get("c")), (b"aaaa", b"cccc"))
        self.assertEqual(self.cache.size, 8)

    def test_a_value_over_the_bound_is_never_stored(self):
        self.cache.put("small", b"12345")
        self.cache.put("huge", b"x" * 11)
        self.assertIsNone(self.cache.get("huge"))
        self.assertEqual(self.cache.get("small"), b"12345")

    def test_replacing_a_key_and_shrinking_the_limit_keep_the_total_exact(self):
        self.cache.put("a", b"aaaaaa")
        self.cache.put("a", b"aa")
        self.assertEqual(self.cache.size, 2)
        self.cache.put("b", b"bbbbbb")
        self.cache.set_limit(5)
        self.assertEqual((self.cache.get("a"), self.cache.get("b"), self.cache.size), (None, None, 0))


if __name__ == "__main__":
    unittest.main()
