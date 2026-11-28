"""Optional-hook skip report: records, banner, REPL command, reload hygiene (fake native module)."""

from pathlib import Path
import sys
import tempfile
import textwrap
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mods"))

import modcore
from modcore import _hooks, _lifecycle, _repl

FUNCTIONS = {"game.Plain.run": 1, "game.Ref.run": 2}


def fake_native() -> types.ModuleType:
    native = types.ModuleType("hlmod")

    def findex_for_name(name):
        try:
            return FUNCTIONS[name]
        except KeyError:
            raise NameError(f"no function {name!r}") from None

    native.findex_for_name = findex_for_name
    native.function_type_index = lambda findex: findex
    # `game.Ref.run` takes a reference to a struct: the one pointee Python cannot represent.
    native.inspect_native = lambda index: (
        {"element_type": {"kind": "struct", "name": "S"}} if index == 102 else
        {"arguments": [{"kind": "ref", "name": "x", "type_index": 102}] if index == 2
         else [{"kind": "i32", "name": "x"}]})
    native.register_hook = lambda findex, dispatcher: None
    native.unregister_hook = lambda findex, dispatcher: None
    return native


class SkippedHookTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(sys.modules, {"hlmod": fake_native()})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        sys.path.insert(0, self.tmp.name)
        self.addCleanup(sys.path.remove, self.tmp.name)
        self.addCleanup(self._reset)
        self._reset()

    def _reset(self):
        for mod in tuple(_lifecycle._mods.values()):
            _lifecycle._unload(mod)
        _lifecycle._finished = False
        _hooks._skipped.clear()
        _hooks._chains.clear()

    def write_mod(self, name, source):
        (Path(self.tmp.name) / f"{name}.py").write_text(textwrap.dedent(source))

    def test_report_groups_by_mod_with_reasons_and_logs_once(self):
        self.write_mod("skip_a", """
            from modcore import hook
            @hook("game.Gone.run", optional=True)
            def a(ctx): ...
            @hook("game.Ref.run", optional=True)
            def b(ctx): ...
            @hook("game.Plain.run", optional=True)
            def ok(ctx): ...
        """)
        self.write_mod("skip_b", """
            from modcore import hook
            @hook("game.Missing.run", optional=True)
            def c(ctx): ...
        """)
        modcore.load_mod("skip_a", "skip_a")
        modcore.load_mod("skip_b", "skip_b")
        records = modcore.skipped_hooks()
        self.assertEqual(
            [(r.mod_id, r.target, r.reason, r.optional) for r in records],
            [("skip_a", "game.Gone.run", "function not found", True),
             ("skip_a", "game.Ref.run", "unhookable ref parameter", True),
             ("skip_b", "game.Missing.run", "function not found", True)])
        with self.assertLogs("modcore.hooks", "WARNING") as logs:
            modcore.finish_loading()
        banner = [m for m in logs.output if "optional hook(s) skipped" in m]
        self.assertEqual(len(banner), 1)
        text = banner[0]
        self.assertIn("3 optional hook(s)", text)
        self.assertLess(text.index("skip_a:"), text.index("game.Gone.run"))
        self.assertLess(text.index("game.Ref.run"), text.index("skip_b:"))
        self.assertLess(text.index("skip_b:"), text.index("game.Missing.run"))
        self.assertNotIn("game.Plain.run", text)
        self.assertIn("skip_a", _repl._list_skipped())
        self.assertIn("game.Missing.run", _repl._list_skipped())

    def test_nothing_logged_when_nothing_skipped(self):
        self.write_mod("clean", """
            from modcore import hook
            @hook("game.Plain.run", optional=True)
            def ok(ctx): ...
        """)
        modcore.load_mod("clean", "clean")
        with self.assertNoLogs("modcore.hooks", "WARNING"):
            modcore.finish_loading()
        self.assertEqual(modcore.skipped_hooks(), ())
        self.assertIn("no optional hooks skipped", _repl._list_skipped())

    def test_reload_and_unload_clear_stale_records(self):
        self.write_mod("flaky", """
            from modcore import hook
            @hook("game.Late.run", optional=True)
            def a(ctx): ...
        """)
        modcore.load_mod("flaky", "flaky")
        modcore.reload_mod("flaky")
        self.assertEqual(len(modcore.skipped_hooks()), 1)  # not duplicated
        FUNCTIONS["game.Late.run"] = 3
        self.addCleanup(FUNCTIONS.pop, "game.Late.run", None)
        modcore.reload_mod("flaky")
        self.assertEqual(modcore.skipped_hooks(), ())  # now registered: gone from report
        FUNCTIONS.pop("game.Late.run")
        modcore.reload_mod("flaky")
        self.assertEqual(len(modcore.skipped_hooks()), 1)
        modcore.unload_mod("flaky")
        self.assertEqual(modcore.skipped_hooks(), ())

    def test_non_optional_failures_still_raise_and_leave_no_record(self):
        with self.assertRaises(NameError):
            modcore.register_hook("game.Gone.run", lambda ctx: None)
        with self.assertRaises(modcore.UnhookableTarget):
            modcore.register_hook("game.Ref.run", lambda ctx: None)
        self.assertEqual(modcore.skipped_hooks(), ())

    def test_unowned_skip_is_recorded_as_unowned(self):
        modcore.register_hook("game.Gone.run", lambda ctx: None, optional=True)
        (record,) = modcore.skipped_hooks()
        self.assertIsNone(record.mod_id)
        self.assertIn("<unowned>", _hooks.format_skipped_report((record,)))


if __name__ == "__main__":
    unittest.main()
