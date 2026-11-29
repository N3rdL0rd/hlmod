"""dcmod.weapons: the id -> class table, `define`'s data and registry behaviour.
Pure Python: `heaps` (needs the native `hlmod` module) is replaced by a stand-in
exposing the real `heaps.cdb` with a collecting `register`."""

import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mods"))

from modcore import Registration  # noqa: E402

_installed: list[str] = []


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative, submodule_search_locations=None)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    _installed.append(name)
    spec.loader.exec_module(module)
    return module


cdb = _load("heaps_cdb_weapons_test", "mods/heaps/cdb.py")
_patches: list = []
cdb.register = lambda fn, **options: (_patches.append(fn), Registration(lambda: _patches.remove(fn)))[1]

_heaps = types.ModuleType("heaps")
_heaps.cdb = cdb
_saved = {name: sys.modules.get(name) for name in ("heaps", "heaps.cdb", "dcmod_t")}
sys.modules.update({"heaps": _heaps, "heaps.cdb": cdb})
_package = types.ModuleType("dcmod_t")
_package.__path__ = [str(ROOT / "mods" / "dcmod")]
sys.modules["dcmod_t"] = _package
data = _load("dcmod_t.data", "mods/dcmod/data.py")
_package.data = data
builds = _load("dcmod_t.builds", "mods/dcmod/builds.py")
_package.builds = builds
weapons = _load("dcmod_t.weapons", "mods/dcmod/weapons.py")


def tearDownModule():
    for name, module in _saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module
    for name in _installed:
        sys.modules.pop(name, None)


def _database():
    def col(name, type_str, **extra):
        return {"name": name, "typeStr": type_str, **extra}

    return cdb.CastleDB({"sheets": [
        {"name": "item", "columns": [col("id", "0"), col("name", "1"), col("cellCost", "3"),
                                     col("droppable", "2"), col("tags", "8"), col("group", "3", opt=True)],
         "lines": [{"id": "Pan", "name": "PAN_NAME", "cellCost": 5, "droppable": True,
                    "tags": [{"tag": "NeedManualUnlock"}, {"tag": "Ranged"}], "group": 4},
                   {"id": "GoldDigger", "name": "GD", "cellCost": 5, "droppable": True, "group": 4,
                    "tags": [{"tag": "NeedManualUnlock"}], "commonProps": {"item": "GoldDiggerEvolved"}},
                   {"id": "GoldDiggerEvolved", "name": "GD", "cellCost": 9, "droppable": False, "group": 4,
                    "tags": [{"tag": "NeedManualUnlock"}], "commonProps": {"item": "GoldDigger"}}],
         "separators": [0], "props": {"separatorTitles": ["Melee"], "hasGroup": True}},
        {"name": "weapon", "columns": [col("item", "6:item"), col("allowCrouch", "2")],
         "lines": [{"item": "Pan", "allowCrouch": False}, {"item": "GoldDigger", "allowCrouch": False}]},
        {"name": "mob", "columns": [col("id", "0"), col("blueprints", "8")],
         "lines": [{"id": "Zombie", "blueprints": []}]},
    ]})


class _Weapon:
    def __init__(self, hero, item, *extra):
        self.args = (hero, item, *extra)


class TableTests(unittest.TestCase):
    def test_shipped_table_matches_the_steam_build(self):
        document = json.loads((ROOT / "mods/dcmod/weapon_classes.json").read_text())
        self.assertEqual(document["format"], 1)
        build = document["builds"]["59350cad475a2375b9e39d7cd13fdb6e4ed9a027fd827ae5140f913c1c07ce7e"]["weapons"]
        self.assertEqual(len(build), 141)
        self.assertEqual(build["NunchuckPan"], ["tool.weap.NunchuckPan"])
        self.assertEqual(build["GoldDiggerEvolved"], ["tool.weap.GoldDigger", True])
        self.assertEqual(build["Lantern"], ["tool.weap.dual.LanternMelee"])

    def test_unknown_build_explains_how_to_regenerate(self):
        weapons._table_cache, builds._sha = None, "0" * 64
        try:
            with self.assertRaisesRegex(weapons.WeaponTableError, "gen_weapon_classes.py"):
                weapons.classes()
            with self.assertRaisesRegex(weapons.WeaponTableError, "gen_weapon_classes.py"):
                weapons.define("X", base="Pan")
        finally:
            weapons._table_cache, builds._sha = None, None


class DefineTests(unittest.TestCase):
    def setUp(self):
        weapons._table_cache = {"Pan": ["tool.weap.Pan"], "GoldDigger": ["tool.weap.GoldDigger", False],
                                "GoldDiggerEvolved": ["tool.weap.GoldDigger", True]}
        self.addCleanup(lambda: setattr(weapons, "_table_cache", None))
        self.addCleanup(weapons._factories.clear)
        self.addCleanup(weapons._defined.clear)
        self.addCleanup(_patches.clear)
        self.klass = _Weapon
        self.original = weapons.resolve_class
        weapons.resolve_class = lambda name: self.klass
        self.addCleanup(lambda: setattr(weapons, "resolve_class", self.original))

    def apply(self):
        db = _database()
        for patch in list(_patches):
            patch(db)
        return db

    def test_define_clones_rows_unlocks_and_registers_a_factory(self):
        weapons.define("SlowPan", base="Pan", weapon={"allowCrouch": True}, item={"droppable": False})
        db = self.apply()
        row = db["item"].find("SlowPan")
        self.assertEqual(row["cellCost"], 0)
        self.assertEqual([t["tag"] for t in row["tags"]], ["Ranged"])
        self.assertFalse(row["droppable"])
        self.assertTrue(db["weapon"].find("SlowPan")["allowCrouch"])
        self.assertEqual(db["item"].find("Pan")["cellCost"], 5)       # the base is untouched
        made = weapons._factories["SlowPan"][0]("hero", "item")
        self.assertEqual(made.args, ("hero", "item"))

    def test_locked_weapon_keeps_unlock_rules_and_gets_blueprints(self):
        weapons.define("LockedPan", base="Pan", unlocked=False, blueprint_from=["Zombie"], blueprint_rarity="Always")
        db = self.apply()
        row = db["item"].find("LockedPan")
        self.assertEqual(row["cellCost"], 5)
        self.assertIn("NeedManualUnlock", [t["tag"] for t in row["tags"]])
        self.assertEqual(db["mob"].find("Zombie")["blueprints"],
                         [{"item": "LockedPan", "rarity": "Always", "minDifficulty": 0}])

    def test_names_register_lang_keys(self):
        texts = {}
        lang = types.ModuleType("dcmod_t.lang")
        lang.add = lambda table, language=None: (texts.update(table), Registration(lambda: None))[1]
        sys.modules["dcmod_t.lang"] = lang
        _package.lang = lang
        self.addCleanup(lambda: sys.modules.pop("dcmod_t.lang", None))
        weapons.define("SlowPan", base="Pan", name="Slow Pan", description="Heavy.")
        self.assertEqual(texts, {"SLOWPAN_NAME": "Slow Pan", "SLOWPAN_GAMEPLAYDESC": "Heavy."})
        self.assertEqual(self.apply()["item"].find("SlowPan")["name"], "SLOWPAN_NAME")

    def test_extra_constructor_arguments_come_from_the_table(self):
        weapons.define("Digger2", base="GoldDigger")
        self.assertEqual(weapons._factories["Digger2"][0]("h", "i").args, ("h", "i", False))

    def test_linked_partner_is_cloned_re_pointed_and_gets_its_own_factory_args(self):
        weapons.define("Miner", base="GoldDigger", drops=False)
        db = self.apply()
        self.assertEqual(db["item"].find("Miner")["commonProps"]["item"], "MinerEvolved")
        evolved = db["item"].find("MinerEvolved")
        self.assertEqual(evolved["commonProps"]["item"], "Miner")
        self.assertEqual(evolved["cellCost"], 0)                 # unlocked like the weapon itself
        self.assertFalse(evolved["droppable"])
        self.assertNotIn("MinerEvolved", db["weapon"])           # the game has no weapon row for it
        self.assertEqual(weapons._factories["Miner"][0]("h", "i").args, ("h", "i", False))
        self.assertEqual(weapons._factories["MinerEvolved"][0]("h", "i").args, ("h", "i", True))
        self.assertEqual(db["item"].find("GoldDigger")["commonProps"]["item"], "GoldDiggerEvolved")

    def test_partner_texts_register_keys_by_original_partner_id(self):
        texts = {}
        lang = types.ModuleType("dcmod_t.lang")
        lang.add = lambda table, language=None: (texts.update(table), Registration(lambda: None))[1]
        sys.modules["dcmod_t.lang"] = lang
        _package.lang = lang
        self.addCleanup(lambda: sys.modules.pop("dcmod_t.lang", None))
        weapons.define("Miner", base="GoldDigger", name="Miner",
                       partner_texts={"GoldDiggerEvolved": {"name": "Rich Miner", "flavor": "Gold."}})
        db = self.apply()
        self.assertEqual(texts, {"MINER_NAME": "Miner", "MINER_GOLDDIGGEREVOLVED_NAME": "Rich Miner",
                                 "MINER_GOLDDIGGEREVOLVED_AMBIANTDESC": "Gold."})
        self.assertEqual(db["item"].find("MinerEvolved")["name"], "MINER_GOLDDIGGEREVOLVED_NAME")
        with self.assertRaisesRegex(ValueError, "unknown keys"):
            weapons.define("Miner2", base="GoldDigger", partner_texts={"GoldDiggerEvolved": {"title": "x"}})

    def test_partner_base_class_and_keep_and_closing(self):
        registration = weapons.define("Miner", base="GoldDigger", partner_base={"GoldDiggerEvolved": "GoldDiggerEvolved"})
        self.apply()
        self.assertIn("MinerEvolved", weapons._factories)
        registration.close()
        self.assertNotIn("MinerEvolved", weapons._factories)
        self.assertEqual(_patches, [])
        weapons.define("Keeper", base="GoldDigger", linked="keep")
        db = self.apply()
        self.assertEqual(db["item"].find("Keeper")["commonProps"]["item"], "GoldDiggerEvolved")
        self.assertNotIn("KeeperEvolved", weapons._factories)
        with self.assertRaisesRegex(ValueError, "linked must be"):
            weapons.define("Bad", base="GoldDigger", linked="both")

    def test_hard_coded_ids_warn(self):
        db = _database()
        db["item"].add({"id": "CrossBow", "group": 5, "commonProps": {"item": "CrossBowOffHand"}})
        db["item"].add({"id": "CrossBowOffHand", "group": 5, "commonProps": {"item": "CrossBow"}})
        weapons._table_cache["CrossBow"] = ["tool.weap.bow.CrossBow"]
        weapons._table_cache["CrossBowOffHand"] = ["tool.weap.bow.CrossBowOffHand"]
        weapons.define("MyBow", base="CrossBow")
        with self.assertLogs("dcmod.weapons", "WARNING") as logs:
            for patch in list(_patches):
                patch(db)
        self.assertIn('exactly "CrossBow"', logs.output[0])
        self.assertIn("MyBowOffHand", weapons._factories)

    def test_python_subclass_base_uses_the_subclass_and_finds_data_rows(self):
        class Native(_Weapon):
            _hl_generated = True
        Native.__module__ = "stubs.tool.weap.Pan"

        class Mine(Native):
            pass

        self.klass = Native
        weapons.define("MyPan", base=Mine)
        self.assertIsInstance(weapons._factories["MyPan"][0]("h", "i"), Mine)
        self.assertIn("MyPan", self.apply()["item"].ids())

    def test_unknown_base_and_builtin_ids_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "not a weapon id"):
            weapons.define("X", base="Nope")
        with self.assertRaisesRegex(ValueError, "built-in"):
            weapons.define("Pan", base="Pan")
        with self.assertRaises(TypeError):
            weapons.define("X", base=int)

    def test_duplicate_registration_names_the_other_owner(self):
        weapons._factories["Taken"] = (lambda hero, item: None, "other_mod")
        with self.assertRaisesRegex(ValueError, "already registered by mod 'other_mod'"):
            weapons.register("Taken", lambda hero, item: None)
        with self.assertRaisesRegex(ValueError, "already registered by mod 'other_mod'"):
            weapons.define("Taken", base="Pan")

    def test_closing_the_registration_removes_everything(self):
        registration = weapons.define("SlowPan", base="Pan")
        registration.close()
        self.assertNotIn("SlowPan", weapons._factories)
        self.assertNotIn("SlowPan", weapons._defined)
        self.assertEqual(_patches, [])


class PersistedFactoryTests(unittest.TestCase):
    """`weapons.create` gives a weapon of a `persist`-registered class its stored state."""

    def setUp(self):
        from modcore import persist
        self.persist = persist
        self.store = {}
        persist.set_backend(lambda mod_id: self.store.setdefault(mod_id, {}))
        self.addCleanup(persist.set_backend, None)
        self.addCleanup(persist._entries.clear)
        self.addCleanup(weapons._factories.clear)

    @staticmethod
    def item(item_id):
        return types.SimpleNamespace(_itemData={"id": item_id}, kind=None)

    def test_factory_built_weapon_is_restored_by_identity(self):
        class Charged(_Weapon):
            __persist__ = ("charges",)
            charges = 0

            def persist_key(self):
                return self.args[1]._key

        self.persist.register(Charged, owner="m", name="Charged")
        weapons.register("Charged", lambda hero, item: Charged(hero, item))
        self.store["m"] = {self.persist.STORE_KEY: {"v": 1, "classes": {"Charged": {"k1": {"charges": 9}}}}}
        stored, other = self.item("Charged"), self.item("Charged")
        stored._key, other._key = "k1", "k2"
        self.assertEqual(weapons.create(None, stored).charges, 9)
        self.assertEqual(weapons.create(None, other).charges, 0)

    def test_unregistered_classes_and_factories_returning_none_are_untouched(self):
        weapons.register("Plain", lambda hero, item: _Weapon(hero, item))
        weapons.register("Nothing", lambda hero, item: None)
        self.assertIsInstance(weapons.create(None, self.item("Plain")), _Weapon)
        self.assertIsNone(weapons.create(None, self.item("Nothing")))


if __name__ == "__main__":
    unittest.main()
