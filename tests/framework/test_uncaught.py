"""modcore._uncaught: resolving the on_uncaught_error policy. Pure Python."""

import sys
import os
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mods"))

from modcore import _uncaught  # noqa: E402


class ResolveTests(unittest.TestCase):
    def resolve(self, environ=None, table=None, profile=None):
        return _uncaught.resolve(environ or {}, table or {}, "/cwd", profile)

    def test_defaults(self):
        self.assertEqual(self.resolve(), ("propagate", 10.0, "/cwd", [], "default"))

    def test_toml_values(self):
        mode, watchdog, directory, problems, source = self.resolve(
            table={"on_uncaught_error": "Exit", "uncaught_watchdog": 3, "crash_dir": "/var/crash"})
        self.assertEqual((mode, watchdog, directory, problems, source),
                         ("exit", 3.0, os.path.abspath("/var/crash"), [], "[hlmod] uncaught_watchdog"))

    def test_environment_beats_toml(self):
        mode, watchdog, _, _, source = self.resolve({"HLMOD_ON_UNCAUGHT": "continue", "HLMOD_UNCAUGHT_WATCHDOG": "0"},
                                                    {"on_uncaught_error": "exit", "uncaught_watchdog": 5})
        self.assertEqual((mode, watchdog, source), ("continue", 0.0, "$HLMOD_UNCAUGHT_WATCHDOG"))

    def test_bad_environment_falls_back_to_toml_then_default(self):
        mode, watchdog, _, problems, _ = self.resolve({"HLMOD_ON_UNCAUGHT": "explode", "HLMOD_UNCAUGHT_WATCHDOG": "-1"},
                                                      {"on_uncaught_error": "exit"})
        self.assertEqual((mode, watchdog), ("exit", 10.0))
        self.assertEqual(len(problems), 2)
        self.assertIn("HLMOD_ON_UNCAUGHT", problems[0])

    def test_bad_toml_types_are_reported_not_fatal(self):
        mode, watchdog, _, problems, _ = self.resolve(table={"on_uncaught_error": 3, "uncaught_watchdog": True})
        self.assertEqual((mode, watchdog), ("propagate", 10.0))
        self.assertEqual(len(problems), 2)


class ProfileDefaultTests(unittest.TestCase):
    PROFILE = {"name": "Dead Cells", "uncaught_watchdog": 60.0}

    def resolve(self, environ=None, table=None, profile=PROFILE):
        return _uncaught.resolve(environ or {}, table or {}, "/cwd", profile)

    def test_profile_replaces_the_global_default(self):
        _, watchdog, _, problems, source = self.resolve()
        self.assertEqual((watchdog, problems, source), (60.0, [], "profile Dead Cells"))

    def test_profile_without_a_watchdog_keeps_the_global_default(self):
        _, watchdog, _, _, source = self.resolve(profile={"name": "Other", "uncaught_watchdog": None})
        self.assertEqual((watchdog, source), (10.0, "default"))

    def test_toml_and_environment_override_the_profile(self):
        _, watchdog, _, _, source = self.resolve(table={"uncaught_watchdog": 5})
        self.assertEqual((watchdog, source), (5.0, "[hlmod] uncaught_watchdog"))
        _, watchdog, _, _, source = self.resolve({"HLMOD_UNCAUGHT_WATCHDOG": "0"}, {"uncaught_watchdog": 5})
        self.assertEqual((watchdog, source), (0.0, "$HLMOD_UNCAUGHT_WATCHDOG"))

    def test_a_bad_override_falls_back_to_the_profile(self):
        _, watchdog, _, problems, source = self.resolve({"HLMOD_UNCAUGHT_WATCHDOG": "soon"})
        self.assertEqual((watchdog, source), (60.0, "profile Dead Cells"))
        self.assertEqual(len(problems), 1)

    def test_mod_list_description(self):
        mods = [SimpleNamespace(id="a", module_name="a_mod", state="loaded")]
        self.assertEqual(_uncaught.describe_mods(mods), "  a (module a_mod, loaded)\n")
        self.assertEqual(_uncaught.describe_mods([]), "  (none)\n")


if __name__ == "__main__":
    unittest.main()
