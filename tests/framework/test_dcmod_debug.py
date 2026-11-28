"""dcmod.debug: the game's debug commands are opt-in and imply blocked score submission."""

import types
import unittest

import dcmod_fakes

debug = dcmod_fakes._load("dcmod_debug_test", "mods/dcmod/debug.py")


class FakeConsole:
    def __init__(self):
        self.activated = 0

    def activateDebug(self):
        self.activated += 1


def settings(commands, block):
    return types.SimpleNamespace(game_debug_commands=commands, block_score_submission=block)


def _tokens(text):
    return dcmod_fakes._load("dcmod_console_args_game_test", "mods/dcmod/_console_args.py").tokenize(text).items


class GameCommandTests(unittest.TestCase):
    """`game <seed>`: the seed is given to `User.newGame` once, nothing is left over, no `options.debug`."""

    def tearDown(self):
        debug._pending_seed = None

    def test_seed_reaches_new_game_once(self):
        launched = []
        text = debug.start_game(1234, lambda: launched.append(debug.pending_seed()))
        self.assertEqual(launched, [1234])
        self.assertIn("seed 1234", text)
        self.assertEqual(debug.override_seed(777777), 1234)      # the `User.newGame` hook
        self.assertEqual(debug.override_seed(555), 555)           # consumed: later runs are the game's own
        self.assertIsNone(debug.pending_seed())

    def test_without_a_seed_the_game_picks_and_a_stale_seed_is_cleared(self):
        debug.start_game(5, lambda: None)
        text = debug.start_game(None, lambda: None)
        self.assertIn("random", text)
        self.assertEqual(debug.override_seed(42), 42)

    def test_failed_launch_leaves_no_seed_and_bad_seeds_are_refused(self):
        def boom():
            raise RuntimeError("no main")
        with self.assertRaisesRegex(RuntimeError, "no main"):
            debug.start_game(9, boom)
        self.assertIsNone(debug.pending_seed())
        for bad in (2 ** 31, -2 ** 31 - 1):
            with self.assertRaisesRegex(ValueError, "32-bit"):
                debug.start_game(bad, lambda: None)
        self.assertEqual(debug.start_game(-2 ** 31, lambda: None)[:8], "Starting")

    def test_extra_registers_after_the_game_commands_and_only_when_on(self):
        order = []

        class Console(FakeConsole):
            def activateDebug(self):
                order.append("game commands")

        debug.activate(Console(), settings(False, True), lambda text: None, lambda: order.append("extra"))
        self.assertEqual(order, [])
        debug.activate(Console(), settings(True, True), lambda text: None, lambda: order.append("extra"))
        self.assertEqual(order, ["game commands", "extra"])

    def test_command_registers_game_with_an_optional_int_seed(self):
        import sys
        added = {}
        fake_console = types.ModuleType("dcmod.console")
        fake_console.add_command = lambda name, function, help="", aliases=(): added.update(
            name=name, function=function, help=help)
        package = types.ModuleType("dcmod")
        package.__path__ = []
        package.console, package.debug = fake_console, debug
        modcore = types.ModuleType("modcore")
        modcore.Registration = object
        saved = {k: sys.modules.get(k) for k in ("dcmod", "dcmod.console", "dcmod.debug", "modcore")}
        sys.modules.update({"dcmod": package, "dcmod.console": fake_console, "dcmod.debug": debug, "modcore": modcore})
        try:
            command = dcmod_fakes._load("dcmod.game_command", "mods/dcmod/game_command.py")
            command.register()
            self.assertEqual(added["name"], "game")
            spec = dcmod_fakes._load("dcmod_console_args_game_test", "mods/dcmod/_console_args.py").Spec
            parsed = spec.from_function("game", added["function"])
            self.assertEqual(parsed.usage(), "/game [seed:int]")
            self.assertEqual(parsed.parse(_tokens("42"))[0], [42])
            self.assertEqual(parsed.parse([])[0], [])
            command.launch = lambda: None
            self.assertIn("seed 3", added["function"](3))
            self.assertEqual(debug.pending_seed(), 3)
        finally:
            for key, module in saved.items():
                if module is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = module
            sys.modules.pop("dcmod.game_command", None)


class DebugCommandTests(unittest.TestCase):
    def test_off_touches_nothing(self):
        console, logs = FakeConsole(), []
        self.assertFalse(debug.activate(console, settings(False, True), logs.append))
        self.assertEqual((console.activated, logs), (0, []))

    def test_on_activates_once_and_warns(self):
        console, logs = FakeConsole(), []
        self.assertTrue(debug.activate(console, settings(True, True), logs.append))
        self.assertEqual(console.activated, 1)
        self.assertEqual(len(logs), 1)
        self.assertIn("game_debug_commands", logs[0])

    def test_score_submission_forced_off_while_debug_commands_on(self):
        self.assertFalse(debug.score_submission_blocked(settings(False, False)))
        self.assertTrue(debug.score_submission_blocked(settings(False, True)))
        self.assertTrue(debug.score_submission_blocked(settings(True, False)))


if __name__ == "__main__":
    unittest.main()
