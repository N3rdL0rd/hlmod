"""The SDK ships a checked-in copy of hlmod-hl's embedded `mod_sorter.py` (the runtime has no
separate copy to find, and the wheel must build without the hlmod-hl submodule). It must not drift."""
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
VENDORED = HERE.parents[1] / "hlmod_sdk" / "_vendor" / "mod_sorter.py"
UPSTREAM = HERE.parents[2] / "hlmod-hl" / "python" / "mod_sorter.py"


class VendoredSorterTests(unittest.TestCase):
    def test_copy_is_identical_to_the_runtimes(self):
        if not UPSTREAM.is_file():
            self.skipTest("hlmod-hl submodule not checked out")
        self.assertEqual(
            VENDORED.read_bytes(), UPSTREAM.read_bytes(),
            "sdk/hlmod_sdk/_vendor/mod_sorter.py is stale: run `cp hlmod-hl/python/mod_sorter.py sdk/hlmod_sdk/_vendor/`")


if __name__ == "__main__":
    unittest.main()
