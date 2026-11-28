"""CastleDB path edits, validation and overlap warnings, dcmod.data.clone_weapon
checks, and gettext (.po/.mo) loading. Pure Python: modules are loaded by file
path (the `heaps` package needs the native `hlmod` module)."""

import importlib.util
import json
import struct
import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mods"))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cdb = _load("heaps_cdb_data_test", "mods/heaps/cdb.py")
lang = _load("dcmod_lang_test", "mods/dcmod/lang.py")


def _document():
    def col(name, type_str, **extra):
        return {"name": name, "typeStr": type_str, **extra}

    return cdb.CastleDB({"sheets": [
        {"name": "item", "columns": [col("id", "0"), col("name", "1"), col("group", "3", opt=True)],
         "lines": [{"id": "Sword", "name": "Sword", "group": 4}, {"id": "Flask", "name": "Flask", "group": 0}],
         "separators": [0, 1], "props": {"separatorTitles": ["Potion", "Melee"], "hasGroup": True}},
        {"name": "weapon", "columns": [col("item", "6:item"), col("strikeChain", "8")],
         "lines": [{"item": "Sword", "strikeChain": [{"power": [10], "props": {"count": 1}},
                                                     {"power": [20, 21], "props": {}}]}],
         "separators": [], "props": {}},
        {"name": "weapon@strikeChain", "columns": [col("power", "16"), col("props", "17"), col("coolDown", "4", opt=True)],
         "lines": [], "separators": [], "props": {"hide": True}},
        {"name": "weapon@strikeChain@props", "columns": [col("count", "3", opt=True)],
         "lines": [], "separators": [], "props": {"hide": True, "isProps": True}},
    ]})


class PathTests(unittest.TestCase):
    def test_get_and_set_by_path(self):
        db = _document()
        weapon = db["weapon"]
        self.assertEqual(weapon.get("Sword", "strikeChain[1].power[1]"), 21)
        self.assertEqual(weapon.get("Sword", "strikeChain[-1].power[0]"), 20)
        weapon.set("Sword", "strikeChain[1].power[0]", 99)
        weapon.set("Sword", "strikeChain[0].coolDown", 0.5)          # column exists, value not yet
        weapon.set("Sword", "strikeChain[0].props.count", 3)
        chain = weapon["Sword"]["strikeChain"]
        self.assertEqual(chain[1]["power"], [99, 21])
        self.assertEqual(chain[0]["coolDown"], 0.5)
        self.assertEqual(chain[0]["props"]["count"], 3)
        self.assertEqual(len(chain), 2)

    def test_default_for_missing(self):
        self.assertIsNone(_document()["weapon"].get("Sword", "strikeChain[0].nope", None))

    def test_errors_name_segment_and_show_what_exists(self):
        weapon = _document()["weapon"]
        with self.assertRaisesRegex(cdb.CdbError, r"index \[5\] is out of range \(2 items; 0\.\.1\)"):
            weapon.get("Sword", "strikeChain[5].power")
        with self.assertRaisesRegex(cdb.CdbError, r"no field 'powr'; has: power, props"):
            weapon.get("Sword", "strikeChain[0].powr")
        with self.assertRaisesRegex(cdb.CdbError, r"no column 'powr'; columns: power, props, coolDown"):
            weapon.set("Sword", "strikeChain[0].powr", 1)
        with self.assertRaisesRegex(cdb.CdbError, "needs a list"):
            weapon.get("Sword", "item[0]")
        with self.assertRaisesRegex(cdb.CdbError, "bad path"):
            weapon.get("Sword", "strikeChain[x]")
        with self.assertRaisesRegex(cdb.CdbError, "must start with a field"):
            weapon.get("Sword", "[0]")
        with self.assertRaises(KeyError):
            weapon.get("Nope", "item")

    def test_runtime_wrapper_copies_value(self):
        recorded = []
        with mock.patch.object(cdb, "register", lambda fn, **kw: recorded.append(fn)):
            value = [1, 2]
            cdb.set("weapon", "Sword", "strikeChain[0].power", value)
            value.append(3)
        db = _document()
        recorded[0](db)
        self.assertEqual(db["weapon"].get("Sword", "strikeChain[0].power"), [1, 2])


class ValidateTests(unittest.TestCase):
    def kinds(self, db):
        return sorted(problem.kind for problem in db.validate())

    def test_clean(self):
        self.assertEqual(_document().validate(), [])

    def test_problems(self):
        db = _document()
        db["item"].lines.append({"id": "Sword", "colour": 1})
        db["item"].lines.append({"name": "anon"})
        db["item"]["Flask"]["name"] = 5
        db["weapon"]["Sword"]["strikeChain"][1]["props"]["count"] = "many"
        db["weapon"]["Sword"]["strikeChain"][0]["extra"] = 1
        db["weapon"]["Sword"]["item"] = "Swrd"
        problems = db.validate()
        self.assertEqual(sorted(p.kind for p in problems),
                         ["dangling-ref", "duplicate-key", "missing-key", "unknown-column", "unknown-column",
                          "wrong-type", "wrong-type"])
        text = "\n".join(map(str, problems))
        self.assertIn("did you mean 'Sword'", text)
        self.assertIn("strikeChain[1].props.count", text)

    def test_subsheet_reference_and_implicit_group(self):
        db = _document()
        db["item"]["Sword"]["group"] = 4                      # `group` is implicit via hasGroup
        self.assertEqual(db.validate(), [])
        db.data["sheets"][1]["columns"][0]["typeStr"] = "6:weapon@strikeChain"
        db["weapon"]["Sword"]["item"] = "x"
        self.assertEqual(self.kinds(db), [])                   # no id column in the sub-sheet: unknowable, not an error


class PatchTests(unittest.TestCase):
    def setUp(self):
        self.text = _document().dumps().encode()
        cdb._cache.clear()

    def tearDown(self):
        cdb._patches.pop("t.cdb", None)

    def run_patches(self, *patches):
        def owner(name):
            return types.SimpleNamespace(owner=types.SimpleNamespace(id=name))

        cdb._patches["t.cdb"] = [(0, n, fn, owner(name)) for n, (name, fn) in enumerate(patches)]
        return json.loads(cdb.apply_patches("t.cdb", self.text))

    def test_overlap_warning_names_both_mods_and_line(self):
        a = lambda db: db["item"].modify("Sword", name="A")
        b = lambda db: db["item"].modify("Sword", name="B")
        c = lambda db: db["item"].modify("Flask", name="C")
        with self.assertLogs("heaps.cdb", "WARNING") as logs:
            self.run_patches(("mod_a", a), ("mod_b", b), ("mod_c", c))
        text = "\n".join(logs.output)
        self.assertIn("mod_a and mod_b", text)
        self.assertIn("'Sword'", text)
        self.assertEqual(len(logs.output), 1)

    def test_same_mod_twice_is_silent(self):
        a = lambda db: db["item"].modify("Sword", name="A")
        b = lambda db: db["item"].modify("Sword", name="B")
        with self.assertNoLogs("heaps.cdb", "WARNING"):
            self.run_patches(("mod_a", a), ("mod_a", b))

    def test_introduced_problems_are_logged_with_mod_and_preexisting_ignored(self):
        broken = _document()
        broken["item"].lines.append({"id": "Old", "stale": 1})
        self.text = broken.dumps().encode()
        bad = lambda db: db["weapon"]["Sword"].update(item="Missing")
        with self.assertLogs("heaps.cdb", "WARNING") as logs:
            result = self.run_patches(("mod_bad", bad))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("mod_bad", logs.output[0])
        self.assertIn("'Missing'", logs.output[0])
        self.assertEqual(result["sheets"][1]["lines"][0]["item"], "Missing")   # warnings never block

    def test_clone_does_not_repeat_its_sources_preexisting_problems(self):
        broken = _document()
        broken["weapon"]["Sword"]["strikeChain"][0]["stale"] = 1
        self.text = broken.dumps().encode()
        clone = lambda db: (db["item"].clone("Sword", "Sword2"), db["weapon"].clone("Sword", "Sword2"))
        with self.assertNoLogs("heaps.cdb", "WARNING"):
            result = self.run_patches(("mod_c", clone))
        self.assertEqual(len(result["sheets"][1]["lines"]), 2)
        # ...but a problem the clone adds on its own is still reported, and so is one on a plain new line.
        worse = lambda db: (clone(db), db["weapon"]["Sword2"]["strikeChain"][1]["props"].update(count="x"))
        cdb._cache.clear()
        with self.assertLogs("heaps.cdb", "WARNING") as logs:
            self.run_patches(("mod_w", worse))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("Sword2", logs.output[0])

    def test_removal_is_named_in_dangling_reference(self):
        with self.assertLogs("heaps.cdb", "WARNING") as logs:
            self.run_patches(("mod_rm", lambda db: db["item"].remove("Sword")))
        self.assertIn("removed by mod mod_rm", logs.output[0])


class CloneWeaponTests(unittest.TestCase):
    def setUp(self):
        fake = types.ModuleType("heaps")
        fake.cdb = cdb
        patched = mock.patch.dict(sys.modules, {"heaps": fake, "heaps.cdb": cdb})
        patched.start()
        self.addCleanup(patched.stop)
        self.data = _load("dcmod_data_test", "mods/dcmod/data.py")
        self.captured = []
        register = mock.patch.object(cdb, "register", lambda fn, **kw: self.captured.append(fn))
        register.start()
        self.addCleanup(register.stop)

    def test_clones_item_and_weapon(self):
        self.data.clone_weapon("Sword", "Sword2", item={"name": "Two"})
        db = _document()
        self.captured[0](db)
        self.assertEqual(db["item"]["Sword2"]["name"], "Two")
        self.assertIn("Sword2", db["weapon"])

    def test_missing_source_names_similar_ids(self):
        self.data.clone_weapon("Swrd", "X")
        with self.assertRaisesRegex(cdb.CdbError, "no item 'Swrd'.*similar ids: Sword"):
            self.captured[0](_document())

    def test_weapon_row_in_a_power_group_does_not_warn(self):
        db = _document()
        db["item"]["Flask"]["group"] = 3
        db["weapon"].lines.append({"item": "Flask", "strikeChain": []})       # like the game's FlyingSword
        self.data.clone_weapon("Flask", "Flask2")
        with self.assertNoLogs("dcmod.data", "WARNING"):
            self.captured[0](db)
        self.assertIn("Flask2", db["weapon"])

    def test_non_weapon_group_warns(self):
        self.data.clone_weapon("Flask", "Flask2")
        with self.assertLogs("dcmod.data", "WARNING") as logs:
            self.captured[0](_document())
        self.assertIn("not a weapon group", logs.output[0])


REAL_PAK = Path.home() / ".local/share/Steam/steamapps/common/Dead Cells/res.pak"


@unittest.skipUnless(REAL_PAK.exists(), "Dead Cells res.pak not installed")
class RealDataTests(unittest.TestCase):
    """clone_weapon / weapons.define against the game's own data.cdb (tools/check_weapons.py checks all
    141 weapons; this samples melee, bows, shields, a stale-column weapon, linked pairs and a skill)."""

    def test_sampled_weapons_clone_cleanly_and_define_data_side_works(self):
        checker = _load("check_weapons_tool", "tools/check_weapons.py")
        report = checker.run(REAL_PAK, only=["Rapier", "FastBow", "ParryShield", "DashSword", "OilSword",
                                             "CrossBow", "GoldDigger", "FlyingSword"])
        self.assertEqual(len(report.checked), 8)
        self.assertEqual(report.failed, {})
        self.assertEqual(report.define_failures, {})
        self.assertEqual(report.warnings, [])


def _mo(entries: dict[str, str], big=False) -> bytes:
    order = ">" if big else "<"
    keys = sorted(entries)
    ids = b"\0".join(k.encode() for k in keys) + b"\0"
    strs = b"\0".join(entries[k].encode() for k in keys) + b"\0"
    n = len(keys)
    id_table = 28
    str_table = id_table + n * 8
    ids_at = str_table + n * 8
    strs_at = ids_at + len(ids)
    out = struct.pack(order + "7I", 0x950412DE, 0, n, id_table, str_table, 0, 0)
    pos = 0
    for key in keys:
        out += struct.pack(order + "2I", len(key.encode()), ids_at + pos)
        pos += len(key.encode()) + 1
    pos = 0
    for key in keys:
        out += struct.pack(order + "2I", len(entries[key].encode()), strs_at + pos)
        pos += len(entries[key].encode()) + 1
    return out + ids + strs


PO = '''# comment
msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\\n"

#: ref
msgid "HELLO"
msgstr "Bonjour"

msgid "MULTI"
msgstr ""
"line one\\n"
"line \\"two\\"\\t\\\\"

#, fuzzy
msgid "FUZZY"
msgstr "skip me"

msgid "EMPTY"
msgstr ""

msgid "ONE"
msgid_plural "MANY"
msgstr[0] "un"
msgstr[1] "des"

msgctxt "menu"
msgid "CTX"
msgstr "Contexte é"

#~ msgid "OBSOLETE"
#~ msgstr "old"

msgid "LAST"
msgstr "Dernier"
'''


class GettextTests(unittest.TestCase):
    def test_po(self):
        self.assertEqual(lang.parse_po(PO), {"HELLO": "Bonjour", "MULTI": 'line one\nline "two"\t\\',
                                             "CTX": "Contexte é", "LAST": "Dernier"})

    def test_po_bytes_and_errors(self):
        self.assertEqual(lang.parse_po(PO.encode()), lang.parse_po(PO))
        with self.assertRaisesRegex(lang.LangFileError, "line 1"):
            lang.parse_po('msgid HELLO\nmsgstr "x"\n')

    def test_mo_both_byte_orders(self):
        entries = {"": "Content-Type: text/plain; charset=UTF-8\n", "A": "é", "B": "bee"}
        expected = {"A": "é", "B": "bee"}
        self.assertEqual(lang.parse_mo(_mo(entries)), expected)
        self.assertEqual(lang.parse_mo(_mo(entries, big=True)), expected)

    def test_game_mo_from_pak(self):
        pak_path = Path("/tmp/dcrun/res.pak")
        if not pak_path.exists():
            self.skipTest("no Dead Cells res.pak at /tmp/dcrun")
        pak = _load("heaps_pak_data_test", "mods/heaps/pak.py")
        with pak.PakFile.open(pak_path) as archive:
            table = lang.parse_mo(bytes(archive.read("lang/main.fr.mo")))
        self.assertGreater(len(table), 1000)

    def test_mo_rejects_garbage(self):
        with self.assertRaisesRegex(lang.LangFileError, "bad magic"):
            lang.parse_mo(b"x" * 40)

    def test_add_file_registers_and_removes(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fr.po"
            path.write_text(PO, encoding="utf-8")
            registration = lang.add_file(path, language="fr")
            self.addCleanup(registration.close)
            self.assertEqual(lang.resolve("fr")["HELLO"], "Bonjour")
            registration.close()
            self.assertNotIn("HELLO", lang.resolve("fr"))
            with self.assertRaisesRegex(lang.LangFileError, "expected a .po or .mo"):
                lang.add_file(Path(directory) / "x.txt")
            with self.assertRaisesRegex(lang.LangFileError, "cannot read"):
                lang.add_file(Path(directory) / "missing.mo")


if __name__ == "__main__":
    unittest.main()
