"""`modcore.persist` (declaration, capture, prune, restore, cleanup) and the Dead Cells identity
rules in `dcmod.persist`. Native classes are faked: persisted classes are plain Python classes,
the store is a dict, and `dcmod.persist` is loaded by path under a fake `dcmod` package."""

import importlib.util
import json
import sys
import tempfile
import textwrap
import types
import unittest
from importlib import invalidate_caches
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mods"))

from modcore import load_mod, persist, unload_mod  # noqa: E402


class Backend(dict):
    """`store_for(mod_id)`: one dict per mod, standing in for `saves.data`."""

    def __call__(self, mod_id):
        return self.setdefault(mod_id, {})

    def document(self, mod_id="m"):
        return self.get(mod_id, {}).get(persist.STORE_KEY)


def reset():
    persist._entries.clear()
    persist._identities.clear()
    persist._memory.clear()
    persist._doc_warned.clear()
    persist.set_backend(None)


class Base(unittest.TestCase):
    def setUp(self):
        reset()
        self.addCleanup(reset)
        self.backend = Backend()
        persist.set_backend(self.backend)

    def register(self, cls, owner="m", **options):
        persist.register(cls, owner=owner, **options)
        return cls


class Counter:
    __persist__ = ("charges", "tag")
    charges = 0

    def __init__(self, ident):
        self.ident = ident
        self.restored = 0

    def persist_key(self):
        return self.ident

    def on_restore(self):
        self.restored += 1


def counter_class(**namespace):
    return type("Counter", (Counter,), namespace)


class DeclarationTests(Base):
    def assertRejected(self, cls, pattern):
        with self.assertRaisesRegex(persist.PersistError, pattern):
            persist.register(cls, owner="m")
        self.assertNotIn(cls, persist._entries)

    def test_clear_errors_for_bad_declarations(self):
        class Plain:
            def persist_key(self):
                return 1
        self.assertRejected(Plain, "no __persist__")
        for bad, pattern in (("charges", "tuple of attribute names"), ((), "empty"), (("a b",), "not an attribute name"),
                             (("a", "a"), "listed twice"), (("__x",), "reserved"), (("on_restore",), "reserved"),
                             ((3,), "not an attribute name")):
            self.assertRejected(counter_class(__persist__=bad), pattern)

    def test_methods_and_unserialisable_defaults_are_refused(self):
        self.assertRejected(counter_class(__persist__=("helper",), helper=lambda self: 1), "method or property")
        self.assertRejected(counter_class(__persist__=("blob",), blob=object()), "not JSON-serialisable")
        self.assertRejected(counter_class(__persist__=("blob",), blob=float("nan")), "not JSON-serialisable")

    def test_native_fields_are_the_games_to_save(self):
        self.assertRejected(counter_class(__persist__=("item",), _hl_fields={"item": 1}), "native game field")

    def test_a_class_without_identity_is_refused_with_the_way_out(self):
        class Anonymous:
            __persist__ = ("charges",)
        self.assertRejected(Anonymous, "persist_key")

    def test_identity_provider_stands_in_for_persist_key(self):
        persist.add_identity(persist.Identity("things", lambda cls: issubclass(cls, Anonymous), lambda obj: obj.n))

        class Anonymous:
            __persist__ = ("charges",)
        persist.register(Anonymous, owner="m")
        self.assertIn(Anonymous, persist._entries)

    def test_registering_twice_or_reusing_a_name_is_an_error(self):
        first = self.register(counter_class())
        with self.assertRaisesRegex(persist.PersistError, "already registered"):
            persist.register(first, owner="m")
        with self.assertRaisesRegex(persist.PersistError, "already persists a class named"):
            persist.register(counter_class(), owner="m")
        persist.register(counter_class(), owner="m", name="Other")
        persist.register(counter_class(), owner="n")

    def test_needs_a_running_mod_or_owner(self):
        with self.assertRaisesRegex(persist.PersistError, "inside a mod"):
            persist.register(counter_class())

    def test_decorator_form_returns_the_class(self):
        cls = counter_class()
        self.assertIs(persist.register(owner="m")(cls), cls)
        self.assertIn(cls, persist._entries)


class CaptureRestoreTests(Base):
    def test_state_round_trip_through_the_store(self):
        cls = self.register(counter_class())
        live = cls("a")
        live.charges, live.tag = 5, "x"
        self.assertEqual(persist.state(live), {"charges": 5, "tag": "x"})
        report = persist.capture()["m"]
        self.assertEqual((report.saved, report.written), (1, True))
        self.assertEqual(self.backend.document(), {"v": 1, "classes": {"Counter": {"a": {"charges": 5, "tag": "x"}}}})
        json.dumps(self.backend.document())

        fresh = cls("a")
        self.assertTrue(persist.restore(fresh))
        self.assertEqual((fresh.charges, fresh.tag, fresh.restored), (5, "x", 1))
        other = cls("b")
        self.assertFalse(persist.restore(other))
        self.assertEqual((other.charges, other.restored), (0, 0))

    def test_unset_attributes_are_not_stored_and_class_defaults_are(self):
        cls = self.register(counter_class())
        live = cls("a")
        persist.capture()
        self.assertEqual(self.backend.document()["classes"]["Counter"]["a"], {"charges": 0})
        self.assertIsNotNone(live)

    def test_restore_does_not_share_mutable_values(self):
        cls = self.register(counter_class(__persist__=("items",)))
        live = cls("a")
        live.items = [1, 2]
        persist.capture()
        fresh = cls("a")
        persist.restore(fresh)
        fresh.items.append(3)
        self.assertEqual(self.backend.document()["classes"]["Counter"]["a"]["items"], [1, 2])

    def test_capture_prunes_objects_that_are_gone(self):
        cls = self.register(counter_class())
        keep, gone = cls("keep"), cls("gone")
        persist.capture()
        self.assertEqual(set(self.backend.document()["classes"]["Counter"]), {"keep", "gone"})
        del gone
        import gc
        gc.collect()
        report = persist.capture()["m"]
        self.assertEqual(set(self.backend.document()["classes"]["Counter"]), {"keep"})
        self.assertEqual(report.pruned, 1)
        del keep
        gc.collect()
        persist.capture()
        self.assertNotIn(persist.STORE_KEY, self.backend["m"])

    def test_anchors_keep_objects_the_game_still_has_and_drop_the_rest(self):
        class Thing:
            __persist__ = ("charges",)
            charges = 0

            def __init__(self, n):
                self.n = n
        existing = {"1", "3"}
        persist.add_identity(persist.Identity("things", lambda cls: issubclass(cls, Thing),
                                              lambda obj: obj.n, lambda context: existing if context else None))
        persist.register(Thing, owner="m", name="Thing")
        self.backend("m")[persist.STORE_KEY] = {"v": 1, "classes": {"Thing": {
            "1": {"charges": 4}, "2": {"charges": 9}, "3": {"charges": 1}}}}
        live = Thing(3)
        live.charges = 8
        persist.capture("context")
        table = self.backend.document()["classes"]["Thing"]
        self.assertEqual(table, {"1": {"charges": 4}, "3": {"charges": 8}})
        persist.capture(None)         # the context cannot say what exists: nothing is pruned
        self.assertEqual(self.backend.document()["classes"]["Thing"], table)

    def test_persist_alive_decides_for_classes_with_their_own_key(self):
        cls = self.register(counter_class(persist_alive=classmethod(lambda cls, key: key.startswith("keep"))))
        self.backend("m")[persist.STORE_KEY] = {"v": 1, "classes": {"Counter": {
            "keep1": {"charges": 1}, "drop1": {"charges": 2}}}}
        persist.capture()
        self.assertEqual(set(self.backend.document()["classes"]["Counter"]), {"keep1"})

    def test_size_cap_keeps_the_previous_document_and_warns(self):
        cls = self.register(counter_class(__persist__=("blob",)))
        live = cls("a")
        live.blob = "x"
        persist.capture()
        previous = json.loads(json.dumps(self.backend.document()))
        live.blob = "y" * (persist.MAX_BYTES + 10)
        with self.assertLogs("modcore.persist", "WARNING") as logs:
            report = persist.capture()["m"]
        self.assertIn("byte limit", logs.output[0])
        self.assertIn("mod m", logs.output[0])
        self.assertFalse(report.written)
        self.assertEqual(self.backend.document(), previous)

    def test_snapshot_hands_a_dropped_objects_state_to_its_successor(self):
        cls = self.register(counter_class(persist_alive=classmethod(lambda cls, key: True)))
        old = cls("a")
        old.charges = 6
        self.assertTrue(persist.snapshot(old))
        del old
        import gc
        gc.collect()
        persist.capture()                       # nothing live, the snapshot is written
        self.assertEqual(persist._entries[cls].instances, {})
        self.assertEqual(self.backend.document()["classes"]["Counter"]["a"]["charges"], 6)
        successor = cls("a")
        persist.restore(successor)
        self.assertEqual(successor.charges, 6)

    def test_forget_removes_stored_and_remembered_state(self):
        cls = self.register(counter_class())
        live = cls("a")
        live.charges = 3
        persist.capture()
        persist.snapshot(live)
        persist.forget(live)
        self.assertNotIn("a", self.backend.document()["classes"]["Counter"])
        self.assertFalse(persist.restore(cls("a")))
        live.charges = 4
        persist.capture()
        persist.forget(cls, "a")
        self.assertFalse(persist.restore(cls("a")))
        with self.assertRaisesRegex(persist.PersistError, "needs a key"):
            persist.forget(cls)

    def test_subclasses_of_a_registered_class_share_its_registration(self):
        parent = self.register(counter_class())
        child = type("Child", (parent,), {})
        live = child("c")
        live.charges = 2
        persist.capture()
        self.assertEqual(self.backend.document()["classes"]["Counter"]["c"]["charges"], 2)

    def test_mods_keep_separate_documents(self):
        first = self.register(counter_class(), owner="m")
        second = self.register(counter_class(), owner="n")
        a, b = first("k"), second("k")
        a.charges, b.charges = 1, 2
        persist.capture()
        self.assertEqual(self.backend.document("m")["classes"]["Counter"]["k"]["charges"], 1)
        self.assertEqual(self.backend.document("n")["classes"]["Counter"]["k"]["charges"], 2)

    def test_newer_document_is_left_alone(self):
        cls = self.register(counter_class())
        newer = {"v": 99, "classes": {"Counter": {"a": {"charges": 1}}}}
        self.backend("m")[persist.STORE_KEY] = newer
        live = cls("a")
        with self.assertLogs("modcore.persist", "WARNING"):
            persist.capture()
        self.assertEqual(self.backend.document(), newer)
        self.assertFalse(persist.restore(live))


class FailureTests(Base):
    def test_capture_never_raises_and_names_the_mod(self):
        cls = self.register(counter_class())
        live = cls("a")
        broken = mock.MagicMock(side_effect=OSError("disk"))
        persist.set_backend(broken)
        with self.assertLogs("modcore.persist", "ERROR") as logs:
            self.assertEqual(persist.capture(), {})
        self.assertIn("mod m", logs.output[0])
        self.assertIsNotNone(live)

    def test_one_bad_object_does_not_block_the_others(self):
        cls = self.register(counter_class())
        bad, good = cls("bad"), cls("good")
        bad.charges = object()
        good.charges = 2
        with self.assertLogs("modcore.persist", "ERROR") as logs:
            report = persist.capture()["m"]
        self.assertIn("not JSON-serialisable", logs.output[0])
        self.assertEqual((report.saved, report.skipped), (1, 1))
        self.assertEqual(set(self.backend.document()["classes"]["Counter"]), {"good"})

    def test_failing_or_invalid_keys_skip_the_object(self):
        def explode(self):
            raise RuntimeError("no id")
        cls = self.register(counter_class(persist_key=explode))
        live = cls("a")
        with self.assertLogs("modcore.persist", "ERROR"):
            self.assertEqual(persist.capture()["m"].saved, 0)
        reset()
        persist.set_backend(self.backend)
        cls = self.register(counter_class(persist_key=lambda self: 1.5))
        live = cls("a")
        with self.assertLogs("modcore.persist", "ERROR") as logs:
            self.assertEqual(persist.capture()["m"].saved, 0)
        self.assertIn("str or int", logs.output[0])
        reset()
        persist.set_backend(self.backend)
        cls = self.register(counter_class(persist_key=lambda self: None))
        live = cls("a")
        with self.assertLogs("modcore.persist", "WARNING") as logs:
            self.assertEqual(persist.capture()["m"].saved, 0)
        self.assertIn("no stable identity", logs.output[0])
        self.assertIsNotNone(live)

    def test_restore_survives_bad_stored_data_and_a_failing_hook(self):
        def fail(self):
            raise RuntimeError("hook")
        cls = self.register(counter_class(on_restore=fail))
        self.backend("m")[persist.STORE_KEY] = {"v": 1, "classes": {"Counter": {"a": {"charges": 3}, "b": 5}}}
        live = cls("a")
        with self.assertLogs("modcore.persist", "ERROR") as logs:
            self.assertTrue(persist.restore(live))
        self.assertIn("on_restore failed", logs.output[0])
        self.assertEqual(live.charges, 3)
        self.assertFalse(persist.restore(cls("b")))
        self.backend("m")[persist.STORE_KEY] = "garbage"
        self.assertFalse(persist.restore(cls("a")))
        self.backend("m")[persist.STORE_KEY] = {"v": 7, "classes": {}}
        self.assertFalse(persist.restore(cls("a")))

    def test_restore_without_backend_is_a_no_op(self):
        cls = self.register(counter_class())
        persist.set_backend(None)
        self.assertFalse(persist.restore(cls("a")))
        self.assertEqual(persist.capture(), {})

    def test_unregistered_objects_are_an_error_only_when_asked_directly(self):
        with self.assertRaisesRegex(persist.PersistError, "not registered"):
            persist.state(object())
        self.assertFalse(persist.restore_if_registered(object()))


class UnloadTests(unittest.TestCase):
    def setUp(self):
        reset()
        self.addCleanup(reset)
        persist.set_backend(Backend())
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        sys.path.insert(0, self.temporary.name)
        self.addCleanup(sys.path.remove, self.temporary.name)
        self.addCleanup(sys.modules.pop, "persist_mod_a", None)

    def test_unloading_the_mod_drops_its_registrations(self):
        Path(self.temporary.name, "persist_mod_a.py").write_text(textwrap.dedent("""
            from modcore import persist

            class Parent:
                def __init__(self):
                    self.made = True

            @persist.register
            class Own(Parent):
                __persist__ = ("n",)
                def __init__(self):
                    super().__init__()
                def persist_key(self):
                    return 1

            @persist.register
            class Inherited(Parent):
                __persist__ = ("n",)
                def persist_key(self):
                    return 2
        """), encoding="utf-8")
        invalidate_caches()
        load_mod("a", "persist_mod_a")
        module = sys.modules["persist_mod_a"]
        self.assertEqual({entry.owner for entry in persist._entries.values()}, {"a"})
        self.assertIn("__init__", module.Inherited.__dict__)
        instance = module.Own()
        self.assertEqual(len(persist._entries[module.Own].instances), 1)
        unload_mod("a")
        self.assertEqual(persist._entries, {})
        self.assertNotIn("__init__", module.Inherited.__dict__)
        self.assertIs(module.Inherited.__init__, module.Parent.__init__)
        self.assertEqual(module.Own().made, True)
        self.assertEqual(persist.capture(), {})
        self.assertIsNotNone(instance)


# -- dcmod.persist: identity of weapons and items --------------------------------------------------

def _load_dcmod_persist():
    Item = type("InventItem", (), {})
    Weapon = type("Weapon", (), {})
    events = types.SimpleNamespace(**{name: types.SimpleNamespace(listen=lambda: (lambda fn: fn))
                                      for name in ("before_save", "save_loaded", "run_started")})
    game = types.SimpleNamespace(ME=None)
    stores = {}
    saves = types.SimpleNamespace(data=lambda mod_id: stores.setdefault(mod_id, {}))
    tool = types.ModuleType("stubs.tool")
    tool.Weapon, tool.InventItem = Weapon, Item
    pr = types.ModuleType("stubs.pr")
    pr.Game = game
    stubs = types.ModuleType("stubs")
    stubs.tool, stubs.pr = tool, pr
    package = types.ModuleType("dcmod_p")
    package.__path__ = []
    package.events, package.saves = events, saves
    patcher = mock.patch.dict(sys.modules, {"stubs": stubs, "stubs.tool": tool, "stubs.pr": pr, "dcmod_p": package})
    patcher.start()
    spec = importlib.util.spec_from_file_location("dcmod_p.persist", ROOT / "mods/dcmod/persist.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["dcmod_p.persist"] = module
    spec.loader.exec_module(module)
    return module, patcher, Item, Weapon, game, stores


class DeadCellsIdentityTests(unittest.TestCase):
    def setUp(self):
        reset()
        self.module, patcher, self.Item, self.Weapon, self.game, self.stores = _load_dcmod_persist()
        self.addCleanup(patcher.stop)
        self.addCleanup(reset)
        self.addCleanup(sys.modules.pop, "dcmod_p.persist", None)

    def item(self, permanent, alt=None, paired=None):
        return types.SimpleNamespace(permanentId=permanent, altItem=alt, pairedItem=paired)

    def in_run(self, run):
        self.game.ME = types.SimpleNamespace(data=types.SimpleNamespace(curRunId=run))

    def test_item_key_is_run_and_permanent_id(self):
        self.in_run(3)
        self.assertEqual(self.module.item_key(self.item(259)), "3:259")
        self.assertEqual(self.module.item_key(self.item(259), run=1), "1:259")

    def test_items_without_a_permanent_id_have_no_identity(self):
        self.in_run(3)
        self.assertIsNone(self.module.item_key(self.item(-1)))
        self.assertIsNone(self.module.item_key(self.item(None)))
        self.assertIsNone(self.module.item_key(None))
        self.game.ME = None
        self.assertIsNone(self.module.item_key(self.item(5)))

    def test_run_falls_back_to_the_loaded_save_outside_a_run(self):
        self.module._last_run = 4
        self.assertEqual(self.module.item_key(self.item(7)), "4:7")

    def test_weapons_and_items_get_default_identities_others_do_not(self):
        class Charged(self.Weapon):
            __persist__ = ("charges",)

        class Marked(self.Item):
            __persist__ = ("mark",)

        class Entity:
            __persist__ = ("mark",)
        persist.register(Charged, owner="m")
        persist.register(Marked, owner="m")
        with self.assertRaisesRegex(persist.PersistError, "persist_key"):
            persist.register(Entity, owner="m")

    def test_weapon_key_follows_its_item_and_is_pruned_by_inventory_contents(self):
        self.in_run(1)
        classes = {}

        class Charged(self.Weapon):
            __persist__ = ("charges",)

            def __init__(self, item):
                self.item = item
        classes["w"] = Charged
        persist.register(Charged, owner="m", name="Charged")
        persist.set_backend(self.module._store_for)
        kept, stale = self.item(10), self.item(11)
        weapon = Charged(kept)
        weapon.charges = 7
        self.assertEqual(persist.key(weapon), "1:10")
        store = self.stores.setdefault("m", {})
        store[persist.STORE_KEY] = {"v": 1, "classes": {"Charged": {"1:11": {"charges": 2}, "1:12": {"charges": 3}}}}
        inventory = types.SimpleNamespace(items=[kept, None, self.item(-1, alt=self.item(12))])
        user = types.SimpleNamespace(
            mainGame=types.SimpleNamespace(hero=types.SimpleNamespace(inventory=inventory)),
            mainGameData=types.SimpleNamespace(curRunId=1, inventory=types.SimpleNamespace(items=[kept])))
        persist.capture(user)
        table = store[persist.STORE_KEY]["classes"]["Charged"]
        self.assertEqual(table, {"1:10": {"charges": 7}, "1:12": {"charges": 3}})
        self.assertIsNotNone(stale)

    def test_no_run_in_the_save_prunes_everything_for_items(self):
        self.assertEqual(self.module._anchors(types.SimpleNamespace(mainGame=None, mainGameData=None)), [])
        self.assertIsNone(self.module._anchors(None))


if __name__ == "__main__":
    unittest.main()
