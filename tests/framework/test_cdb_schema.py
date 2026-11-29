"""heaps.cdb schema changes: add/remove/rename/retype columns, add/remove sheets, props, the patch-document
ops for them, diff -> apply round trips (random small schemas and the real data.cdb when the Dead Cells pak is
installed) and the runtime's overlap warnings."""

import copy
import json
import random
import types
import unittest

from test_cdb_extensions import REAL_PAK, _load, cdb, col, document, sheet


def in_order_of(work, changed):
    """`work`'s data with the sheets in `changed`'s order (a patch does not carry sheet order)."""
    names = [raw["name"] for raw in changed.data["sheets"]]
    work.data["sheets"].sort(key=lambda raw: names.index(raw["name"]) if raw["name"] in names else len(names))
    return work.data


def roundtrip(base, changed):
    """diff -> JSON -> apply onto a copy of `base`; returns (patch, result data)."""
    patch = json.loads(json.dumps(base.diff(changed)))
    work = cdb.CastleDB(copy.deepcopy(base.data))
    work.apply(patch)
    return patch, in_order_of(work, changed)


class AddColumnTests(unittest.TestCase):
    def test_adds_an_optional_column_with_a_default_for_every_line(self):
        db = document()
        self.assertTrue(db["item"].add_column("rarity", "3", default=2))
        column = db["item"].column("rarity")
        self.assertEqual(column, {"name": "rarity", "typeStr": "3", "opt": True})
        self.assertEqual([line["rarity"] for line in db["item"]], [2, 2])
        self.assertEqual(db.validate(), [])
        self.assertEqual(json.loads(db.dumps()), db.data)           # the file stays plain JSON

    def test_without_a_default_lines_stay_untouched_and_non_optional_is_possible(self):
        db = document()
        db["item"].add_column("power", "4", opt=False, at=1)
        self.assertEqual([c["name"] for c in db["item"].columns][:3], ["id", "power", "name"])
        self.assertNotIn("opt", db["item"].column("power"))
        self.assertTrue(all("power" not in line for line in db["item"]))

    def test_default_reaches_every_item_of_a_sub_sheet(self):
        db = document()
        db["weapon@strikeChain"].add_column("scale", "4", default=1.5)
        self.assertEqual([s["scale"] for line in db["weapon"] for s in line["strikeChain"]], [1.5] * 4)

    def test_enum_and_flags_defaults_take_names(self):
        db = document()
        db["item"].add_column("grade", "5:Low,High", default="High")
        db["item"].add_column("tags", "10:A,B", default=["B"])
        self.assertEqual((db["item"]["Sword"]["grade"], db["item"]["Sword"]["tags"]), (1, 2))

    def test_list_column_creates_its_sub_sheet(self):
        db = document()
        db["item"].add_column("drops", "8", sub={"columns": [{"name": "id", "type": "1"}, {"name": "n", "type": "3"}]},
                              default=[{"id": "gold", "n": 3}])
        sub = db["item@drops"]
        self.assertEqual([c["name"] for c in sub.columns], ["id", "n"])
        self.assertEqual(sub.data["props"], {"separatorTitles": [], "hide": True})
        self.assertEqual(db["item"]["Bow"]["drops"], [{"id": "gold", "n": 3}])
        self.assertEqual(db.validate(), [])
        db["item"].add_column("extra", "17", sub={"columns": [{"name": "a", "type": "3"}]})
        self.assertTrue(db["item@extra"].data["props"]["isProps"])

    def test_same_definition_is_a_no_op_and_a_different_one_conflicts(self):
        db = document()
        db["item"].add_column("rarity", "3", default=1)
        before = copy.deepcopy(db.data)
        self.assertFalse(db["item"].add_column("rarity", "3", default=9))
        self.assertEqual(db.data, before)
        with self.assertRaisesRegex(cdb.CdbError, r"item\.rarity already exists as type 3 \(int, optional\); it cannot be added as type 4"):
            db["item"].add_column("rarity", "4")
        self.assertFalse(db["item"].add_column("rarity", "4", conflict="keep"))
        self.assertEqual(db["item"].column("rarity")["typeStr"], "3")
        self.assertIn("the earlier definition stays", db._events[-1][1])

    def test_invalid_columns_are_refused_and_change_nothing(self):
        db = document()
        before = copy.deepcopy(db.data)
        for args, kwargs, message in [
            (("bad name", "3"), {}, "must start with a letter"),
            (("a", "99"), {}, "unknown column type '99'"),
            (("a", "5"), {}, "needs distinct names"),
            (("a", "5:X,X"), {}, "needs distinct names"),
            (("a", "6:nowhere"), {}, "refers to sheet 'nowhere', which does not exist"),
            (("a", "9:Nope"), {}, "custom type 'Nope' is not declared"),
            (("id2", "0"), {}, "unique-id column cannot be added to a sheet that has 2 lines"),
            (("a", "3"), {"default": "text"}, "default 'text'"),
            (("a", "5:A,B"), {"default": "C"}, "'C' is not a value of this enum"),
            (("a", "3"), {"at": 99}, "position 0..7"),
            (("group", "3"), {}, None),
            (("name", "3"), {}, "already exists"),
            (("a", "3"), {"sub": {"columns": []}}, "only applies to list"),
        ]:
            if message is None:
                db["item"].data.setdefault("props", {})["hasGroup"] = True
                before = copy.deepcopy(db.data)
                message = "built-in field"
            with self.assertRaisesRegex(cdb.CdbError, message):
                db["item"].add_column(*args, **kwargs)
            self.assertEqual(db.data, before, (args, kwargs))

    def test_failed_default_on_a_list_column_leaves_no_sub_sheet_behind(self):
        db = document()
        before = copy.deepcopy(db.data)
        with self.assertRaises(cdb.CdbError):
            db["item"].add_column("drops", "8", sub={"columns": [{"name": "n", "type": "3"}]}, default=[{"n": "x"}])
        self.assertEqual(db.data, before)

    def test_a_column_can_refer_to_a_sheet_and_to_sub_sheets(self):
        db = document()
        db["item"].add_column("twin", "6:item")
        db["weapon"].add_column("perk", "6:item@perks", default="")
        self.assertEqual(db.validate(), [])

    def test_the_game_reader_view_ignores_unknown_columns(self):
        """Another reader of the JSON (here: only the columns it knows) sees the same lines plus an ignorable field."""
        db = document()
        db["item"].add_column("rarity", "3", default=2)
        known = {c["name"] for c in document()["item"].columns}
        stripped = [{k: v for k, v in line.items() if k in known} for line in db["item"]]
        self.assertEqual(stripped, document()["item"].lines)


class SetOnMissingColumnTests(unittest.TestCase):
    def test_set_names_add_column_and_changes_nothing(self):
        db = document()
        before = copy.deepcopy(db.data)
        with self.assertRaisesRegex(cdb.CdbError, r"no column 'rarity'.*add it with add_column\('rarity', <type>\) or pass create=True"):
            db["item"].set("Sword", "rarity", 3)
        with self.assertRaisesRegex(cdb.CdbError, "no column 'rarity'.*add_column"):
            db["weapon"].set("Sword", "strikeChain[0].rarity", 3)
        self.assertEqual(db.data, before)

    def test_create_adds_the_column_by_inferred_or_given_type(self):
        db = document()
        db["item"].set("Sword", "rarity", 3, create=True)
        self.assertEqual(db["item"].column("rarity"), {"name": "rarity", "typeStr": "3", "opt": True})
        self.assertEqual(db["item"]["Sword"]["rarity"], 3)
        self.assertNotIn("rarity", db["item"]["Bow"])
        db["item"].set("Sword", "weight", 2, create=True, type="4")
        self.assertEqual(db["item"].column("weight")["typeStr"], "4")
        db["weapon"].set("Sword", "strikeChain[1].scale", 1.5, create=True)
        self.assertEqual(db["weapon@strikeChain"].column("scale")["typeStr"], "4")
        self.assertEqual(db["weapon"]["Sword"]["strikeChain"][1]["scale"], 1.5)
        self.assertEqual(db.validate(), [])

    def test_create_without_a_derivable_type_or_with_a_bad_value_changes_nothing(self):
        db = document()
        before = copy.deepcopy(db.data)
        with self.assertRaisesRegex(cdb.CdbError, "cannot infer the column type of a list; pass type="):
            db["item"].set("Sword", "bag", [1], create=True)
        with self.assertRaisesRegex(cdb.CdbError, "'Nope' is not a value of this enum"):
            db["item"].set("Sword", "grade", "Nope", create=True, type="5:A,B")
        self.assertEqual(db.data, before)

    def test_edit_ops_create_and_roll_back_with_the_failing_step(self):
        db = document()
        before = copy.deepcopy(db.data)
        steps = [{"op": "set", "path": "rarity", "value": 3, "create": True},
                 {"op": "set", "path": "ghost", "value": 1}]
        with self.assertRaisesRegex(cdb.CdbError, r"edit #1 .*no column 'ghost'"):
            db["item"].edit("Sword", steps)
        self.assertEqual(db.data, before)
        db.apply({"item": {"edit": {"Sword": steps[:1]}}})
        self.assertEqual(db["item"]["Sword"]["rarity"], 3)
        with self.assertRaisesRegex(cdb.CdbError, "does not take"):
            db["item"].edit("Sword", [{"op": "unset", "path": "note", "create": True}])


class RemoveRenameRetypeTests(unittest.TestCase):
    def test_remove_column_drops_values_and_sub_sheets(self):
        db = document()
        self.assertTrue(db["item"].remove_column("note"))
        self.assertTrue(all("note" not in line for line in db["item"]))
        self.assertFalse(db["item"].remove_column("note", missing_ok=True))
        with self.assertRaisesRegex(cdb.CdbError, r"no column 'nam'; did you mean 'name'.*columns: id, name"):
            db["item"].remove_column("nam")
        db["item"].remove_column("perks")
        self.assertNotIn("item@perks", db)
        self.assertNotIn("item@perks@tags", db)
        self.assertTrue(all("perks" not in line for line in db["item"]))
        self.assertEqual(db.validate(), [])

    def test_remove_is_refused_while_referenced_unless_forced(self):
        db = document()
        before = copy.deepcopy(db.data)
        with self.assertRaisesRegex(cdb.CdbError, r"item\.id cannot be removed: referenced by weapon\.item"):
            db["item"].remove_column("id")
        self.assertEqual(db.data, before)
        db["weapon"].add_column("perk", "6:item@perks")
        with self.assertRaisesRegex(cdb.CdbError, r"item\.perks cannot be removed: referenced by weapon\.perk"):
            db["item"].remove_column("perks")
        db["item"].remove_column("perks", force=True)
        self.assertNotIn("item@perks", db)

    def test_rename_rewrites_lines_sub_sheets_and_props(self):
        db = document()
        db["item"].data["props"]["displayColumn"] = "note"
        db["weapon"].add_column("perk", "6:item@perks")
        db["item"].rename_column("note", "memo")
        self.assertEqual(list(db["item"]["Sword"]), ["id", "name", "kind", "flags", "memo", "perks"])
        self.assertEqual(db["item"].data["props"]["displayColumn"], "memo")
        db["item"].rename_column("perks", "skills")
        self.assertEqual([s.name for s in db.sheets if s.name.startswith("item@")], ["item@skills", "item@skills@tags"])
        self.assertEqual(db["weapon"].column("perk")["typeStr"], "6:item@skills")
        self.assertEqual(db["item"]["Sword"]["skills"][0]["id"], "Fast")
        self.assertEqual(db.validate(), [])
        with self.assertRaisesRegex(cdb.CdbError, "that column already exists"):
            db["item"].rename_column("memo", "name")
        with self.assertRaisesRegex(cdb.CdbError, "no column 'zzz'"):
            db["item"].rename_column("zzz", "a")

    def test_rename_in_a_sub_sheet_rewrites_nested_items(self):
        db = document()
        db["weapon@strikeChain"].rename_column("fxId", "fx")
        self.assertEqual(db["weapon"]["Sword"]["strikeChain"][0]["fx"], "fx1")
        self.assertEqual(db.validate(), [])

    def test_retype_lossless_conversions(self):
        db = document()
        item = db["item"]
        self.assertTrue(item.retype_column("note", "13"))                       # string -> file
        item.retype_column("note", "1")
        item.retype_column("kind", "1")                                         # enum -> its names
        self.assertEqual([line.get("kind") for line in item], ["Melee", "Ranged"])
        item.retype_column("kind", "5:Ranged,Melee,Magic")                       # names -> enum
        self.assertEqual([line.get("kind") for line in item], [1, 0])
        item.retype_column("kind", "5:Magic,Melee,Ranged")                       # reorder keeps names
        self.assertEqual([line.get("kind") for line in item], [1, 2])
        item.retype_column("flags", "10:Poison,Fire,Ice,Wind")                   # flags remapped by name
        self.assertEqual(item["Sword"]["flags"], 2)
        db["weapon@strikeChain"].retype_column("coolDown", "1")                  # float -> string
        self.assertEqual(db["weapon"]["Sword"]["strikeChain"][0]["coolDown"], "0.5")
        self.assertFalse(item.retype_column("kind", "5:Magic,Melee,Ranged"))
        self.assertEqual(db.validate(), [])

    def test_retype_refuses_what_would_lose_data_and_changes_nothing(self):
        db = document()
        before = copy.deepcopy(db.data)
        for call, message in [
            (lambda: db["item"].retype_column("kind", "5:Melee"), r"no lossless conversion.*'Ranged' does not exist in the new type"),
            (lambda: db["item"].retype_column("flags", "10:Ice,Poison"), r"'Fire' does not exist"),
            (lambda: db["item"].retype_column("name", "3"), r"no lossless conversion from type 1 \(string\) to type 3"),
            (lambda: db["item"].retype_column("note", "5:n1,x"), r"'n2' is not one of n1, x"),
            (lambda: db["weapon@strikeChain"].retype_column("coolDown", "3"), r"0.5 is not a whole number"),
            (lambda: db["item"].retype_column("perks", "1"), r"list or properties column cannot change type"),
            (lambda: db["item"].retype_column("id", "1", convert="nonsense"), r"convert is 'auto', 'drop'"),
            (lambda: db["item"].retype_column("name", "0", convert={"map": {}}), r"convert has no entry for 'Sword'"),
            (lambda: db["item"].retype_column("kind", "1", convert={"map": {"0": "melee"}}), r"no entry for 1"),
        ]:
            with self.assertRaisesRegex(cdb.CdbError, message):
                call()
            self.assertEqual(db.data, before)

    def test_explicit_rules_map_drop_and_function(self):
        db = document()
        db["item"].retype_column("kind", "1", convert={"map": {"0": "melee"}, "default": "other"})
        self.assertEqual([line["kind"] for line in db["item"]], ["melee", "other"])
        db["item"].retype_column("note", "3", convert={"map": {"n1": 1, "n2": 2}})
        self.assertEqual([line["note"] for line in db["item"]], [1, 2])
        db["item"].retype_column("name", "3", convert=lambda v: len(v))
        self.assertEqual([line["name"] for line in db["item"]], [5, 3])
        db["item"].retype_column("flags", "2", convert="drop")
        self.assertTrue(all("flags" not in line for line in db["item"]))
        self.assertEqual(db.validate(), [])

    def test_unique_id_columns_need_distinct_values_and_opt_changes_check_nulls(self):
        db = document()
        db["item"]["Bow"]["name"] = "Sword"
        with self.assertRaisesRegex(cdb.CdbError, "unique-id column needs non-empty values"):
            db["item"].retype_column("name", "0")
        db["item"]["Bow"]["name"] = "Bow"
        db["item"].retype_column("name", "0")
        strike = db["weapon"]["Sword"]["strikeChain"][0]
        strike["coolDown"] = None
        with self.assertRaisesRegex(cdb.CdbError, "1 lines hold null"):
            db["weapon@strikeChain"].retype_column("coolDown", opt=False)

    def test_attributes_and_move_and_props(self):
        db = document()
        db["item"].retype_column("name", display=2)
        self.assertEqual(db["item"].column("name")["display"], 2)
        db["item"].retype_column("name", display={"$remove": True})
        self.assertNotIn("display", db["item"].column("name"))
        db["item"].move_column("note", 0)
        self.assertEqual(db["item"].columns[0]["name"], "note")
        with self.assertRaisesRegex(cdb.CdbError, "position 0..6"):
            db["item"].move_column("note", 9)
        db["item"].edit_props({"displayColumn": "name", "hasGroup": True})
        self.assertEqual(db["item"].data["props"], {"displayColumn": "name", "hasGroup": True})
        db["item"].edit_props({"displayColumn": {"$remove": True}})
        for bad, message in [({"displayColumn": "nope"}, "is not a column"), ({"hide": 1}, "must be true or false"),
                             ({"separatorTitles": [1]}, "list of strings")]:
            with self.assertRaisesRegex(cdb.CdbError, message):
                db["item"].edit_props(bad)
        self.assertEqual(db["item"].data["props"], {"hasGroup": True})
        db["item"].set_separators([0, 1])
        with self.assertRaisesRegex(cdb.CdbError, "ascending line positions 0..2"):
            db["item"].set_separators([0, 5])


class SheetTests(unittest.TestCase):
    def test_add_sheet_with_columns_sub_sheets_and_lines(self):
        db = document()
        sheet_ = db.add_sheet("quest", [
            {"name": "id", "type": "0", "opt": False}, {"name": "reward", "type": "6:item"},
            {"name": "steps", "type": "8", "sub": {"columns": [{"name": "text", "type": "1"}]}}],
            lines=[{"id": "q1", "reward": "Sword", "steps": [{"text": "go"}]}], props={"displayColumn": "id"})
        self.assertEqual(db.sheets[-2].name, "quest")
        self.assertEqual(db.sheets[-1].name, "quest@steps")
        self.assertEqual(sheet_.ids(), ["q1"])
        self.assertEqual(db.validate(), [])

    def test_add_sheet_rejects_bad_input_and_changes_nothing(self):
        db = document()
        before = copy.deepcopy(db.data)
        for call, message in [
            (lambda: db.add_sheet("a@b", []), "sub-sheet is created by the list"),
            (lambda: db.add_sheet("bad name", []), "must start with a letter"),
            (lambda: db.add_sheet("q", [{"name": "id", "type": "0"}], lines=[{"id": "a"}, {"id": "a"}]), "already exists"),
            (lambda: db.add_sheet("q", [{"name": "n", "type": "3"}], lines=[{"n": "x"}]), "wrong-type|expects an integer"),
            (lambda: db.add_sheet("q", [{"name": "a", "type": "3"}, {"name": "a", "type": "3"}]), "defined twice"),
            (lambda: db.add_sheet("q", [{"name": "a", "type": "3", "default": 1}]), "'default' and 'at' only apply"),
            (lambda: db.add_sheet("q", [{"name": "a", "type": "6:nowhere"}]), "does not exist"),
            (lambda: db.add_sheet("q", [{"name": "a", "type": "3", "bogus": 1}]), "does not take"),
            (lambda: db.add_sheet("q", [], props={"separatorTitles": ["x"]}), "0 separators but 1 separatorTitles"),
            (lambda: db.add_sheet("item", []), "already exists with other columns or props"),
        ]:
            with self.assertRaisesRegex(cdb.CdbError, message):
                call()
            self.assertEqual(db.data, before)

    def test_same_sheet_twice_is_fine_and_a_different_one_conflicts(self):
        db = document()
        columns = [{"name": "id", "type": "0", "opt": False}]
        first = db.add_sheet("quest", columns)
        again = db.add_sheet("quest", columns, lines=[{"id": "ignored"}])
        self.assertEqual(again.data, first.data)
        self.assertEqual(len(first.lines), 0)
        db.add_sheet("quest", [{"name": "id", "type": "1"}], conflict="keep")
        self.assertEqual(db["quest"].columns[0]["typeStr"], "0")
        self.assertIn("already exists with other columns", db._events[-1][1])

    def test_remove_sheet_refuses_referenced_sheets_unless_forced(self):
        db = document()
        with self.assertRaisesRegex(cdb.CdbError, r"sheet 'item' cannot be removed: referenced by weapon\.item"):
            db.remove_sheet("item")
        with self.assertRaisesRegex(cdb.CdbError, "is a sub-sheet"):
            db.remove_sheet("item@perks")
        with self.assertRaisesRegex(cdb.CdbError, r"No sheet named 'itm'; did you mean 'item'"):
            db.remove_sheet("itm")
        self.assertFalse(db.remove_sheet("itm", missing_ok=True))
        db.remove_sheet("weapon")
        self.assertEqual([s.name for s in db.sheets], ["item", "item@perks", "item@perks@tags"])
        db.remove_sheet("item")
        self.assertEqual(db.sheets, [])
        db = document()
        db.remove_sheet("item", force=True)
        self.assertNotIn("item@perks", db)


class PatchDocumentTests(unittest.TestCase):
    PATCH = {
        "item": {"columns": [{"op": "add", "name": "rarity", "type": "3", "default": 1},
                             {"op": "rename", "name": "note", "to": "memo"},
                             {"op": "retype", "name": "kind", "type": "1"},
                             {"op": "remove", "name": "perks"},
                             {"op": "move", "name": "rarity", "at": 0}],
                 "props": {"hasGroup": True},
                 "modify": {"Sword": {"rarity": 5, "memo": "changed"}}},
        "quest": {"create": {"columns": [{"name": "id", "type": "0", "opt": False}]}, "add": [{"id": "q"}]},
    }

    def test_every_schema_op_applies_in_order(self):
        db = document()
        db.apply(copy.deepcopy(self.PATCH))
        item = db["item"]
        self.assertEqual([c["name"] for c in item.columns][:3], ["rarity", "id", "name"])
        self.assertEqual(item["Sword"]["rarity"], 5)
        self.assertEqual(item["Bow"]["rarity"], 1)
        self.assertEqual(item["Sword"]["memo"], "changed")
        self.assertEqual(item["Sword"]["kind"], "Melee")
        self.assertNotIn("item@perks", db)
        self.assertEqual(db["quest"].ids(), ["q"])
        self.assertEqual(db.validate(), [])

    def test_failure_rolls_back_every_sheet_and_names_the_operation(self):
        db = document()
        before = copy.deepcopy(db.data)
        patch = copy.deepcopy(self.PATCH)
        patch["weapon"] = {"columns": [{"op": "add", "name": "x", "type": "3"}, {"op": "rename", "name": "nope", "to": "y"}]}
        with self.assertRaisesRegex(cdb.CdbError, r"weapon: columns #1 .*no column 'nope'"):
            db.apply(patch)
        self.assertEqual(db.data, before)
        self.assertEqual(db._events, [])

    def test_malformed_documents_name_the_problem(self):
        db = document()
        for patch, message in [
            ({"nope": {"columns": []}}, r"unknown sheet 'nope'.*needs 'create'"),
            ({"item": {"columns": {"op": "add"}}}, "columns is a list"),
            ({"item": {"columns": [{"op": "add", "name": "a", "type": "3", "bogus": 1}]}}, r"add does not take \['bogus'\]"),
            ({"item": {"columns": [{"op": "fly"}]}}, "'op' one of"),
            ({"item": {"columns": [{"op": "add", "type": "3"}]}}, "needs a 'name'"),
            ({"item": {"columns": [{"op": "rename", "name": "note"}]}}, "rename needs 'to'"),
            ({"item": {"drop": True, "add": []}}, "drop cannot be combined"),
            ({"item": {"drop": 1}}, "drop is true or"),
            ({"item": {"create": {"columns": []}, "drop": True}}, "drop cannot be combined"),
            ({"x": {"create": {"bogus": 1}}}, "create is"),
            ({"x@y": {"create": {}}}, "sub-sheet is created by"),
            ({"item": {"separators": [0, 9]}}, "ascending line positions"),
            ({"item": {"separators": [0]}}, "1 separators but 0 separatorTitles"),
            ({"item": {"props": {"separatorTitles": ["a"]}}}, "0 separators but 1 separatorTitles"),
            ({"quest": {"create": {"columns": [{"name": "a", "type": "6:nowhere"}]}}}, "does not exist"),
            ([], "keyed by sheet name"),
        ]:
            before = copy.deepcopy(db.data)
            with self.assertRaisesRegex(cdb.CdbError, message):
                db.apply(patch)
            self.assertEqual(db.data, before, patch)

    def test_drop_refuses_referenced_sheets_unless_forced_and_runs_after_the_rest(self):
        db = document()
        with self.assertRaisesRegex(cdb.CdbError, "referenced by weapon.item"):
            db.apply({"item": {"drop": True}})
        db.apply({"item": {"drop": {"force": True}}})
        self.assertNotIn("item", db)
        db = document()
        db.apply({"item": {"drop": True}, "weapon": {"columns": [{"op": "remove", "name": "item"}]}})   # the reference goes first
        self.assertNotIn("item", db)

    def test_references_to_sheets_created_in_the_same_document_are_fine(self):
        db = document()
        db.apply({"a": {"create": {"columns": [{"name": "id", "type": "0", "opt": False}, {"name": "b", "type": "6:b"}]}},
                  "b": {"create": {"columns": [{"name": "id", "type": "0", "opt": False}, {"name": "a", "type": "6:a"}]}}})
        self.assertEqual(db["a"].column("b")["typeStr"], "6:b")

    def test_conflict_keep_keeps_the_first_definition(self):
        db = document()
        db.apply({"item": {"columns": [{"op": "add", "name": "rarity", "type": "3", "default": 1}]}})
        db.apply({"item": {"columns": [{"op": "add", "name": "rarity", "type": "3", "default": 7}]}})      # same: no-op
        self.assertEqual(db["item"]["Sword"]["rarity"], 1)
        with self.assertRaisesRegex(cdb.CdbError, "already exists as type 3"):
            db.apply({"item": {"columns": [{"op": "add", "name": "rarity", "type": "4"}]}})
        db.apply({"item": {"columns": [{"op": "add", "name": "rarity", "type": "4"}]}}, conflict="keep")
        self.assertEqual(db["item"].column("rarity")["typeStr"], "3")

    def test_documents_without_schema_keys_behave_as_before(self):
        db = document()
        db.apply({"item": {"modify": {"Sword": {"name": "Blade"}}, "remove": ["Bow"]}})
        self.assertEqual(db["item"].ids(), ["Sword"])


class DiffTests(unittest.TestCase):
    def test_diff_emits_the_schema_ops(self):
        base, changed = document(), document()
        changed["item"].add_column("rarity", "3", default=2)
        changed["item"].remove_column("perks")
        changed["item"].retype_column("name", display=1)
        changed.add_sheet("quest", [{"name": "id", "type": "0", "opt": False}], lines=[{"id": "q"}])
        changed.remove_sheet("weapon", force=True)
        patch = base.diff(changed)
        self.assertEqual(patch["item"]["columns"][0], {"op": "remove", "name": "perks"})
        self.assertEqual(patch["item"]["columns"][1], {"op": "retype", "name": "name", "display": 1})
        self.assertEqual(patch["item"]["columns"][2], {"op": "add", "name": "rarity", "type": "3", "opt": True})
        self.assertEqual(patch["item"]["modify"], {"Sword": {"rarity": 2}, "Bow": {"rarity": 2}})
        self.assertEqual(patch["quest"], {"create": {"columns": [{"name": "id", "type": "0", "opt": False}]}, "add": [{"id": "q"}]})
        self.assertEqual(patch["weapon"], {"drop": True})            # nothing references weapon, and `item` stays valid
        self.assertEqual(roundtrip(base, changed)[1], changed.data)

    def test_a_dropped_sheet_that_is_still_referenced_is_forced(self):
        base, changed = document(), document()
        changed.remove_sheet("item", force=True)
        patch = base.diff(changed)
        self.assertEqual(patch["item"], {"drop": {"force": True}})
        self.assertEqual(roundtrip(base, changed)[1], changed.data)

    def test_rename_is_detected_when_the_values_follow(self):
        base, changed = document(), document()
        changed["item"].rename_column("note", "memo")
        patch = base.diff(changed)
        self.assertEqual(patch["item"]["columns"], [{"op": "rename", "name": "note", "to": "memo"}])
        self.assertNotIn("modify", patch["item"])
        self.assertEqual(roundtrip(base, changed)[1], changed.data)

    def test_rename_with_different_values_is_remove_plus_add(self):
        base, changed = document(), document()
        changed["item"].rename_column("note", "memo")
        changed["item"]["Sword"]["memo"] = "other"
        patch = base.diff(changed)
        self.assertEqual([op["op"] for op in patch["item"]["columns"]], ["remove", "add"])
        self.assertEqual(roundtrip(base, changed)[1], changed.data)

    def test_lossless_retype_is_auto_and_lossy_retype_drops_then_modifies(self):
        base, changed = document(), document()
        changed["weapon@strikeChain"].retype_column("coolDown", "1")
        self.assertEqual(base.diff(changed)["weapon@strikeChain"]["columns"], [{"op": "retype", "name": "coolDown", "type": "1"}])
        self.assertEqual(roundtrip(base, changed)[1], changed.data)
        base, changed = document(), document()
        changed["item"].retype_column("name", "3", convert=lambda v: len(v))
        patch = base.diff(changed)
        self.assertEqual(patch["item"]["columns"], [{"op": "retype", "name": "name", "type": "3", "convert": "drop"}])
        self.assertEqual(patch["item"]["modify"], {"Sword": {"name": 5}, "Bow": {"name": 3}})
        self.assertEqual(roundtrip(base, changed)[1], changed.data)

    def test_type_change_to_or_from_a_list_is_remove_plus_add(self):
        base, changed = document(), document()
        changed["item"].remove_column("note")
        changed["item"].add_column("note", "8", sub={"columns": [{"name": "t", "type": "1"}]}, default=[{"t": "x"}])
        patch = base.diff(changed)
        self.assertEqual([op["op"] for op in patch["item"]["columns"]], ["remove", "add"])
        self.assertEqual(patch["item"]["columns"][1]["sub"], {"columns": [{"name": "t", "type": "1", "opt": True}]})
        self.assertEqual(roundtrip(base, changed)[1], changed.data)

    def test_column_order_props_and_separators_round_trip(self):
        base, changed = document(), document()
        changed["item"].move_column("perks", 1)
        changed["item"].edit_props({"hasGroup": True, "separatorTitles": ["A", "B"]})
        changed["item"].set_separators([0, 1])
        changed["weapon"].remove("Bow")
        patch = base.diff(changed)
        self.assertEqual(patch["item"]["separators"], [0, 1])
        self.assertEqual(patch["item"]["props"], {"hasGroup": True, "separatorTitles": ["A", "B"]})
        self.assertEqual(roundtrip(base, changed)[1], changed.data)

    def test_no_change_gives_an_empty_patch(self):
        self.assertEqual(document().diff(document()), {})


def _value(rng, type_str, ids):
    code = type_str.partition(":")[0]
    if code == "2":
        return rng.random() < 0.5
    if code == "3":
        return rng.randint(0, 9)
    if code == "4":
        return rng.choice([0.5, 1.5, 2.0])
    if code == "5":
        return rng.randrange(len(type_str.partition(":")[2].split(",")))
    if code == "10":
        return rng.randrange(1 << len(type_str.partition(":")[2].split(",")))
    if code == "6":
        return rng.choice(ids.get(type_str.partition(":")[2]) or [""])
    return rng.choice(["a", "bb", "ccc", "path/x.png"])


TYPES = ["1", "2", "3", "4", "5:A,B,C", "10:X,Y", "13", "5:C,A,B,D", "10:Y,X,Z"]


def random_document(rng):
    names = ["alpha", "beta", "gamma"][: rng.randint(1, 3)]
    ids: dict[str, list] = {}
    sheets = []
    for number, name in enumerate(names):
        columns = [col("id", "0")] + [col(f"c{i}", rng.choice(TYPES), **({"opt": True} if rng.random() < 0.7 else {}))
                                      for i in range(rng.randint(1, 4))]
        if rng.random() < 0.5:
            columns.append(col("kids", "8", opt=True))
        if number:
            columns.append(col("link", f"6:{names[0]}", opt=True))
        ids[name] = [f"{name}{i}" for i in range(rng.randint(0, 5))]
        lines = []
        for line_id in ids[name]:
            line = {"id": line_id}
            for column in columns[1:]:
                if column["name"] == "kids":
                    line["kids"] = [{"v": rng.randint(0, 3), "s": "k"} for _ in range(rng.randint(0, 2))]
                elif column.get("opt") and rng.random() < 0.4:
                    continue
                else:
                    line[column["name"]] = _value(rng, column["typeStr"], ids)
            lines.append(line)
        count = rng.randint(0, 2) if lines else 0
        positions = sorted(rng.randint(0, len(lines)) for _ in range(count))
        sheets.append({"name": name, "columns": columns, "lines": lines, "separators": positions,
                       "props": {"separatorTitles": [f"G{i}" for i in range(count)]}})
        if any(c["name"] == "kids" for c in columns):
            sheets.append(sheet(f"{name}@kids", [col("v", "3", opt=True), col("s", "1", opt=True)], hide=True, separatorTitles=[]))
    return cdb.CastleDB({"sheets": sheets})


def mutate(rng, db, counter):
    for _ in range(rng.randint(1, 8)):
        tops = [s for s in db.sheets if "@" not in s.name]
        if not tops:
            counter[0] += 1
            db.add_sheet(f"new{counter[0]}", [{"name": "id", "type": "0", "opt": False}])
            continue
        target = rng.choice(db.sheets)
        action = rng.choice(["add", "add", "remove", "rename", "retype", "move", "sheet", "drop", "props", "cell", "line", "unline"])
        try:
            if action == "add":
                type_str = rng.choice(TYPES + ["8"])
                name = rng.choice(["x", "y", "z", "c0", "c1"])
                kwargs = {}
                if type_str == "8":
                    kwargs["sub"] = {"columns": [{"name": "q", "type": "3"}]}
                elif rng.random() < 0.5:
                    kwargs["default"] = _value(rng, type_str, {})
                target.add_column(name, type_str, opt=rng.random() < 0.8, at=rng.choice([None, 0, 1]), **kwargs)
            elif action == "remove":
                target.remove_column(rng.choice([c["name"] for c in target.columns if c["typeStr"] != "0"]), force=True)
            elif action == "rename":
                target.rename_column(rng.choice([c["name"] for c in target.columns if c["typeStr"] != "0"]),
                                     rng.choice(["x", "y", "z", "w"]))
            elif action == "retype":
                target.retype_column(rng.choice([c["name"] for c in target.columns if c["typeStr"] != "0"]), rng.choice(TYPES),
                                     convert=rng.choice([None, None, "drop"]), opt=rng.choice([None, True, False]))
            elif action == "move":
                target.move_column(rng.choice([c["name"] for c in target.columns]), rng.randrange(len(target.columns)))
            elif action == "sheet":
                counter[0] += 1
                name = f"new{counter[0]}"
                db.add_sheet(name, [{"name": "id", "type": "0", "opt": False}, {"name": "n", "type": "3"},
                                    {"name": "kids", "type": "8", "sub": {"columns": [{"name": "t", "type": "1"}]}}],
                             lines=[{"id": f"{name}a", "n": 1, "kids": [{"t": "x"}]}, {"id": f"{name}b"}])
            elif action == "drop":
                db.remove_sheet(rng.choice(tops).name, force=True)
            elif action == "props":
                target.edit_props({"hasGroup": rng.random() < 0.5})
            elif action == "cell":
                line = rng.choice(target.lines)
                column = rng.choice([c for c in target.columns if c["typeStr"] in ("1", "2", "3", "4")])
                line[column["name"]] = _value(rng, column["typeStr"], {})
            elif action == "line":
                counter[0] += 1
                if target.key:
                    target.add({target.key: f"l{counter[0]}"}, group=None)
            elif action == "unline":
                target.remove(rng.choice(target.ids()))
        except (cdb.CdbError, IndexError, KeyError, ValueError):
            pass
    for sheet_ in db.sheets:
        if rng.random() < 0.3 and sheet_.lines:
            sheet_.set_separators(sorted(rng.randint(0, len(sheet_.lines)) for _ in sheet_.groups))


class RandomRoundTripTests(unittest.TestCase):
    def test_apply_of_diff_a_to_b_on_a_gives_b(self):
        applied, kinds = 0, set()
        for seed in range(250):
            rng = random.Random(seed)
            base = random_document(rng)
            changed = cdb.CastleDB(copy.deepcopy(base.data))
            mutate(rng, changed, [seed * 100])
            patch = base.diff(changed)
            work = cdb.CastleDB(copy.deepcopy(base.data))
            work.apply(json.loads(json.dumps(patch)))
            self.assertEqual(in_order_of(work, changed), changed.data, f"seed {seed}: {json.dumps(patch)[:600]}")
            self.assertEqual(work.diff(changed), {}, f"seed {seed}")
            applied += bool(patch)
            kinds |= {key for sections in patch.values() for key in sections}
            kinds |= {f"column {op['op']}" for sections in patch.values() for op in sections.get("columns", ())}
        self.assertGreater(applied, 200)
        self.assertGreaterEqual(kinds, {"create", "drop", "props", "separators", "add", "modify", "remove", "column add",
                                        "column remove", "column rename", "column retype", "column move"})


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.text = document().dumps().encode()
        cdb._cache.clear()

    def tearDown(self):
        cdb._patches.pop("t.cdb", None)

    def run_patches(self, *patches):
        def owner(name):
            return types.SimpleNamespace(owner=types.SimpleNamespace(id=name))

        cdb._patches["t.cdb"] = [(0, n, fn, owner(name)) for n, (name, fn) in enumerate(patches)]
        return json.loads(cdb.apply_patches("t.cdb", self.text))

    def test_the_same_column_from_two_mods_is_silent(self):
        def add(default):
            return lambda db: db["item"].add_column("rarity", "3", default=default, conflict="keep")

        with self.assertNoLogs("heaps.cdb", "WARNING"):
            result = self.run_patches(("mod_a", add(1)), ("mod_b", add(1)))
        self.assertEqual([line["rarity"] for line in result["sheets"][0]["lines"]], [1, 1])

    def test_a_conflicting_definition_warns_and_the_first_wins(self):
        with self.assertLogs("heaps.cdb", "WARNING") as logs:
            result = self.run_patches(
                ("mod_a", lambda db: db["item"].add_column("rarity", "3", default=1, conflict="keep")),
                ("mod_b", lambda db: db["item"].add_column("rarity", "4", default=2.5, conflict="keep")))
        self.assertEqual(len(logs.records), 1)
        self.assertRegex(logs.output[0], r"mod mod_b: item\.rarity already exists as type 3 .*cannot be added as type 4.*earlier definition stays")
        item = result["sheets"][0]
        self.assertEqual(item["columns"][-1], {"name": "rarity", "typeStr": "3", "opt": True})
        self.assertEqual(item["lines"][0]["rarity"], 1)

    def test_a_mod_using_a_column_another_mod_added_does_not_flood_overlap_warnings(self):
        with self.assertNoLogs("heaps.cdb", "WARNING"):
            result = self.run_patches(
                ("mod_a", lambda db: db["item"].add_column("rarity", "3", default=1)),
                ("mod_b", lambda db: db["item"].add_column("rarity", "3", default=1)))
        self.assertEqual(result["sheets"][0]["lines"][1]["rarity"], 1)

    def test_set_on_a_column_another_mod_removed_names_that_mod(self):
        with self.assertLogs("heaps.cdb", "ERROR") as errors:
            self.run_patches(("mod_a", lambda db: db["item"].remove_column("note")),
                             ("mod_b", lambda db: db["item"].set("Sword", "note", "x")))
        self.assertTrue(any("column 'note' of sheet 'item' was removed by mod mod_a" in line for line in errors.output), errors.output)

    def test_modify_of_a_removed_column_is_reported_with_the_remover(self):
        with self.assertLogs("heaps.cdb", "WARNING") as logs:
            self.run_patches(("mod_a", lambda db: db["item"].remove_column("note")),
                             ("mod_b", lambda db: db["item"].modify("Sword", note="x")))
        self.assertTrue(any("column 'note' of sheet 'item' was removed by mod mod_a" in line for line in logs.output), logs.output)

    def test_removing_a_column_another_mod_wrote_warns_once(self):
        with self.assertLogs("heaps.cdb", "WARNING") as logs:
            result = self.run_patches(("mod_a", lambda db: db["item"].modify("Sword", note="mine")),
                                      ("mod_b", lambda db: db["item"].remove_column("note")))
        self.assertEqual(len(logs.records), 1)
        self.assertRegex(logs.output[0], r"mod mod_b removes column 'note' of sheet 'item', which mod mod_a wrote on 1 line\(s\)")
        self.assertNotIn("note", result["sheets"][0]["lines"][0])

    def test_a_renamed_column_and_a_new_sheet_pass_validation_silently(self):
        with self.assertNoLogs("heaps.cdb", "WARNING"):
            result = self.run_patches(
                ("mod_a", lambda db: db["item"].rename_column("note", "memo")),
                ("mod_b", lambda db: db.add_sheet("quest", [{"name": "id", "type": "0", "opt": False}], lines=[{"id": "q"}])))
        self.assertEqual(result["sheets"][-1]["name"], "quest")

    def test_a_patch_that_fails_midway_leaves_the_schema_untouched(self):
        def bad(db):
            db["item"].add_column("rarity", "3", default=1)
            db["item"].retype_column("name", "3")

        with self.assertLogs("heaps.cdb", "ERROR"):
            result = self.run_patches(("mod_a", bad))
        self.assertEqual(result, json.loads(self.text))


@unittest.skipUnless(REAL_PAK.exists(), "Dead Cells res.pak not installed")
class RealDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pak = _load("heaps_pak_schema_test", "mods/heaps/pak.py")
        with pak.PakFile.open(REAL_PAK) as source:
            cls.raw = source.read("data.cdb")
        cls.baseline = set(cdb.CastleDB.loads(cls.raw).validate())

    def fresh(self):
        return cdb.CastleDB.loads(self.raw)

    def modified(self):
        """Columns added to five sheets (one of them a sub-sheet), one renamed, one removed, a sheet added."""
        db = self.fresh()
        for name, type_str, default in [("item", "3", 4), ("mob", "4", 0.25), ("weapon", "2", True), ("affix", "1", "x"),
                                        ("room", "5:Small,Large", "Large")]:
            db[name].add_column("zzMod", type_str, default=default)
        db["weapon@strikeChain"].add_column("zzScale", "4", default=1.5)
        db["item"].add_column("zzFav", "6:item", default="")
        db["item"].add_column("zzList", "8", sub={"columns": [{"name": "id", "type": "1"}, {"name": "n", "type": "3"}]},
                              default=[{"id": "gold", "n": 3}])
        db["itemTag"].rename_column(next(c["name"] for c in db["itemTag"].columns if c["name"] != db["itemTag"].key and c.get("opt")), "zzRenamed")
        gone = next(c["name"] for c in db["synergyTag"].columns if c["name"] != db["synergyTag"].key)
        db["synergyTag"].remove_column(gone)
        db.add_sheet("zzQuest", [{"name": "id", "type": "0", "opt": False}, {"name": "reward", "type": "6:item"},
                                 {"name": "steps", "type": "8", "sub": {"columns": [{"name": "text", "type": "1"}]}}],
                     lines=[{"id": "q1", "reward": "Rapier", "steps": [{"text": "go"}]}], props={"displayColumn": "id"})
        return db

    def test_schema_changes_keep_the_baseline_and_parse_back(self):
        db = self.modified()
        self.assertEqual(db.new_problems(self.baseline), [])
        again = cdb.CastleDB.loads(db.dumps())
        self.assertEqual(again.data, db.data)
        self.assertEqual(again.new_problems(self.baseline), [])
        self.assertEqual(len(again["item"].lines), len(self.fresh()["item"].lines))
        # a reader that only knows the original columns sees the original lines
        original = self.fresh()
        known = {s.name: {c["name"] for c in s.columns} for s in original.sheets}
        for name in ("item", "mob", "weapon", "affix"):
            stripped = [{k: v for k, v in line.items() if k in known[name]} for line in again[name].lines]
            self.assertEqual(len(stripped), len(original[name].lines))

    def test_diff_and_apply_round_trip_on_the_real_file(self):
        db = self.modified()
        base = self.fresh()
        patch = json.loads(json.dumps(base.diff(db)))
        ops = [op["op"] for step in patch.values() for op in step.get("columns", ())]
        self.assertEqual(sorted(set(ops)), ["add", "remove", "rename"])
        self.assertIn("create", patch["zzQuest"])
        base.apply(patch)
        self.assertEqual(in_order_of(base, db), db.data)
        self.assertEqual(base.new_problems(self.baseline), [])

    def test_set_on_a_missing_real_column_and_create(self):
        db = self.fresh()
        with self.assertRaisesRegex(cdb.CdbError, "add_column"):
            db["weapon"].set("Rapier", "zzFlag", True)
        db["weapon"].set("Rapier", "zzFlag", True, create=True)
        self.assertIs(db["weapon"]["Rapier"]["zzFlag"], True)
        self.assertEqual(db.new_problems(self.baseline), [])

    def test_runtime_path_applies_the_patch_and_reports_nothing_new(self):
        db = self.modified()
        patch = self.fresh().diff(db)
        cdb._cache.clear()
        cdb._patches["real.cdb"] = [(0, 1, lambda d: d.apply(patch), types.SimpleNamespace(owner=types.SimpleNamespace(id="m")))]
        try:
            with self.assertNoLogs("heaps.cdb", "WARNING"):
                result = cdb.apply_patches("real.cdb", self.raw)
        finally:
            cdb._patches.pop("real.cdb", None)
        self.assertEqual(in_order_of(cdb.CastleDB(json.loads(result)), db), db.data)


if __name__ == "__main__":
    unittest.main()
