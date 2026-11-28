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
