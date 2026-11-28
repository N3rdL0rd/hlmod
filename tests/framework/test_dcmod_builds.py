"""dcmod.builds: the table of accepted game builds. Pure Python (loaded by path)."""

import importlib.util
import logging
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mods"))

_spec = importlib.util.spec_from_file_location("dcmod_builds_test", ROOT / "mods/dcmod/builds.py")
builds = importlib.util.module_from_spec(_spec)
sys.modules["dcmod_builds_test"] = builds  # dataclasses resolve annotations through sys.modules
_spec.loader.exec_module(builds)

STEAM = "59350cad475a2375b9e39d7cd13fdb6e4ed9a027fd827ae5140f913c1c07ce7e"


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(lambda: (setattr(builds, "_sha", None), setattr(builds, "_warned", False)))

    def use(self, digest):
        builds._sha, builds._warned = digest, False

    def test_steam_build_is_known_and_fully_verified(self):
        self.use(STEAM)
        self.assertTrue(builds.is_known())
        self.assertEqual(builds.current().sha256, STEAM)
        self.assertEqual(builds.require("predictable_stamp").git, "50ed44f")
        self.assertIsNone(builds.warning_text())
        with self.assertNoLogs(builds._log, logging.WARNING):
            builds.check()

    def test_unknown_build_warns_once_and_requires_fail_clearly(self):
        self.use("ab" * 32)
        self.assertIsNone(builds.current())
        self.assertFalse(builds.is_known())
        with self.assertLogs(builds._log, logging.WARNING) as logs:
            builds.check()
            builds.check()
        self.assertEqual(len(logs.records), 1)
        message = logs.records[0].getMessage()
        self.assertIn("Dead Cells build abababababab is not in dcmod's table of verified builds", message)
        for feature in builds.FEATURES:
            self.assertIn(feature, message)
        with self.assertRaisesRegex(builds.BuildError, "weapon_table is not verified.*abababababab.*gen_weapon_classes"):
            builds.require("weapon_table")

    def test_listed_but_unverified_build(self):
        digest = "376564ab2173ddcbadf53d73baf2fc335793e4d14a637fc1829569c314f39667"
        self.use(digest)
        self.assertIsNotNone(builds.current())
        self.assertFalse(builds.is_known())
        self.assertIn("(unverified", builds.warning_text())
        with self.assertRaisesRegex(builds.BuildError, "predictable_stamp is not verified for game build unverified"):
            builds.require("predictable_stamp")

    def test_unknown_feature_name_is_a_programming_error(self):
        self.use(STEAM)
        with self.assertRaises(KeyError):
            builds.require("nope")

    def test_every_seed_hash_is_a_sha256_and_features_are_valid(self):
        for digest, build in builds.BUILDS.items():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertEqual(digest, build.sha256)
            self.assertLessEqual(build.verified, set(builds.FEATURES))


if __name__ == "__main__":
    unittest.main()
