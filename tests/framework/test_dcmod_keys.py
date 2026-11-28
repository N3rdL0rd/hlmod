"""dcmod.keys: registration, persistence through modcore.storage, key polling and the
rebind capture, with the game's input and controller faked."""

import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import dcmod_fakes

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mods"))

import modcore  # noqa: E402  (the real package: keys needs the real storage)
from modcore import storage  # noqa: E402


def load():
    saved = {name: sys.modules.get(name) for name in ("dcmod", "dcmod.lang", "dcmod._texts", "dcmod.keys")}
    try:
        dcmod_fakes.load_dcmod_text()
        spec = importlib.util.spec_from_file_location("dcmod_keys_test", ROOT / "mods/dcmod/keys.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    return module


keys = load()


class FakeInts:
    """What `hl.types.ArrayBytes_Int` offers: `length` and `getDyn`."""

    def __init__(self, values):
        self.values = list(values)
        self.length = len(self.values)

    def getDyn(self, index):
        return self.values[index]


class KeysBase(unittest.TestCase):
    def setUp(self):
        keys._actions.clear()
        keys._stores.clear()
        keys._active = None
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        previous = storage.data_root()
        storage.set_data_root(directory.name)
        self.addCleanup(storage.set_data_root, previous)
        self.root = Path(directory.name)
        modules, self.game = dcmod_fakes.fake_game_modules("en")
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.down, self.pressed, self.pad_down, self.pad_pressed = set(), set(), set(), set()
        for name, state in (("_key_down", self.down), ("_key_pressed", self.pressed),
                            ("_pad_down", self.pad_down), ("_pad_pressed", self.pad_pressed)):
            patcher = mock.patch.object(keys, name, lambda code, state=state: code in state)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.real_game_bindings = keys._game_bindings
        patcher = mock.patch.object(keys, "_game_bindings", lambda: ({}, {}))
        patcher.start()
        self.addCleanup(patcher.stop)

    def reopen(self):
        """Drop the in-memory store, as a restart would, after flushing it."""
        for store in keys._stores.values():
            store.save()
        keys._stores.clear()


class KeysTest(KeysBase):
    def test_defaults_then_a_saved_choice_survives_a_restart(self):
        keys.register("panel", default_key=75, default_pad=2, mod="demo")
        self.assertEqual(keys.binding("panel", mod="demo"), (75, 2))
        keys.set_binding("panel", key=70, mod="demo")
        self.assertEqual(keys.binding("panel", mod="demo"), (70, 2))      # the pad is untouched
        self.reopen()
        self.assertTrue((self.root / "demo" / "keybinds.json").is_file())  # a mod's own data, not the game's options
        self.assertEqual(keys.binding("panel", mod="demo"), (70, 2))

    def test_unbinding_is_remembered_and_reset_restores_the_defaults(self):
        keys.register("panel", default_key=75, default_pad=2, mod="demo")
        keys.set_binding("panel", key=None, pad=None, mod="demo")
        self.reopen()
        self.assertEqual(keys.binding("panel", mod="demo"), (None, None))   # a cleared default stays cleared
        keys.reset("panel", mod="demo")
        self.assertEqual(keys.binding("panel", mod="demo"), (75, 2))

    def test_bad_stored_values_fall_back_and_bad_codes_are_refused(self):
        keys.register("panel", default_key=75, mod="demo")
        keys._store("demo")["keys"] = {"panel": "K"}
        self.assertEqual(keys.binding("panel", mod="demo").key, 75)
        with self.assertRaises(ValueError):
            keys.set_binding("panel", key=-1, mod="demo")
        with self.assertRaises(ValueError):
            keys.set_binding("panel", key="K", mod="demo")
        with self.assertRaises(ValueError):
            keys.register("other", default_key=True and "K", mod="demo")

    def test_registration_rules_and_cleanup(self):
        registration = keys.register("panel", mod="demo")
        with self.assertRaises(ValueError):
            keys.register("panel", mod="demo")
        keys.register("panel", mod="other")             # ids are per mod
        with self.assertRaises(KeyError):
            keys.binding("missing", mod="demo")
        with self.assertRaises(RuntimeError):
            keys.register("needs_a_mod")                # no running mod and no mod=
        keys.set_binding("panel", key=9, mod="demo")
        registration.close()
        self.assertNotIn(("demo", "panel"), keys._actions)
        self.assertNotIn("demo", keys._stores)           # flushed and dropped with its last action
        self.assertTrue((self.root / "demo" / "keybinds.json").is_file())

    def test_is_down_and_is_pressed_read_key_or_pad_and_nothing_when_unbound(self):
        keys.register("panel", default_key=75, default_pad=2, mod="demo")
        keys.register("free", mod="demo")
        self.assertFalse(keys.is_down("panel", mod="demo"))
        self.down.add(75)
        self.assertTrue(keys.is_down("panel", mod="demo"))
        self.assertFalse(keys.is_pressed("panel", mod="demo"))
        self.down.clear()
        self.pad_pressed.add(2)
        self.assertTrue(keys.is_pressed("panel", mod="demo"))
        self.pad_pressed.clear()
        self.pressed.add(0)
        self.assertFalse(keys.is_pressed("free", mod="demo"))   # unbound: code 0 is not "no key"
        keys.set_binding("panel", key=70, mod="demo")           # the saved choice is what is read
        self.pressed.update({75})
        self.assertFalse(keys.is_pressed("panel", mod="demo"))
        self.pressed.add(70)
        self.assertTrue(keys.is_pressed("panel", mod="demo"))

    def test_names_and_conflicts_with_the_games_bindings_and_other_mods(self):
        self.assertEqual([keys.key_name(code) for code in (75, 112, 27, 999, None)],
                         ["K", "F1", "Esc", "Key 999", "not bound"])
        self.assertEqual((keys.pad_name(3), keys.pad_name(None)), ("Button 3", "not bound"))
        mine = keys._ensure("demo", "panel", "Panel", 75, 2)
        keys.register("theirs", default_key=75, mod="other")
        with mock.patch.object(keys, "_game_bindings", lambda: ({75: ["Jump", "Dodge"]}, {9: ["Heal"]})):
            self.assertEqual(keys.conflicts(mine, "key"), ["Jump", "Dodge", "other/theirs"])
            self.assertEqual(keys.conflicts(mine, "pad"), [])
            self.assertEqual(keys.describe(mine, "key"), "Keyboard: K (also: Jump, Dodge, other/theirs)")
            self.assertEqual(keys.describe(mine, "pad"), "Gamepad: Button 2")
        keys.set_binding("panel", key=None, mod="demo")
        self.assertEqual(keys.describe(mine, "key"), "Keyboard: not bound")

    def test_unreadable_game_state_leaves_only_mod_conflicts(self):
        mine = keys._ensure("demo", "panel", "Panel", 75, None)
        with mock.patch.object(keys, "_game_bindings", side_effect=RuntimeError("no controller")):
            with self.assertLogs("dcmod.keys", "DEBUG"):
                self.assertEqual(keys.conflicts(mine, "key"), [])

    def test_game_bindings_reads_the_live_profiles_by_action_name(self):
        profiles = types.SimpleNamespace(
            primary=FakeInts([-1, 32, 75]), secondary=FakeInts([-1, -1, -1]), third=FakeInts([-1, -1, 75]),
            padA=FakeInts([0, -1, -1]), padB=FakeInts([-1, -1, -1]), padC=FakeInts([-1, -1, -1]))
        with mock.patch.object(keys, "_controller", lambda: types.SimpleNamespace(get_bindings=lambda: profiles)):
            keyboard, pad = self.real_game_bindings()
        self.assertEqual(keyboard, {32: ["Dodge"], 75: ["Main weapon"]})   # the same action in two slots is listed once
        self.assertEqual(pad, {0: ["Jump"]})


class CaptureTest(KeysBase):
    def setUp(self):
        super().setUp()
        self.entry = keys._ensure("demo", "panel", "Panel", 75, 2)
        self.frames = []
        self.locks = []
        self.outcomes = []
        for name, value in (("_key_candidates", lambda: [75, 70, 71]), ("_pad_cancel_buttons", lambda: [1]),
                            ("_pad_candidates", lambda options: [0, 2, 3]),
                            ("_lock", lambda options, locked: self.locks.append(locked)),
                            ("_subscribe_frame", self.subscribe)):
            patcher = mock.patch.object(keys, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.options = types.SimpleNamespace(destroyed=False)

    def subscribe(self, callback):
        registration = modcore.Registration(lambda: self.frames.remove(callback))
        self.frames.append(callback)
        return registration

    def tick(self):
        for callback in tuple(self.frames):
            callback()

    def start(self, kind="key"):
        return keys.start_capture(self.entry, kind, self.options, self.outcomes.append)

    def test_poll_skips_the_opening_frame_then_reports_cancel_clear_or_the_key(self):
        capture = keys.Capture("key", [70, 71], pad_cancel=[1])
        self.pressed.add(70)
        self.assertIsNone(capture.poll())                       # the press that opened the capture
        self.assertEqual(capture.poll(), ("set", 70))
        self.pressed.update({27, 70})
        self.assertEqual(capture.poll(), ("cancel", None))      # Escape beats everything
        self.pressed.discard(27)
        self.pressed.add(46)
        self.assertEqual(capture.poll(), ("clear", None))
        self.pressed.clear()
        self.assertIsNone(capture.poll())
        pad = keys.Capture("pad", [0, 2], pad_cancel=[1])
        pad.poll()
        self.pressed.add(70)                                    # keyboard presses do not bind a pad button
        self.assertIsNone(pad.poll())
        self.pad_pressed.add(2)
        self.assertEqual(pad.poll(), ("set", 2))
        self.pad_pressed.add(1)
        self.assertEqual(pad.poll(), ("cancel", None))          # the game's CANCEL button cancels

    def test_a_captured_key_is_saved_and_the_screen_unlocked(self):
        self.assertTrue(self.start())
        self.assertEqual(self.locks, [True])
        self.assertTrue(keys.capturing())
        self.pressed.add(70)
        self.tick()                                             # opening frame: ignored
        self.assertEqual(self.outcomes, [])
        self.tick()
        self.assertEqual(self.outcomes, ["set"])
        self.assertEqual(keys.binding("panel", mod="demo"), (70, 2))
        # the engine runs this listener before the options screen's update: the key just pressed
        # must not reach the screen, nor the mod's action, until the next frame
        self.assertEqual((self.locks, keys.capturing()), ([True], True))
        self.tick()
        self.assertEqual((self.locks, self.frames, keys.capturing()), ([True, False], [], False))

    def test_pad_capture_and_clear(self):
        self.start("pad")
        self.pad_pressed.add(3)
        self.tick()
        self.tick()
        self.tick()
        self.assertEqual(keys.binding("panel", mod="demo"), (75, 3))
        self.pad_pressed.clear()
        self.start("key")
        self.pressed.add(8)
        self.tick()
        self.tick()
        self.tick()
        self.assertEqual((self.outcomes, keys.binding("panel", mod="demo")), (["set", "clear"], (None, 3)))

    def test_escape_leaves_everything_as_it_was(self):
        self.start()
        self.pressed.add(27)
        self.tick()
        self.tick()
        self.assertEqual((self.outcomes, self.locks), (["cancel"], [True]))   # still locked: Esc is pressed this frame
        self.tick()
        self.assertEqual((self.outcomes, keys.binding("panel", mod="demo"), self.locks),
                         (["cancel"], (75, 2), [True, False]))

    def test_only_one_capture_runs_and_no_action_fires_meanwhile(self):
        self.assertTrue(self.start())
        self.assertFalse(self.start())
        self.assertEqual(self.locks, [True])
        self.down.add(75)
        self.assertFalse(keys.is_down("panel", mod="demo"))     # pressing the new key must not trigger the mod
        self.pressed.add(27)
        self.tick()
        self.tick()
        self.assertFalse(keys.is_down("panel", mod="demo"))
        self.tick()
        self.assertTrue(keys.is_down("panel", mod="demo"))

    def test_leaving_the_screen_or_unloading_the_mod_cancels(self):
        self.start()
        self.options.destroyed = True
        self.tick()
        self.assertEqual((self.outcomes, self.locks, self.frames), (["cancel"], [True, False], []))
        self.options.destroyed = False
        created = []

        class Recorded(modcore.Registration):
            def __init__(self, close, **kwargs):
                super().__init__(close, **kwargs)
                created.append(self)

        with mock.patch.object(keys, "Registration", Recorded):
            self.start()
        created[-1].close()                                      # the capture's mod-owned handle: the mod unloads
        self.assertEqual((self.outcomes, self.locks, self.frames, keys.capturing()),
                         (["cancel", "cancel"], [True, False, True, False], [], False))

    def test_a_failing_save_cancels_instead_of_hanging(self):
        self.start()
        self.pressed.add(70)
        self.tick()
        with mock.patch.object(keys, "set_binding", side_effect=OSError("disk full")):
            with self.assertLogs("dcmod.keys", "ERROR"):
                self.tick()
        self.tick()
        self.assertEqual((self.outcomes, keys.capturing(), self.locks), (["cancel"], False, [True, False]))


if __name__ == "__main__":
    unittest.main()
