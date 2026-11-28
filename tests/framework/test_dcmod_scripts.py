"""`dcmod.scripthost`: the registry behind `Hlmod`, with the native layer faked (fake events and
scheduler; the module itself is pure Python and loaded by path)."""

import importlib.util
import logging
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("dcmod_scripthost_test", ROOT / "mods/dcmod/scripthost.py")
scripthost = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = scripthost
_spec.loader.exec_module(scripthost)


class _Registration:
    def __init__(self, close):
        self._close = close
        self.closed = False

    def close(self):
        if not self.closed:
            self.closed = True
            self._close()


class FakeEvent:
    def __init__(self, name):
        self.name = name
        self.subs = []

    def subscribe(self, callback, *, priority=0):
        entry = (priority, callback)
        self.subs.append(entry)
        self.subs.sort(key=lambda item: -item[0])
        return _Registration(lambda: self.subs.remove(entry))

    def emit(self, *args):
        for _, callback in tuple(self.subs):
            callback(*args)


class FakeScheduler:
    def __init__(self):
        self.entries = []

    def _add(self, seconds, fn, repeat):
        entry = {"seconds": seconds, "fn": fn, "repeat": repeat, "cancelled": False}
        self.entries.append(entry)
        return _Registration(lambda: entry.__setitem__("cancelled", True))

    def after(self, seconds, fn):
        return self._add(seconds, fn, False)

    def every(self, seconds, fn):
        return self._add(seconds, fn, True)

    def tick(self):
        for entry in tuple(self.entries):
            if not entry["cancelled"]:
                entry["fn"]()
                if not entry["repeat"]:
                    entry["cancelled"] = True


NAMES = ("game_ready", "run_started", "run_ended", "hero_damaged", "level_entered", "frame", "save_loaded")


def make(**kwargs):
    events = {name: FakeEvent(name) for name in NAMES}
    scheduler = FakeScheduler()
    host = scripthost.ScriptHost(events, scheduler=scheduler, **kwargs)
    return host, events, scheduler


class SubscriptionTests(unittest.TestCase):
    def test_arguments_are_delivered_unchanged(self):
        host, events, _ = make()
        seen = []
        host.begin("m")
        api = host.api_for("m")
        hero = object()
        api["on"]("hero_damaged", lambda *a: seen.append(a))
        host.end("m")
        events["hero_damaged"].emit(hero, 7, None)
        self.assertEqual(seen, [(hero, 7, None)])

    def test_unknown_event_and_non_callable_are_script_errors(self):
        host, _, _ = make()
        host.begin("m")
        api = host.api_for("m")
        with self.assertRaises(ValueError):
            api["on"]("nope", lambda: None)
        with self.assertRaises(TypeError):
            api["on"]("frame", "not a function")

    def test_once_and_off(self):
        host, events, _ = make()
        host.begin("m")
        api = host.api_for("m")
        calls = []
        api["once"]("frame", lambda: calls.append("once"))
        handle = api["on"]("frame", lambda: calls.append("on"))
        events["frame"].emit()
        events["frame"].emit()
        self.assertEqual(calls, ["once", "on", "on"])
        self.assertTrue(api["off"](handle))
        self.assertFalse(api["off"](handle))
        events["frame"].emit()
        self.assertEqual(calls, ["once", "on", "on"])

    def test_event_is_unsubscribed_when_nobody_listens(self):
        host, events, _ = make()
        host.begin("m")
        api = host.api_for("m")
        self.assertEqual(events["frame"].subs, [])
        handle = api["on"]("frame", lambda: None)
        self.assertEqual(len(events["frame"].subs), 1)
        api["off"](handle)
        self.assertEqual(events["frame"].subs, [])

    def test_off_cannot_remove_another_owners_listener(self):
        host, events, _ = make()
        host.begin("a")
        host.begin("b")
        handle = host.api_for("a")["on"]("frame", lambda: None)
        self.assertFalse(host.api_for("b")["off"](handle))
        self.assertEqual(host.listener_count("a"), 1)

    def test_events_has_and_version(self):
        host, _, _ = make()
        api = host.api_for("m", array=lambda names: ("array", names))
        self.assertEqual(api["events"], ("array", sorted(NAMES)))
        self.assertTrue(api["has"]("frame"))
        self.assertFalse(api["has"]("nope"))
        self.assertEqual(api["version"], scripthost.API_VERSION)


class OwnerTests(unittest.TestCase):
    def test_rerun_replaces_the_owners_subscriptions(self):
        host, events, scheduler = make()
        calls = []
        for run in (1, 2, 3):
            host.begin("m")
            api = host.api_for("m")
            api["on"]("frame", lambda run=run: calls.append(run))
            api["every"](1, lambda run=run: calls.append(("t", run)))
            host.end("m")
        events["frame"].emit()
        scheduler.tick()
        self.assertEqual(calls, [3, ("t", 3)])
        self.assertEqual(host.listener_count(), 1)
        self.assertEqual(host.timer_count("m"), 1)

    def test_other_owners_are_untouched(self):
        host, events, _ = make()
        calls = []
        host.begin("a")
        host.api_for("a")["on"]("frame", lambda: calls.append("a"))
        host.begin("b")
        host.api_for("b")["on"]("frame", lambda: calls.append("b"))
        host.begin("a")
        events["frame"].emit()
        self.assertEqual(calls, ["b"])

    def test_drop_forgets_owner(self):
        host, events, scheduler = make()
        host.begin("a")
        api = host.api_for("a")
        api["on"]("frame", lambda: None)
        api["after"](1, lambda: None)
        host.drop("a")
        self.assertEqual(host.owners(), [])
        self.assertEqual(events["frame"].subs, [])
        self.assertTrue(all(entry["cancelled"] for entry in scheduler.entries))

    def test_first_subscription_is_announced_once(self):
        host, _, _ = make()
        host.begin("mod-1")
        api = host.api_for("mod-1")
        with self.assertLogs("dcmod.scripts", level="WARNING") as logs:
            api["on"]("frame", lambda: None)
            api["on"]("frame", lambda: None)
        self.assertEqual(len([l for l in logs.output if "mod-1" in l]), 1)


class StickyTests(unittest.TestCase):
    def test_late_subscriber_gets_last_args_after_the_script_loaded(self):
        host, events, _ = make()
        events["game_ready"].emit("boot-1")
        events["game_ready"].emit("boot-2")
        seen = []
        host.begin("m")
        api = host.api_for("m")
        api["on"]("game_ready", lambda *a: seen.append(a))
        self.assertEqual(seen, [])          # queued until the top level finished
        host.end("m")
        self.assertEqual(seen, [("boot-2",)])
        self.assertTrue(api["fired"]("game_ready"))

    def test_subscribing_after_load_replays_immediately(self):
        host, events, _ = make()
        events["game_ready"].emit("boot")
        host.begin("m")
        host.end("m")
        seen = []
        host.api_for("m")["on"]("game_ready", lambda *a: seen.append(a))
        self.assertEqual(seen, [("boot",)])

    def test_gameplay_events_are_never_replayed(self):
        host, events, _ = make()
        events["hero_damaged"].emit("hero", 1, None)
        events["frame"].emit()
        seen = []
        host.begin("m")
        api = host.api_for("m")
        api["on"]("hero_damaged", lambda *a: seen.append(a))
        api["on"]("frame", lambda *a: seen.append(a))
        host.end("m")
        self.assertEqual(seen, [])
        self.assertFalse(api["fired"]("hero_damaged"))

    def test_run_started_is_sticky_only_while_the_run_lives(self):
        host, events, _ = make()
        events["run_started"].emit("game")
        self.assertTrue(host.fired("run_started"))
        events["run_ended"].emit("game")
        self.assertFalse(host.fired("run_started"))

    def test_once_listener_replayed_once(self):
        host, events, _ = make()
        events["game_ready"].emit("boot")
        seen = []
        host.begin("m")
        host.api_for("m")["once"]("game_ready", lambda *a: seen.append(a))
        host.end("m")
        events["game_ready"].emit("boot")
        self.assertEqual(seen, [("boot",)])             # the replay used it up

    def test_rerun_replays_again(self):
        host, events, _ = make()
        events["game_ready"].emit("boot")
        seen = []
        for _ in range(2):
            host.begin("m")
            host.api_for("m")["on"]("game_ready", lambda *a: seen.append(a))
            host.end("m")
        self.assertEqual(seen, [("boot",), ("boot",)])


class FailureTests(unittest.TestCase):
    def test_failing_listener_is_logged_and_dropped_after_n(self):
        host, events, _ = make(max_failures=3)
        calls = []
        host.begin("bad")
        host.begin("good")
        host.api_for("bad")["on"]("frame", lambda: 1 / 0)
        host.api_for("good")["on"]("frame", lambda: calls.append(1))
        with self.assertLogs("dcmod.scripts", level="WARNING") as logs:
            for _ in range(5):
                events["frame"].emit()
        self.assertEqual(len(calls), 5)
        self.assertEqual(host.listener_count("bad"), 0)
        self.assertTrue(any("dropping" in line and "bad" in line for line in logs.output))
        self.assertEqual(sum("failed (" in line for line in logs.output), 3)

    def test_success_resets_the_count(self):
        host, events, _ = make(max_failures=2)
        state = {"n": 0}

        def flaky():
            state["n"] += 1
            if state["n"] % 2:
                raise RuntimeError("boom")

        host.begin("m")
        host.api_for("m")["on"]("frame", flaky)
        with self.assertLogs("dcmod.scripts", level="WARNING"):
            for _ in range(6):
                events["frame"].emit()
        self.assertEqual(host.listener_count("m"), 1)

    def test_failing_timer_is_cancelled(self):
        host, _, scheduler = make(max_failures=2)
        host.begin("m")
        host.api_for("m")["every"](1, lambda: 1 / 0)
        with self.assertLogs("dcmod.scripts", level="WARNING"):
            scheduler.tick()
            scheduler.tick()
        self.assertEqual(host.timer_count("m"), 0)


class TimerTests(unittest.TestCase):
    def test_after_runs_once_and_every_until_cancelled(self):
        host, _, scheduler = make()
        host.begin("m")
        api = host.api_for("m")
        calls = []
        api["after"](1, lambda: calls.append("after"))
        handle = api["every"](1, lambda: calls.append("every"))
        scheduler.tick()
        scheduler.tick()
        self.assertEqual(calls, ["after", "every", "every"])
        self.assertTrue(api["cancel"](handle))
        scheduler.tick()
        self.assertEqual(calls, ["after", "every", "every"])

    def test_bad_arguments(self):
        host, _, _ = make()
        host.begin("m")
        api = host.api_for("m")
        with self.assertRaises(ValueError):
            api["every"](0, lambda: None)
        with self.assertRaises(TypeError):
            api["after"]("1", lambda: None)
        with self.assertRaises(TypeError):
            api["after"](True, lambda: None)


class ToggleAndCleanupTests(unittest.TestCase):
    def test_turning_the_setting_off_stops_delivery_and_releases_everything(self):
        flag = {"on": True}
        host, events, scheduler = make(enabled=lambda: flag["on"])
        calls = []
        host.begin("m")
        api = host.api_for("m")
        api["on"]("frame", lambda: calls.append(1))
        api["every"](1, lambda: calls.append(2))
        events["frame"].emit()
        flag["on"] = False
        events["frame"].emit()
        self.assertEqual(calls, [1])
        self.assertTrue(host.closed)
        self.assertEqual(events["frame"].subs, [])
        self.assertTrue(all(sub == [] for sub in (e.subs for e in events.values())))
        self.assertTrue(all(entry["cancelled"] for entry in scheduler.entries))
        with self.assertRaises(RuntimeError):
            host.begin("m")

    def test_shutdown_closes_recorders_and_is_idempotent(self):
        host, events, _ = make()
        self.assertTrue(events["game_ready"].subs)       # sticky recorder
        host.shutdown()
        host.shutdown()
        self.assertTrue(all(not e.subs for e in events.values()))
        events["game_ready"].emit("x")
        self.assertFalse(host.fired("game_ready"))


class StoreTests(unittest.TestCase):
    def test_scalar_store(self):
        stores = {}
        host, _, _ = make(config_store=lambda owner: stores.setdefault(owner, {}),
                          save_store=lambda owner: stores.setdefault("save-" + owner, {}))
        host.begin("m")
        api = host.api_for("m")
        config, save = api["config"], api["save"]
        config["set"]("k", 3)
        save["set"]("k", "slot")
        self.assertEqual(config["get"]("k"), 3)
        self.assertEqual(config["get"]("missing", 9), 9)
        self.assertEqual(save["get"]("k"), "slot")
        self.assertTrue(config["has"]("k"))
        self.assertTrue(config["remove"]("k"))
        self.assertFalse(config["remove"]("k"))
        with self.assertRaises(TypeError):
            config["set"]("k", [1])
        with self.assertRaises(TypeError):
            config["get"]("")

    def test_no_store_api_without_factories(self):
        host, _, _ = make()
        self.assertNotIn("config", host.api_for("m"))

    def test_game_hero_and_data_services(self):
        host, _, _ = make(game=lambda: "game", hero=lambda: "hero", data_row=lambda s, i: (s, i))
        api = host.api_for("m")
        self.assertEqual((api["game"](), api["hero"](), api["data"]("item", "Sword")), ("game", "hero", ("item", "Sword")))
        with self.assertRaises(TypeError):
            api["data"]("item", 3)


class MathTests(unittest.TestCase):
    def test_math_object(self):
        m = scripthost.math_api()
        self.assertEqual((m["floor"](2.7), m["ceil"](2.1), m["round"](2.5), m["round"](-2.5)), (2, 3, 3, -2))
        self.assertIsInstance(m["floor"](2.7), int)
        self.assertEqual((m["min"](1, 2), m["max"](1, 2), m["abs"](-3), m["sqrt"](9)), (1, 2, 3, 3.0))
        self.assertTrue(0 <= m["random"]() < 1)
        with self.assertRaises(TypeError):
            m["floor"]("1")


class HelperTests(unittest.TestCase):
    def test_mod_dir_of(self):
        self.assertEqual(scripthost.mod_dir_of("/w/content/588650/123/Scripts/"), "/w/content/588650/123")
        self.assertEqual(scripthost.mod_dir_of("C:\\w\\123\\Scripts/"), "C:/w/123")

    def test_split_list(self):
        self.assertEqual(scripthost.split_list(" a, b ,,c ", ","), ["a", "b", "c"])
        self.assertEqual(scripthost.split_list("", ","), [])

    def test_event_names(self):
        module = type(sys)("m")
        module.a = FakeEvent("a")
        module._b = FakeEvent("b")
        module.c = 3
        self.assertEqual(list(scripthost.event_names(module, FakeEvent)), ["a"])


if __name__ == "__main__":
    unittest.main()
