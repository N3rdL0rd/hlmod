"""heaps.cdb: field removal, nested-list operations, path-level merge/overlap rules, custom types, and
diff -> apply round trips (synthetic data and the real data.cdb when the Dead Cells pak is installed)."""

import copy
import importlib.util
import json
import logging
import random
import sys
import types
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mods"))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cdb = _load("heaps_cdb_ext_test", "mods/heaps/cdb.py")
REAL_PAK = Path.home() / ".local/share/Steam/steamapps/common/Dead Cells/res.pak"


def col(name, type_str, **extra):
    return {"name": name, "typeStr": type_str, **extra}


def sheet(name, columns, lines=(), **props):
    return {"name": name, "columns": columns, "lines": list(lines), "separators": [], "props": props}


CUSTOM = [{"name": "Cmd", "cases": [
    {"name": "Wait", "args": []},
    {"name": "Move", "args": [{"name": "dx", "typeStr": "3"}, {"name": "dy", "typeStr": "3"},
                              {"name": "mode", "typeStr": "5:Walk,Run", "opt": True}]},
    {"name": "Say", "args": [{"name": "text", "typeStr": "1"}]},
]}]


def strike(power, cool=None, **extra):
    out = {"power": [power], "props": {}, **extra}
    if cool is not None:
        out["coolDown"] = cool
    return out


def document():
    return cdb.CastleDB({"customTypes": copy.deepcopy(CUSTOM), "sheets": [
        sheet("item", [col("id", "0"), col("name", "1"), col("kind", "5:Melee,Ranged", opt=True),
                       col("flags", "10:Fire,Ice,Poison", opt=True), col("cmd", "9:Cmd", opt=True),
                       col("perks", "8", opt=True), col("note", "1", opt=True)],
              [{"id": "Sword", "name": "Sword", "kind": 0, "flags": 1, "note": "n1",
                "perks": [{"id": "Fast", "level": 1}, {"id": "Heavy", "level": 2, "tags": {"a": 1}}]},
               {"id": "Bow", "name": "Bow", "kind": 1, "note": "n2"}]),
        sheet("item@perks", [col("id", "0"), col("level", "3", opt=True), col("tags", "17", opt=True)], hide=True),
        sheet("item@perks@tags", [col("a", "3", opt=True), col("b", "3", opt=True)], hide=True, isProps=True),
        sheet("weapon", [col("item", "6:item"), col("strikeChain", "8"), col("mode", "5:A,B", opt=True)],
              [{"item": "Sword", "strikeChain": [strike(10, 0.5, fxId="fx1"), strike(20, 0.6), strike(30, 0.7)]},
               {"item": "Bow", "strikeChain": [strike(5)]}]),
        sheet("weapon@strikeChain", [col("power", "16"), col("props", "17"), col("coolDown", "4", opt=True),
                                     col("fxId", "1", opt=True)], hide=True),
        sheet("weapon@strikeChain@props", [col("count", "3", opt=True), col("name", "1", opt=True)], hide=True, isProps=True),
    ]})


def powers(db, key="Sword"):
    return [s["power"][0] for s in db["weapon"][key]["strikeChain"]]


class FieldRemovalTests(unittest.TestCase):
    def test_remove_field_by_path_and_errors(self):
        db = document()
        weapon = db["weapon"]
        weapon.remove_field("Sword", "strikeChain[0].fxId")
        self.assertNotIn("fxId", weapon["Sword"]["strikeChain"][0])
        weapon.remove_field("Sword", "strikeChain[0].fxId", missing_ok=True)
        with self.assertRaisesRegex(cdb.CdbError, r"no field 'fxId' to remove; has: power, props, coolDown"):
            weapon.remove_field("Sword", "strikeChain[0].fxId")
        with self.assertRaisesRegex(cdb.CdbError, "remove_field needs a path ending in a field"):
            weapon.remove_field("Sword", "strikeChain[0]")
        with self.assertRaisesRegex(cdb.CdbError, "it is the line's key"):
            db["item"].remove_field("Sword", "id")
        self.assertEqual(len(weapon["Sword"]["strikeChain"]), 3)

    def test_modify_marker_removes_and_converts_before_changing(self):
        db = document()
        db["item"].modify("Sword", {"note": {"$remove": True}, "name": "Blade"})
        self.assertNotIn("note", db["item"]["Sword"])
        self.assertEqual(db["item"]["Sword"]["name"], "Blade")
        db["item"].modify("Bow", note={"$remove": True})              # a field with a value; also fine when absent
        db["item"].modify("Bow", note={"$remove": True})
        with self.assertRaisesRegex(cdb.CdbError, "'Nope' is not a value of this enum"):
            db["item"].modify("Sword", {"name": "Changed", "kind": "Nope"})
        self.assertEqual(db["item"]["Sword"]["name"], "Blade")        # nothing applied

    def test_patch_document_removes_fields_and_diff_emits_it(self):
        base, changed = document(), document()
        del changed["item"]["Sword"]["note"]
        del changed["weapon"]["Sword"]["strikeChain"][0]["fxId"]
        patch = base.diff(changed)
        self.assertEqual(patch["item"]["modify"], {"Sword": {"note": {"$remove": True}}})
        self.assertEqual(patch["weapon"]["edit"], {"Sword": [{"op": "unset", "path": "strikeChain[0].fxId"}]})
        base.apply(json.loads(json.dumps(patch)))
        self.assertEqual(base.data, changed.data)

    def test_unset_op_in_document_fails_atomically(self):
        db = document()
        before = copy.deepcopy(db.data)
        patch = {"item": {"modify": {"Sword": {"name": "X"}}},
                 "weapon": {"edit": {"Sword": [{"op": "unset", "path": "strikeChain[0].fxId"},
                                               {"op": "unset", "path": "strikeChain[0].fxId"}]}}}
        with self.assertRaisesRegex(cdb.CdbError, r"edit #1 .*no field 'fxId' to remove"):
            db.apply(patch)
        self.assertEqual(db.data, before)                              # the item modify rolled back too

    def test_runtime_unset_helper(self):
        recorded = []
        saved = cdb.register
        cdb.register = lambda fn, **kw: recorded.append((fn, kw))
        try:
            cdb.unset("weapon", "Sword", "strikeChain[0].fxId", priority=3)
        finally:
            cdb.register = saved
        db = document()
        recorded[0][0](db)
        self.assertNotIn("fxId", db["weapon"]["Sword"]["strikeChain"][0])
        self.assertEqual(recorded[0][1]["priority"], 3)


class ListOperationTests(unittest.TestCase):
    def test_append_insert_remove_at(self):
        db = document()
        weapon = db["weapon"]
        weapon.append("Sword", "strikeChain", strike(40))
        weapon.insert("Sword", "strikeChain", 1, strike(15))
        weapon.insert("Sword", "strikeChain", -1, strike(35))           # before the last, like list.insert
        self.assertEqual(powers(db), [10, 15, 20, 30, 35, 40])
        self.assertEqual(weapon.remove_at("Sword", "strikeChain[1]")["power"], [15])
        weapon.remove_at("Sword", "strikeChain[-1]")
        self.assertEqual(powers(db), [10, 20, 30, 35])
        with self.assertRaisesRegex(cdb.CdbError, r"cannot insert at 9: the list has 4 items \(valid positions 0\.\.4\)"):
            weapon.insert("Sword", "strikeChain", 9, strike(1))
        with self.assertRaisesRegex(cdb.CdbError, "use remove_field for object fields"):
            weapon.remove_at("Sword", "strikeChain[0].power")
        with self.assertRaisesRegex(cdb.CdbError, "is a number, not a list|is an object, not a list"):
            weapon.append("Sword", "strikeChain[0].props", {})

    def test_append_creates_an_absent_list_column_only(self):
        db = document()
        db["item"].append("Bow", "perks", {"id": "New"})
        self.assertEqual(db["item"]["Bow"]["perks"], [{"id": "New"}])
        with self.assertRaisesRegex(cdb.CdbError, "no field 'nope'"):
            db["item"].append("Bow", "nope", {})

    def test_keyed_selection_and_merge(self):
        db = document()
        item = db["item"]
        self.assertEqual(item.get("Sword", "perks[id=Heavy].level"), 2)
        self.assertEqual(item.list_key("Sword", "perks"), "id")        # the sub-sheet's unique-id column
        item.set("Sword", "perks[id=Heavy].tags.b", 7)
        item.merge_list("Sword", "perks", [{"id": "Heavy", "level": 5, "tags": {"a": {"$remove": True}}},
                                           {"id": "Slow", "level": 1}])
        self.assertEqual(item["Sword"]["perks"], [{"id": "Fast", "level": 1},
                                                  {"id": "Heavy", "level": 5, "tags": {"b": 7}},
                                                  {"id": "Slow", "level": 1}])
        item.remove_at("Sword", "perks[id=Fast]")
        self.assertEqual([p["id"] for p in item["Sword"]["perks"]], ["Heavy", "Slow"])
        with self.assertRaisesRegex(cdb.CdbError, r"no list item with id='Zed'; has: Heavy, Slow"):
            item.get("Sword", "perks[id=Zed]")
        with self.assertRaisesRegex(cdb.CdbError, "needs a 'id' field"):
            item.merge_list("Sword", "perks", [{"level": 1}])
        before = copy.deepcopy(item["Sword"])
        with self.assertRaisesRegex(cdb.CdbError, "needs a 'id' field"):
            item.merge_list("Sword", "perks", [{"id": "Heavy", "level": 9}, {"level": 1}])
        self.assertEqual(item["Sword"], before)                         # all or nothing

    def test_merge_needs_a_key_for_unkeyed_lists_and_takes_an_explicit_one(self):
        db = document()
        weapon = db["weapon"]
        with self.assertRaisesRegex(cdb.CdbError, "no identifying column; pass key="):
            weapon.merge_list("Sword", "strikeChain", [{"coolDown": 1}])
        weapon.set("Sword", "strikeChain[1].fxId", "fx2")
        weapon.merge_list("Sword", "strikeChain", [{"fxId": "fx2", "coolDown": 9}], key="fxId")
        self.assertEqual(weapon.get("Sword", "strikeChain[1].coolDown"), 9)
        self.assertEqual(len(weapon["Sword"]["strikeChain"]), 3)

    def test_ambiguous_selector(self):
        db = document()
        db["item"]["Sword"]["perks"].append({"id": "Fast"})
        with self.assertRaisesRegex(cdb.CdbError, r"\[id=Fast\] is ambiguous"):
            db["item"].get("Sword", "perks[id=Fast]")

    def test_edit_operations_validate_their_shape(self):
        weapon = document()["weapon"]
        for bad, message in (({"op": "nope", "path": "x"}, "'op' one of"),
                             ({"op": "set", "path": "mode"}, r"set needs \['value'\]"),
                             ({"op": "unset", "path": "mode", "value": 1}, r"unset does not take \['value'\]"),
                             ({"op": "insert", "path": "strikeChain", "value": {}}, r"insert needs \['at'\]")):
            with self.assertRaisesRegex(cdb.CdbError, message):
                weapon.edit("Sword", [bad])

    def test_apply_document_with_every_list_operation(self):
        db = document()
        db.apply({"weapon": {"edit": {"Sword": [
            {"op": "set", "path": "strikeChain[1].power[0]", "value": 21},
            {"op": "append", "path": "strikeChain", "value": strike(40)},
            {"op": "insert", "path": "strikeChain", "at": 0, "value": strike(1)},
            {"op": "remove", "path": "strikeChain[1]"},
            {"op": "unset", "path": "strikeChain[1].coolDown"}]}}})
        self.assertEqual(powers(db), [1, 21, 30, 40])
        db.apply({"item": {"edit": {"Sword": [{"op": "merge", "path": "perks", "value": [{"id": "Fast", "level": 4}]}]}}})
        self.assertEqual(db["item"].get("Sword", "perks[0].level"), 4)
        with self.assertRaisesRegex(cdb.CdbError, "cannot edit unknown line 'Ghost'"):
            db.apply({"weapon": {"edit": {"Ghost": []}}})


def _random_mutation(db, rng):
    """Apply one random schema-valid change to a weapon's strike chain or an item field."""
    line = db["weapon"].lines[rng.randrange(len(db["weapon"].lines))]
    chain = line["strikeChain"]
    choice = rng.choice(["power", "cool", "unset-fx", "set-fx", "insert", "remove", "append", "props", "unset-props",
                         "item-note", "item-unset", "perk"])
    if choice == "power" and chain:
        rng.choice(chain)["power"] = [rng.randrange(100)]
    elif choice == "cool" and chain:
        rng.choice(chain)["coolDown"] = rng.choice([0.1, 0.5, 1])
    elif choice == "unset-fx" and chain:
        rng.choice(chain).pop("fxId", None)
    elif choice == "set-fx" and chain:
        rng.choice(chain)["fxId"] = rng.choice(["a", "b", "c"])
    elif choice == "insert":
        chain.insert(rng.randrange(len(chain) + 1), strike(rng.randrange(100), rng.choice([None, 0.3])))
    elif choice == "remove" and len(chain) > 1:
        chain.pop(rng.randrange(len(chain)))
    elif choice == "append":
        chain.append(strike(rng.randrange(100)))
    elif choice == "props" and chain:
        rng.choice(chain)["props"]["count"] = rng.randrange(5)
    elif choice == "unset-props" and chain:
        rng.choice(chain)["props"].pop("count", None)
    elif choice == "item-note":
        db["item"].lines[rng.randrange(2)]["note"] = rng.choice(["x", "y"])
    elif choice == "item-unset":
        db["item"].lines[rng.randrange(2)].pop("note", None)
    elif choice == "perk":
        perks = db["item"]["Sword"]["perks"]
        if perks and rng.random() < 0.5:
            perks.pop(rng.randrange(len(perks)))
        else:
            perks.insert(rng.randrange(len(perks) + 1), {"id": rng.choice(["P1", "P2", "P3"]), "level": rng.randrange(4)})


class RoundTripTests(unittest.TestCase):
    def test_diff_then_apply_reproduces_the_modified_document(self):
        rng = random.Random(1234)
        for trial in range(250):
            base = document()
            modified = cdb.CastleDB(copy.deepcopy(base.data))
            for _ in range(rng.randrange(1, 8)):
                _random_mutation(modified, rng)
            patch = json.loads(json.dumps(base.diff(modified)))       # must be plain JSON
            target = cdb.CastleDB(copy.deepcopy(base.data))
            target.apply(patch)
            self.assertEqual(target.data, modified.data, f"trial {trial}: {json.dumps(patch)}")

    def test_diff_prefers_in_place_edits_over_replacing_the_chain(self):
        base, modified = document(), document()
        modified["weapon"]["Sword"]["strikeChain"][1]["coolDown"] = 9
        modified["weapon"]["Sword"]["strikeChain"].insert(0, strike(1))
        patch = base.diff(modified)
        self.assertNotIn("modify", patch["weapon"])
        self.assertEqual(patch["weapon"]["edit"]["Sword"],
                         [{"op": "set", "path": "strikeChain[1].coolDown", "value": 9},
                          {"op": "insert", "path": "strikeChain", "at": 0, "value": strike(1)}])


class MergeAndOverlapTests(unittest.TestCase):
    def setUp(self):
        self.text = document().dumps().encode()
        cdb._cache.clear()

    def tearDown(self):
        cdb._patches.pop("t.cdb", None)

    def run_patches(self, *patches):
        def owner(name):
            return types.SimpleNamespace(owner=types.SimpleNamespace(id=name))

        cdb._patches["t.cdb"] = [(priority, n, fn, owner(name)) for n, (name, fn, priority) in enumerate(patches)]
        return json.loads(cdb.apply_patches("t.cdb", self.text))

    @staticmethod
    def chain(result):
        return result["sheets"][3]["lines"][0]["strikeChain"]

    def test_different_strikes_merge_silently(self):
        a = lambda db: db["weapon"].set("Sword", "strikeChain[0].power[0]", 11)
        b = lambda db: db["weapon"].set("Sword", "strikeChain[2].power[0]", 33)
        c = lambda db: db["weapon"].append("Sword", "strikeChain", strike(99))
        d = lambda db: db["weapon"].remove_field("Sword", "strikeChain[0].fxId")
        with self.assertNoLogs("heaps.cdb", "WARNING"):
            result = self.run_patches(("a", a, 0), ("b", b, 0), ("c", c, 0), ("d", d, 0))
        self.assertEqual([s["power"][0] for s in self.chain(result)], [11, 20, 33, 99])
        self.assertNotIn("fxId", self.chain(result)[0])

    def test_same_path_warns_with_the_path_and_later_wins(self):
        a = lambda db: db["weapon"].set("Sword", "strikeChain[1].coolDown", 1)
        b = lambda db: db["weapon"].set("Sword", "strikeChain[1].coolDown", 2)
        with self.assertLogs("heaps.cdb", "WARNING") as logs:
            result = self.run_patches(("mod_a", a, 0), ("mod_b", b, 0))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("mod_a and mod_b", logs.output[0])
        self.assertIn("'Sword' at strikeChain[1].coolDown", logs.output[0])
        self.assertEqual(self.chain(result)[1]["coolDown"], 2)

    def test_replacing_a_container_overlaps_edits_inside_it(self):
        a = lambda db: db["weapon"].set("Sword", "strikeChain[0].power[0]", 11)
        b = lambda db: db["weapon"].set("Sword", "strikeChain[0]", strike(77))
        with self.assertLogs("heaps.cdb", "WARNING") as logs:
            self.run_patches(("mod_a", a, 0), ("mod_b", b, 0))
        self.assertIn("strikeChain[0]", logs.output[0])

    def test_insert_before_shifts_later_strikes_and_warns(self):
        a = lambda db: db["weapon"].set("Sword", "strikeChain[2].power[0]", 33)
        b = lambda db: db["weapon"].insert("Sword", "strikeChain", 0, strike(1))
        with self.assertLogs("heaps.cdb", "WARNING"):
            self.run_patches(("mod_a", a, 0), ("mod_b", b, 0))

    def test_register_runs_higher_priority_first_so_the_lower_one_wins(self):
        fake = types.ModuleType("heaps")
        fake.__path__ = []
        fake.invalidate_cache = lambda: None
        fake.transform = lambda target, fn: types.SimpleNamespace(close=lambda: None)
        with mock.patch.dict(sys.modules, {"heaps": fake}):
            module = _load("heaps.cdb", "mods/heaps/cdb.py")
            low = module.register(lambda db: db["item"].modify("Sword", name="low"), target="p.cdb", priority=0)
            module.register(lambda db: db["item"].modify("Sword", name="high"), target="p.cdb", priority=10)
            module.register(lambda db: db["item"].modify("Sword", name="low2"), target="p.cdb", priority=0)
            self.assertEqual([entry[0] for entry in module._patches["p.cdb"]], [10, 0, 0])
            data = module.CastleDB(copy.deepcopy(document().data)).dumps().encode()
            result = json.loads(module.apply_patches("p.cdb", data))
            self.assertEqual(result["sheets"][0]["lines"][0]["name"], "low2")   # runs last: wins
            low.close()
            module._cache.clear()
            result = json.loads(module.apply_patches("p.cdb", data))
            self.assertEqual(result["sheets"][0]["lines"][0]["name"], "low2")

    def test_same_key_keyed_merges_overlap_but_different_keys_do_not(self):
        a = lambda db: db["item"].merge_list("Sword", "perks", [{"id": "Fast", "level": 5}])
        b = lambda db: db["item"].merge_list("Sword", "perks", [{"id": "Heavy", "level": 7}])
        with self.assertNoLogs("heaps.cdb", "WARNING"):
            result = self.run_patches(("mod_a", a, 0), ("mod_b", b, 0))
        self.assertEqual([p["level"] for p in result["sheets"][0]["lines"][0]["perks"]], [5, 7])
        cdb._cache.clear()
        c = lambda db: db["item"].merge_list("Sword", "perks", [{"id": "Fast", "level": 6}])
        with self.assertLogs("heaps.cdb", "WARNING"):
            self.run_patches(("mod_a", a, 0), ("mod_c", c, 0))


class CustomTypeTests(unittest.TestCase):
    def problems(self, db):
        return [str(p) for p in db.validate()]

    def test_valid_values_and_both_forms(self):
        db = document()
        self.assertEqual(self.problems(db), [])
        item = db["item"]
        for value in ("Wait", ["Move", 1, 2], ["Move", 1, 2, 1], ["Move", 1, 2, None], ["Say", "hi"], None):
            item["Sword"]["cmd"] = value
            self.assertEqual(self.problems(db), [], value)

    def test_precise_errors_for_constructors_arguments_and_types(self):
        db = document()
        item = db["item"]
        cases = {
            "Wiat": r"'Wiat' is not a constructor of custom type 'Cmd'; did you mean 'Wait'\?; constructors: Wait\(\), Move\(dx: 3, dy: 3, mode: 5:Walk,Run\?\), Say\(text: 1\)",
            ("Move", 1): r"cmd\[2\].*needs argument 2 'dy' \(type 3\); got nothing",
            ("Move", 1, None): r"needs argument 2 'dy' \(type 3\); got null",
            ("Move", 1, 2, 3, 4): r"takes 3 argument\(s\) but 4 were given",
            ("Move", 1, "x"): r"cmd\[2\].*'x' is a string; column type 3 expects an integer",
            ("Move", 1, 2, 5): r"cmd\[3\].*5 is not a valid enum index",
            ("Say", 5): r"column type 1 expects a string",
            ("Wait", 1): r"takes 0 argument\(s\) but 1 were given",
            ("Say",): r"needs argument 1 'text'",
            5: r"5 is a number; custom type 'Cmd' expects a constructor name or \[name, args...\]",
            (): r"is a list; custom type 'Cmd' expects",
        }
        for value, message in cases.items():
            item["Sword"]["cmd"] = list(value) if isinstance(value, tuple) else value
            problems = self.problems(db)
            self.assertEqual(len(problems), 1, (value, problems))
            self.assertRegex(problems[0], message)

    def test_legacy_constructor_index_is_accepted(self):
        db = document()
        db["item"]["Sword"]["cmd"] = [2, "hi"]
        self.assertEqual(self.problems(db), [])

    def test_set_converts_tuples_enum_names_and_flag_names(self):
        db = document()
        item = db["item"]
        item.set("Sword", "cmd", ("Move", 3, 4, "Run"))
        self.assertEqual(item["Sword"]["cmd"], ["Move", 3, 4, 1])
        item.set("Sword", "cmd", ("Say", "hello"))
        item.set("Sword", "cmd", "Wait")
        self.assertEqual(item["Sword"]["cmd"], "Wait")
        item.set("Sword", "kind", "Ranged")
        item.set("Sword", "flags", ["Fire", "Poison"])
        item.set("Sword", "flags", "Ice")
        self.assertEqual((item["Sword"]["kind"], item["Sword"]["flags"]), (1, 2))
        item.set("Sword", "flags", ["Fire", "Poison"])
        self.assertEqual(item["Sword"]["flags"], 5)
        self.assertEqual(item.get("Sword", "kind", decode=True), "Ranged")
        self.assertEqual(item.get("Sword", "flags", decode=True), ["Fire", "Poison"])
        item.set("Sword", "cmd", ("Move", 3, 4, "Run"))
        self.assertEqual(item.get("Sword", "cmd", decode=True), ("Move", 3, 4, "Run"))
        self.assertEqual(item.get("Sword", "cmd"), ["Move", 3, 4, 1])
        self.assertEqual(self.problems(db), [])
        db["weapon"].modify("Sword", mode="B")                         # modify converts too
        self.assertEqual(db["weapon"]["Sword"]["mode"], 1)

    def test_set_rejects_bad_values_without_changing_anything(self):
        db = document()
        item = db["item"]
        item.set("Sword", "cmd", "Wait")
        for value, message in ((("Move", 1), "needs argument 2 'dy'"), (("Move", 1, 2, "Jog"), "'Jog' is not a value of this enum"),
                               (("Nope",), "'Nope' is not a constructor of custom type 'Cmd'"),
                               (("Say", 3), "column type 1 expects a string")):
            with self.assertRaisesRegex(cdb.CdbError, message):
                item.set("Sword", "cmd", value)
        with self.assertRaisesRegex(cdb.CdbError, r"'Zap' is not a flag of this column \(Fire, Ice, Poison\)"):
            item.set("Sword", "flags", ["Fire", "Zap"])
        with self.assertRaisesRegex(cdb.CdbError, "is not a valid enum index"):
            item.set("Sword", "kind", 7)
        with self.assertRaisesRegex(cdb.CdbError, "sets flag bits beyond the 3"):
            item.set("Sword", "flags", 8)
        self.assertEqual(item["Sword"]["cmd"], "Wait")
        self.assertEqual(db.coerce("9:Cmd", ("Move", 1, 2)), ["Move", 1, 2])
        with self.assertRaisesRegex(cdb.CdbError, "^value: "):
            db.coerce("9:Cmd", ("Move",))

    def test_unknown_types_pass_through_with_a_single_note(self):
        db = document()
        db["item"].columns.append(col("weird", "9:Missing", opt=True))
        db["item"].columns.append(col("odd", "42:x", opt=True))
        db["item"]["Sword"].update(weird=["A", 1], odd={"anything": 1})
        cdb._noted.clear()
        with self.assertLogs("heaps.cdb", "INFO") as logs:
            self.assertEqual(self.problems(db), [])
            self.assertEqual(self.problems(db), [])
        messages = [m for m in logs.output if "passed through" in m]
        self.assertEqual(len(messages), 2)
        self.assertTrue(any("custom type 'Missing'" in m for m in messages))
        self.assertTrue(any("'42:x'" in m for m in messages))
        db["item"].set("Sword", "weird", ("A", 2))                      # undeclared type: tuple still becomes a list
        self.assertEqual(db["item"]["Sword"]["weird"], ["A", 2])

    def test_tilepos_vector_and_flags_checks(self):
        db = cdb.CastleDB({"sheets": [sheet("t", [col("id", "0"), col("icon", "14", opt=True), col("size", "18", opt=True),
                                                  col("img", "7", opt=True)],
                                            [{"id": "a", "icon": {"file": "f.png", "size": 24, "x": 1, "y": 2},
                                              "size": {"x": 1.5, "y": 2}, "img": "abc"}])]})
        self.assertEqual([str(p) for p in db.validate()], [])
        line = db["t"]["a"]
        line["icon"] = {"file": "f.png", "size": "24", "z": 1}
        line["size"] = {"x": 1}
        line["img"] = 5
        problems = [str(p) for p in db.validate()]
        self.assertEqual(len(problems), 6, problems)


@unittest.skipUnless(REAL_PAK.exists(), "Dead Cells res.pak not installed")
class RealDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pak = _load("heaps_pak_ext_test", "mods/heaps/pak.py")
        with pak.PakFile.open(REAL_PAK) as source:
            cls.raw = source.read("data.cdb")
        cls.baseline = set(cdb.CastleDB.loads(cls.raw).validate())

    def fresh(self):
        return cdb.CastleDB.loads(self.raw)

    def assert_clean(self, db):
        self.assertEqual(db.new_problems(self.baseline), [])

    def round_trip(self, modified):
        base = self.fresh()
        patch = json.loads(json.dumps(base.diff(modified)))
        base.apply(patch)
        self.assertEqual(base.data, modified.data)
        return patch

    def test_the_game_uses_no_custom_types_and_validates_as_before(self):
        db = self.fresh()
        self.assertEqual(db.custom_types(), {})
        self.assertEqual(len(self.baseline), 116)      # the 114 stale-column problems + 2 rooms with a stale flag bit

    def test_removing_a_field_from_20_rows(self):
        modified = self.fresh()
        keys = [line["id"] for line in modified["item"] if "tier2" in line][:20]
        self.assertEqual(len(keys), 20)
        for key in keys:
            modified["item"].remove_field(key, "tier2")
        patch = self.round_trip(modified)
        self.assertEqual({key: fields for key, fields in patch["item"]["modify"].items()},
                         {key: {"tier2": {"$remove": True}} for key in keys})
        self.assert_clean(modified)

    def test_editing_one_strike_of_10_weapons_with_list_operations(self):
        db = self.fresh()
        original = self.fresh()
        keys = [line["item"] for line in db["weapon"] if len(line["strikeChain"]) >= 2][:10]
        self.assertEqual(len(keys), 10)
        for key in keys:
            db["weapon"].set(key, "strikeChain[1].coolDown", 0.123)
            db["weapon"].remove_field(key, "strikeChain[1].fxId", missing_ok=True)
        patch = self.round_trip(db)
        self.assertEqual(sorted(patch["weapon"]["edit"]), sorted(keys))
        self.assertNotIn("modify", patch["weapon"])
        for key in keys:                                               # no other strike was touched
            for index, strike_ in enumerate(db["weapon"][key]["strikeChain"]):
                if index != 1:
                    self.assertEqual(strike_, original["weapon"][key]["strikeChain"][index])
        self.assert_clean(db)

    def test_list_operations_on_real_chains_round_trip_and_validate(self):
        db = self.fresh()
        keys = [line["item"] for line in db["weapon"] if len(line["strikeChain"]) >= 2][:10]
        for number, key in enumerate(keys):
            chain = db["weapon"][key]["strikeChain"]
            db["weapon"].append(key, "strikeChain", copy.deepcopy(chain[0]))
            db["weapon"].insert(key, "strikeChain", 1, copy.deepcopy(chain[-1]))
            db["weapon"].remove_at(key, "strikeChain[0]" if number % 2 else "strikeChain[-1]")
        patch = self.round_trip(db)
        self.assertTrue(all(op["op"] in ("append", "insert", "remove", "set", "unset")
                            for steps in patch["weapon"]["edit"].values() for op in steps))
        self.assert_clean(db)

    def test_random_edits_across_real_weapons_round_trip(self):
        rng = random.Random(7)
        db = self.fresh()
        weapons = db["weapon"]
        for _ in range(60):
            line = weapons.lines[rng.randrange(len(weapons.lines))]
            chain = line["strikeChain"]
            action = rng.choice(["cool", "insert", "remove", "unset"])
            if action == "cool" and chain:
                rng.choice(chain)["coolDown"] = rng.choice([0.25, 1, 2])
            elif action == "insert" and chain:
                chain.insert(rng.randrange(len(chain) + 1), copy.deepcopy(rng.choice(chain)))
            elif action == "remove" and len(chain) > 1:
                chain.pop(rng.randrange(len(chain)))
            elif action == "unset" and chain:
                rng.choice(chain).pop("animSpd", None)
        self.round_trip(db)
        self.assert_clean(db)

    def test_applying_the_patch_through_the_runtime_path_matches(self):
        modified = self.fresh()
        modified["weapon"].set("Rapier", "strikeChain[0].coolDown", 0.321)
        modified["item"].remove_field("Rapier", "tier2", missing_ok=True)
        patch = self.fresh().diff(modified)
        cdb._cache.clear()
        cdb._patches["real.cdb"] = [(0, 1, lambda db: db.apply(patch), types.SimpleNamespace(owner=types.SimpleNamespace(id="m")))]
        try:
            with self.assertNoLogs("heaps.cdb", "WARNING"):
                result = cdb.apply_patches("real.cdb", self.raw)
        finally:
            cdb._patches.pop("real.cdb", None)
        self.assertEqual(json.loads(result), modified.data)


if __name__ == "__main__":
    unittest.main()
