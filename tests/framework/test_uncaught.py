"""modcore._uncaught: resolving the on_uncaught_error policy. Pure Python."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mods"))

from modcore import _uncaught  # noqa: E402


class ResolveTests(unittest.TestCase):
    def resolve(self, environ=None, table=None):
        return _uncaught.resolve(environ or {}, table or {}, "/cwd")

    def test_defaults(self):
        self.assertEqual(self.resolve(), ("propagate", 10.0, "/cwd", []))

    def test_toml_values(self):
        mode, watchdog, directory, problems = self.resolve(
            table={"on_uncaught_error": "Exit", "uncaught_watchdog": 3, "crash_dir": "/var/crash"})
        self.assertEqual((mode, watchdog, directory, problems), ("exit", 3.0, "/var/crash", []))

    def test_environment_beats_toml(self):
        mode, watchdog, _, _ = self.resolve({"HLMOD_ON_UNCAUGHT": "continue", "HLMOD_UNCAUGHT_WATCHDOG": "0"},
                                            {"on_uncaught_error": "exit", "uncaught_watchdog": 5})
        self.assertEqual((mode, watchdog), ("continue", 0.0))

    def test_bad_environment_falls_back_to_toml_then_default(self):
        mode, watchdog, _, problems = self.resolve({"HLMOD_ON_UNCAUGHT": "explode", "HLMOD_UNCAUGHT_WATCHDOG": "-1"},
                                                   {"on_uncaught_error": "exit"})
        self.assertEqual((mode, watchdog), ("exit", 10.0))
        self.assertEqual(len(problems), 2)
        self.assertIn("HLMOD_ON_UNCAUGHT", problems[0])

    def test_bad_toml_types_are_reported_not_fatal(self):
        mode, watchdog, _, problems = self.resolve(table={"on_uncaught_error": 3, "uncaught_watchdog": True})
        self.assertEqual((mode, watchdog), ("propagate", 10.0))
        self.assertEqual(len(problems), 2)

    def test_mod_list_description(self):
        mods = [SimpleNamespace(id="a", module_name="a_mod", state="loaded")]
        self.assertEqual(_uncaught.describe_mods(mods), "  a (module a_mod, loaded)\n")
        self.assertEqual(_uncaught.describe_mods([]), "  (none)\n")


if __name__ == "__main__":
    unittest.main()
