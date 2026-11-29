"""Version parser/comparison and dependency-resolution outcomes of the embedded mod sorter."""

import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mods"))
_spec = importlib.util.spec_from_file_location("mod_sorter_test", ROOT / "hlmod-hl/python/mod_sorter.py")
sorter = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = sorter
_spec.loader.exec_module(sorter)


class VersionTests(unittest.TestCase):
    def test_ordering(self):
        chain = ["1.0.dev1", "1.0a1", "1.0b2", "1.0rc1", "1.0", "1.0.post1", "1.0.1", "1.1", "2"]
        keys = [sorter.parse_version(item) for item in chain]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(set(keys)), len(keys))
        self.assertEqual(sorter.parse_version("1.0"), sorter.parse_version("1"))
        self.assertLess(sorter.parse_version("0.0.1a"), sorter.parse_version("0.0.1"))  # pre-releases sort first
        self.assertLess(sorter.parse_version("0.0.1"), sorter.parse_version("0.1.0"))  # hlmod's release version
        self.assertLess(sorter.parse_version("0.1.0a1"), sorter.parse_version("0.1.0"))
        self.assertLess(sorter.parse_version("1.9"), sorter.parse_version("1.10"))

    def test_invalid_versions(self):
        for text in ("", "x", "1..2", "1.0-foo", None):
            with self.assertRaises(sorter.VersionError, msg=text):
                sorter.parse_version(text)

    def test_specifiers(self):
        cases = [
            ("1.2.0", ">=1.2", True), ("1.1.9", ">=1.2", False), ("1.2", ">1.2", False),
            ("0.9", "<1", True), ("1.0rc1", "<1", True), ("1", "<=1.0", True),
            ("1.2", "==1.2.0", True), ("1.2.1", "!=1.2", True),
            ("1.2.7", "==1.2.*", True), ("1.3", "==1.2.*", False), ("1.3", "!=1.2.*", True),
            ("1.2.5", "~=1.2", True), ("2.0", "~=1.2", False), ("1.1", "~=1.2", False),
            ("1.2.9", "~=1.2.3", True), ("1.3.0", "~=1.2.3", False),
            ("0.5", ">=0.3,<1", True), ("1.0", ">=0.3,<1", False), ("0.2", ">=0.3,<1", False),
        ]
        for version, constraint, expected in cases:
            self.assertEqual(sorter.version_satisfies(version, constraint), expected, (version, constraint))

    def test_bad_specifiers(self):
        for text in ("=1", ">=", ">=x", "~=1", ">1.*", ">=1,,2"):
            with self.assertRaises(sorter.VersionError, msg=text):
                sorter.Requirement("m" + text)

    def test_requirement_syntax(self):
        requirement = sorter.Requirement(" ?cosmetics >= 1 , < 2 ")
        self.assertTrue(requirement.optional)
        self.assertEqual(requirement.id, "cosmetics")
        self.assertEqual(requirement.describe(), "cosmetics>=1,<2")
        bare = sorter.Requirement("dcmod")
        self.assertFalse(bare.optional)
        self.assertEqual(bare.specifiers, [])


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.mods = Path(self._directory.name)

    def mod(self, name, mod_id=None, version=None, dependencies=(), enabled=True):
        info = {"id": mod_id or name, "dependencies": list(dependencies)}
        if version:
            info["version"] = version
        if not enabled:
            info["enabled"] = False
        (self.mods / f"{name}.py").write_text(f"MOD_INFO = {info!r}\n", encoding="utf-8")

    def resolve(self, hlmod_version="0.1.0"):
        with contextlib.redirect_stdout(io.StringIO()):
            return sorter.resolve_mod_order(str(self.mods), hlmod_version)

    def ids(self, result):
        return [entry["id"] for entry in result["order"]]

    def skipped(self, result):
        return {entry["id"]: entry for entry in result["skipped"]}

    def test_compatible_versions_resolve_in_order(self):
        self.mod("modcore", version="0.2.0")
        self.mod("dcmod", version="0.2.0", dependencies=["modcore>=0.2"])
        self.mod("app", version="1.0", dependencies=["dcmod>=0.2,<1", "hlmod>=0.0.1", "modcore~=0.2"])
        result = self.resolve()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.ids(result), ["modcore", "dcmod", "app"])
        self.assertEqual(result["report"], "")
        app = result["order"][2]
        self.assertEqual(app["resolved"], {"dcmod": "0.2.0", "hlmod": "0.1.0", "modcore": "0.2.0"})
        self.assertEqual(app["version"], "1.0")
        self.assertEqual(app["dependencies"], ["dcmod", "modcore"])

    def test_version_conflict_skips_mod_and_dependents_but_not_others(self):
        self.mod("modcore", version="0.2.0")
        self.mod("dcmod", version="0.2.0", dependencies=["modcore"])
        self.mod("needy", version="1", dependencies=["dcmod>=0.5"])
        self.mod("child", dependencies=["needy"])
        self.mod("grandchild", dependencies=["child"])
        self.mod("fine", dependencies=["dcmod"])
        result = self.resolve()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(sorted(self.ids(result)), ["dcmod", "fine", "modcore"])
        skipped = self.skipped(result)
        self.assertEqual(set(skipped), {"needy", "child", "grandchild"})
        self.assertEqual(skipped["needy"]["reasons"],
                         ["needs dcmod>=0.5 but dcmod 0.2.0 is installed; update dcmod"])
        self.assertIn("needs 'needy', which is skipped: needs dcmod>=0.5", skipped["child"]["reasons"][0])
        self.assertIn("'child', which is skipped: needs 'needy'", skipped["grandchild"]["reasons"][0])
        self.assertEqual(skipped["child"]["requires_skipped"], ["needy"])
        for text in ("needy", "child", "grandchild", "update dcmod"):
            self.assertIn(text, result["report"])

    def test_too_new_and_unversioned(self):
        self.mod("lib", version="2.0")
        self.mod("bare")
        self.mod("old", dependencies=["lib<2"])
        self.mod("wants_version", dependencies=["bare>=1"])
        skipped = self.skipped(self.resolve())
        self.assertIn("newer than this mod supports", skipped["old"]["reasons"][0])
        self.assertEqual(skipped["wants_version"]["reasons"], ["needs bare>=1 but bare declares no version"])

    def test_all_problems_reported_together(self):
        self.mod("modcore", version="0.2.0")
        self.mod("lib", version="1.0")
        self.mod("a", dependencies=["lib>=3", "libb"])
        self.mod("b", dependencies=["modcore>=9"])
        self.mod("dis", enabled=False)
        self.mod("c", dependencies=["dis"])
        self.mod("d", dependencies=["modcor"])
        (self.mods / "broken.py").write_text("MOD_INFO = {'id': 'x', 'dependencies': 5}\n")
        result = self.resolve()
        self.assertEqual(result["status"], "ok")
        skipped = self.skipped(result)
        self.assertEqual(len(skipped["a"]["reasons"]), 2)
        self.assertIn("did you mean 'lib'?", skipped["a"]["reasons"][1])
        self.assertIn("installed but disabled", skipped["c"]["reasons"][0])
        self.assertIn("did you mean 'modcore'?", skipped["d"]["reasons"][0])
        self.assertIn("modcore>=9", skipped["b"]["reasons"][0])
        self.assertIn(None, skipped)  # unreadable manifest listed, not fatal
        self.assertEqual(self.ids(result), ["lib", "modcore"])

    def test_optional_dependencies(self):
        self.mod("base", version="1")
        self.mod("cosmetics", version="0.5")
        self.mod("a_present", dependencies=["?cosmetics>=0.1"])
        self.mod("b_absent", dependencies=["?nothing>=1"])
        self.mod("c_incompatible", dependencies=["?cosmetics>=1"])
        result = self.resolve()
        self.assertEqual(result["skipped"], [])
        ids = self.ids(result)
        self.assertLess(ids.index("cosmetics"), ids.index("a_present"))
        entries = {entry["id"]: entry for entry in result["order"]}
        self.assertEqual(entries["a_present"]["dependencies"], ["cosmetics"])
        self.assertEqual(entries["a_present"]["resolved"], {"cosmetics": "0.5"})
        self.assertEqual(entries["b_absent"]["dependencies"], [])
        self.assertEqual(entries["c_incompatible"]["dependencies"], [])
        self.assertEqual(entries["c_incompatible"]["resolved"], {})
        self.assertEqual(entries["c_incompatible"]["requirements"], ["?cosmetics>=1"])
        self.assertTrue(any("c_incompatible" in note and "wants cosmetics>=1" in note for note in result["notes"]))

    def test_optional_dependency_on_skipped_mod_is_dropped(self):
        self.mod("lib", version="1", dependencies=["missing"])
        self.mod("user", dependencies=["?lib"])
        result = self.resolve()
        self.assertEqual(self.ids(result), ["user"])
        self.assertEqual(set(self.skipped(result)), {"lib"})

    def test_optional_edge_that_closes_a_cycle_is_ignored(self):
        self.mod("a", dependencies=["b"])
        self.mod("b", dependencies=["?a"])
        result = self.resolve()
        self.assertEqual(self.ids(result), ["b", "a"])
        self.assertTrue(any("would form a cycle" in note for note in result["notes"]))

    def test_cycle_path_and_dependents(self):
        self.mod("a", dependencies=["b"])
        self.mod("b", dependencies=["c"])
        self.mod("c", dependencies=["a"])
        self.mod("d", dependencies=["a"])
        self.mod("e")
        self.mod("self_dep", dependencies=["self_dep"])
        result = self.resolve()
        self.assertEqual(self.ids(result), ["e"])
        skipped = self.skipped(result)
        self.assertIn("a -> b -> c -> a", skipped["a"]["reasons"][0])
        self.assertEqual(set(skipped), {"a", "b", "c", "d", "self_dep"})
        self.assertIn("self_dep -> self_dep", skipped["self_dep"]["reasons"][0])

    def test_duplicate_ids_skip_every_claimant(self):
        self.mod("one", mod_id="same")
        self.mod("two", mod_id="same")
        self.mod("user", dependencies=["same"])
        self.mod("ok")
        result = self.resolve()
        self.assertEqual(self.ids(result), ["ok"])
        skipped = self.skipped(result)
        self.assertIn("one, two", skipped["same"]["reasons"][0])
        self.assertIn("several files: one, two", skipped["user"]["reasons"][0])

    def test_modcore_problem_is_fatal(self):
        self.mod("modcore", version="0.2.0", dependencies=["hlmod>=9"])
        self.mod("other")
        result = self.resolve()
        self.assertEqual(result["status"], "error")
        self.assertIn("hlmod>=9 but hlmod 0.1.0 is installed", result["message"])
        self.assertIn("modcore", result["message"])

    def test_hlmod_pseudo_dependency_and_unknown_runtime(self):
        self.mod("needs_runtime", dependencies=["hlmod>=0.0.1"])
        self.assertEqual(self.ids(self.resolve("0.1.0")), ["needs_runtime"])
        self.mod("needs_new", dependencies=["hlmod>=0.2"])
        self.assertEqual(self.skipped(self.resolve("0.1.0"))["needs_new"]["id"], "needs_new")
        skipped = self.skipped(self.resolve("0.0.1a"))
        self.assertIn("update hlmod", skipped["needs_runtime"]["reasons"][0])
        skipped = self.skipped(self.resolve(None))
        self.assertIn("not installed", skipped["needs_runtime"]["reasons"][0])

    def test_disabled_mod_is_still_ignored(self):
        self.mod("off", enabled=False)
        self.mod("on")
        result = self.resolve()
        self.assertEqual(self.ids(result), ["on"])
        self.assertEqual(result["skipped"], [])

    def test_malformed_requirement_skips_only_that_mod(self):
        self.mod("bad", dependencies=["lib>=x"])
        self.mod("good")
        result = self.resolve()
        self.assertEqual(self.ids(result), ["good"])
        self.assertIn("bad dependency 'lib>=x'", self.skipped(result)["bad"]["reasons"][0])


class RegistryTests(unittest.TestCase):
    def test_skipped_mods_are_recorded_and_listed_by_the_repl(self):
        import modcore
        from modcore import _repl

        self.addCleanup(modcore.record_skipped_mods, [])
        modcore.record_skipped_mods([
            {"id": "old_pack", "name": "old_pack", "version": "0.1.0", "reasons": ["needs dcmod>=0.5 but dcmod 0.2.0 is installed; update dcmod"],
             "requires_skipped": []},
            {"id": None, "name": "broken", "reasons": ["bad manifest"]},
        ])
        records = modcore.skipped_mods()
        self.assertEqual([record.id for record in records], ["old_pack", None])
        self.assertEqual(records[0].version, "0.1.0")
        listing = _repl._list_mods()
        self.assertIn("old_pack 0.1.0 [skipped]\n    - needs dcmod>=0.5", listing)
        self.assertIn("broken [skipped]", listing)


if __name__ == "__main__":
    unittest.main()
