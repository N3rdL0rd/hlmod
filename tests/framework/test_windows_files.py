"""File-replacement behaviour that differs on Windows, simulated on every platform.

On Windows `os.replace` raises PermissionError when the destination is open
(briefly, for a scanner) or memory-mapped (a pak this process still maps)."""

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mods"))

from modcore import _fsutil, storage  # noqa: E402
from modcore._patches import cache  # noqa: E402


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pak = _load("heaps_pak_windows", "mods/heaps/pak.py")


def flaky_replace(failures: int):
    real = os.replace
    state = {"left": failures, "calls": 0}

    def replace(source, destination):
        state["calls"] += 1
        if state["left"] > 0:
            state["left"] -= 1
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        real(source, destination)
    return replace, state


class ReplaceFileTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(_fsutil, "_DELAY", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_retries_a_transient_sharing_violation_on_windows(self):
        with TemporaryDirectory() as directory, mock.patch.object(_fsutil, "_WINDOWS", True):
            source, destination = Path(directory, "a.tmp"), Path(directory, "a")
            source.write_text("new")
            destination.write_text("old")
            replace, state = flaky_replace(3)
            with mock.patch.object(os, "replace", replace):
                _fsutil.replace_file(source, destination)
            self.assertEqual((destination.read_text(), state["calls"]), ("new", 4))

    def test_gives_up_when_the_destination_stays_locked(self):
        with TemporaryDirectory() as directory, mock.patch.object(_fsutil, "_WINDOWS", True):
            source, destination = Path(directory, "a.tmp"), Path(directory, "a")
            source.write_text("new")
            replace, state = flaky_replace(10 ** 6)
            with mock.patch.object(os, "replace", replace), self.assertRaises(PermissionError):
                _fsutil.replace_file(source, destination)
            self.assertEqual(state["calls"], _fsutil._ATTEMPTS)

    def test_posix_does_not_retry(self):
        with TemporaryDirectory() as directory, mock.patch.object(_fsutil, "_WINDOWS", False):
            replace, state = flaky_replace(1)
            with mock.patch.object(os, "replace", replace), self.assertRaises(PermissionError):
                _fsutil.replace_file(Path(directory, "a.tmp"), Path(directory, "a"))
            self.assertEqual(state["calls"], 1)

    def test_store_and_patch_cache_survive_a_transient_lock(self):
        with TemporaryDirectory() as directory, mock.patch.object(_fsutil, "_WINDOWS", True):
            store = storage.Store(Path(directory, "s.json"), autosave=False)
            store["x"] = 1
            replace, _ = flaky_replace(2)
            with mock.patch.object(os, "replace", replace):
                self.assertTrue(store.save())
                cache.write_bytes(Path(directory, "bytecode", "k.dat"), b"data")
            self.assertEqual(storage.Store(Path(directory, "s.json"), autosave=False)["x"], 1)
            self.assertEqual(Path(directory, "bytecode", "k.dat").read_bytes(), b"data")


class PakWriteTests(unittest.TestCase):
    def make(self, path: Path) -> None:
        archive = pak.PakFile()
        archive.add("dir/a.txt", b"alpha")
        archive.write(path)

    def test_writing_over_the_mapped_source_detaches_first(self):
        with TemporaryDirectory() as directory:
            path = Path(directory, "res.pak")
            self.make(path)
            with pak.PakFile.open(path) as archive:
                archive.add("b.txt", b"beta")
                archive.write(path)  # Windows could not replace a still-mapped file
                self.assertEqual(bytes(archive.read("dir/a.txt")), b"alpha")  # tree stays usable
            with pak.PakFile.open(path) as reloaded:
                self.assertEqual(sorted(reloaded.paths()), ["b.txt", "dir/a.txt"])

    def test_locked_destination_is_a_clear_error_and_leaves_no_temp_file(self):
        with TemporaryDirectory() as directory:
            path = Path(directory, "res.pak")
            self.make(path)
            archive = pak.PakFile.from_bytes(path.read_bytes())

            def locked(source, destination):
                raise PermissionError(5, "Access is denied")
            with mock.patch.object(os, "replace", locked), self.assertRaises(pak.PakError) as caught:
                archive.write(path)
            self.assertIn("memory-mapped", str(caught.exception))
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), ["res.pak"])


if __name__ == "__main__":
    unittest.main()
