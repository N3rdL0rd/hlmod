import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hlmod_sdk import bytecode_index, cli, finder

FIXTURE = Path(__file__).resolve().parent / "fixture"
REPO = Path(__file__).resolve().parents[2]


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def compile_fixture(source: Path, output: Path) -> bool:
    if shutil.which("haxe") is None:
        return False
    result = subprocess.run(["haxe", "-cp", str(source), "-main", "Main", "-hl", str(output)],
                            capture_output=True, text=True)
    return result.returncode == 0 and output.exists()


def have_crashlink() -> bool:
    try:
        bytecode_index.import_crashlink()
        return True
    except bytecode_index.CrashlinkUnavailable:
        return False


class MatcherTests(unittest.TestCase):
    def test_modes(self):
        sub = finder.Matcher("update")
        self.assertEqual(sub.score("en.Hero.update")[0], 1)       # whole trailing segment
        self.assertEqual(sub.score("en.Hero.updateAll")[0], 3)    # prefix of a segment
        self.assertEqual(sub.score("en.Hero.preUpdate")[0], 4)    # camelCase word boundary
        self.assertEqual(sub.score("en.Hero.preupdate")[0], 5)    # plain substring
        self.assertIsNone(sub.score("en.Hero.dx"))
        self.assertEqual(finder.Matcher("Hero").score("en.Hero.update")[0], 2)  # a whole inner segment
        self.assertEqual(finder.Matcher("en.Hero.update").score("en.Hero.update")[0], 0)
        self.assertEqual(finder.Matcher("HERO.update").mode, "substring")

        glob = finder.Matcher("Hero.*update")
        self.assertEqual(glob.mode, "glob")
        self.assertIsNotNone(glob.score("en.Hero.preUpdate"))
        self.assertIsNone(glob.score("en.Mob.preUpdate"))
        self.assertIsNotNone(finder.Matcher("^en\\..*Hero$", "regex").score("en.Hero"))

        exact = finder.Matcher("Hero.update", "exact")
        self.assertIsNotNone(exact.score("en.Hero.update"))
        self.assertIsNone(exact.score("en.Hero.updateAll"))
        self.assertIsNone(exact.score("en.SuperHero.update"))
        self.assertIsNone(finder.Matcher("update", "exact").score("en.Hero.update", segmented=False))

    def test_invalid_regex_is_a_query_error(self):
        with self.assertRaises(finder.QueryError):
            finder.Matcher("(", "regex")


def synthetic_index(directory: str) -> bytecode_index.Index:
    """An index filled by hand (no bytecode, no crashlink) to pin the ranking rules."""
    path = Path(directory) / "synthetic.db"
    conn = sqlite3.connect(path)
    conn.executescript(bytecode_index._SCHEMA)
    types = [(1, "class", "a.Base", None, 0, 0), (2, "class", "a.Mid", 1, 1, 0), (3, "class", "a.Deep", 2, 2, 0),
             (4, "class", "a.Foo", None, 0, 0), (5, "class", "a.UpdateMgr", None, 0, 0)]
    for tindex, kind, name, sup, depth, _ in types:
        conn.execute("INSERT INTO types VALUES(?,?,?,?,?,?,0,0,0,0,NULL,NULL,'stubs.' || ?, ?, NULL)",
                     (tindex, kind, name, name.lower(), sup, depth, name, name.rsplit(".", 1)[-1]))
    functions = [(1, "a.Deep.update", 3, 3), (2, "a.Base.update", 1, 0), (3, "a.Foo.updateAll", 4, 0),
                 (4, "a.Foo.preUpdate", 4, 0), (5, "a.Foo.preupdate", 4, 0), (6, "a.UpdateMgr.run", 5, 0),
                 (7, "a.Mid.update", 2, 1)]
    for findex, name, owner, depth in functions:
        short = name.rsplit(".", 1)[-1]
        conn.execute("INSERT INTO functions VALUES(?,?,?,?,?, 'method', 1, '[[\"this\",\"x\"]]', 'Void', 0, 'a.hx', 1, 5,"
                     " 0, 0, ?, ?)", (findex, name, name.lower(), short, owner, findex, depth))
    conn.execute("INSERT INTO fields VALUES('dx','dx',1,0,'Float',10,2)")
    conn.execute("INSERT INTO fields VALUES('dx','dx',4,0,'Float',1,1)")
    conn.execute("INSERT INTO fields VALUES('dy','dy',1,1,'Float',0,0)")
    conn.execute("INSERT INTO strings VALUES(1,'Hello world','hello world',0,2)")
    conn.execute("INSERT INTO strings VALUES(2,'Hello','hello',0,1)")
    conn.execute("INSERT INTO meta VALUES('schema','1')")
    conn.commit()
    conn.close()
    return bytecode_index.Index(path)


class RankingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.index = synthetic_index(self.tmp.name)
        self.addCleanup(self.index.close)

    def names(self, query, kind="function", **kw):
        result = finder.search(self.index, query, kinds=[kind], **kw)
        return [h["name"] if kind != "string" else h["text"] for h in result["results"][kind]["hits"]]

    def test_short_name_ranks_declaring_classes_above_deep_overrides(self):
        self.assertEqual(self.names("update"), [
            "a.Base.update", "a.Mid.update", "a.Deep.update",   # whole-name matches, shallowest class first
            "a.Foo.updateAll", "a.UpdateMgr.run",                # segment prefixes, same-case first
            "a.Foo.preUpdate",                                   # camelCase word boundary
            "a.Foo.preupdate"])                                  # plain substring

    def test_exact_and_limit(self):
        self.assertEqual(self.names("update", mode="exact"), ["a.Base.update", "a.Mid.update", "a.Deep.update"])
        self.assertEqual(self.names("update", limit=2), ["a.Base.update", "a.Mid.update"])
        result = finder.search(self.index, "update", kinds=["function"], limit=2)
        self.assertEqual(result["results"]["function"]["total"], 7)

    def test_types_fields_strings(self):
        self.assertEqual(self.names("base", "type"), ["a.Base"])
        self.assertEqual(self.names("d", "field"), ["dx", "dy"])        # prefix hits, most used first
        self.assertEqual(self.names("hello", "string"), ["Hello", "Hello world"])
        dx = finder.search(self.index, "dx", kinds=["field"], mode="exact")["results"]["field"]["hits"][0]
        self.assertEqual((dx["nowners"], dx["reads"], dx["writes"]), (2, 11, 3))
        self.assertEqual(dx["owners"][0]["type"], "a.Base")

    def test_did_you_mean_on_zero_hits(self):
        result = finder.search(self.index, "updte", kinds=["function"])
        self.assertEqual(result["results"]["function"]["total"], 0)
        self.assertIn("update", result["did_you_mean"])
        self.assertIn("Did you mean", finder.render_text(result, 10))


@unittest.skipUnless(shutil.which("haxe") and have_crashlink(), "needs haxe and crashlink")
class FixtureBytecodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        cls.game = root / "game"
        cls.game.mkdir()
        cls.bytecode = cls.game / "hlboot.dat"
        if not compile_fixture(FIXTURE, cls.bytecode):
            raise unittest.SkipTest("haxe could not compile the fixture")
        cls.cache = root / "cache"
        cls.env = patch.dict(os.environ, {bytecode_index.ENV_CACHE: str(cls.cache)})
        cls.env.start()
        cls.addClassCleanup(cls.env.stop)
        cls.messages: list[str] = []
        cls.index = bytecode_index.ensure_index(cls.bytecode, progress=cls.messages.append)
        cls.addClassCleanup(cls.index.close)

    def hits(self, query, kind, **kw):
        return finder.public(finder.search(self.index, query, kinds=[kind], **kw))["results"][kind]["hits"]

    def test_index_is_built_once_and_reused_without_crashlink(self):
        self.assertTrue(any("building it once" in m for m in self.messages))
        self.assertEqual(self.index.meta["sha256"], bytecode_index.sha256_file(self.bytecode))
        built = len(list(self.cache.glob("*.db")))
        with patch.object(bytecode_index, "build_index", side_effect=AssertionError("rebuilt")), \
                patch.object(bytecode_index, "import_crashlink", side_effect=AssertionError("crashlink used")):
            code, out, err = run_cli("find", "en.Hero.update", "--bytecode", str(self.bytecode), "--kind", "function", "--json")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["results"]["function"]["hits"][0]["name"], "en.Hero.update")
        self.assertEqual(len(list(self.cache.glob("*.db"))), built)

    def variant(self, marker: str) -> Path:
        """A copy of the fixture with one extra class, so its bytecode (and hash) differs."""
        root = Path(self.tmp.name) / f"variant_{marker}"
        shutil.copytree(FIXTURE, root)
        with (root / "en" / "Base.hx").open("a") as f:
            f.write(f"\nclass {marker} {{ public function {marker.lower()}Marker():Void {{}} public function new() {{}} }}\n")
        return root

    def test_index_rebuilds_when_the_file_changes(self):
        game = Path(self.tmp.name) / "changing"
        game.mkdir()
        target = game / "hlboot.dat"
        self.assertTrue(compile_fixture(self.variant("Alpha"), target))
        first = bytecode_index.ensure_index(target)
        self.addCleanup(first.close)
        self.assertEqual(finder.search(first, "alphaMarker", kinds=["function"])["results"]["function"]["total"], 1)
        first.close()  # Windows cannot delete an SQLite file that is still open
        self.assertTrue(compile_fixture(self.variant("Beta"), target))
        messages: list[str] = []
        second = bytecode_index.ensure_index(target, progress=messages.append)
        self.addCleanup(second.close)
        self.assertTrue(any("building it once" in m for m in messages))
        self.assertNotEqual(first.path, second.path)
        self.assertFalse(first.path.exists(), "the stale index of the same file is dropped")
        self.assertEqual(finder.search(second, "betaMarker", kinds=["function"])["results"]["function"]["total"], 1)
        self.assertEqual(finder.search(second, "alphaMarker", kinds=["function"])["results"]["function"]["total"], 0)
        reused: list[str] = []
        again = bytecode_index.ensure_index(target, progress=reused.append)
        self.addCleanup(again.close)
        self.assertEqual((reused, again.path), ([], second.path))

    def test_streamed_scan_matches_the_whole_program_xref_index(self):
        from crashlink.core import Bytecode, RefKind, SourceKind
        scan = bytecode_index._FunctionScan()
        streamed = Bytecode.from_path(str(self.bytecode), init_globals=False, function_visitor=scan)
        self.assertTrue(all(not f.ops for f in streamed.functions), "bodies are dropped after the visit")
        full = Bytecode.from_path(str(self.bytecode), init_globals=False)
        xrefs = full.xref_index()
        expected = {}
        for func in full.functions:
            fi = func.findex.value
            for ref in xrefs.refs_from(SourceKind.FUNCTION, fi):
                if ref.ref_kind in (RefKind.CALL, RefKind.CALL_VIRTUAL, RefKind.CLOSURE) and ref.target_index != fi:
                    expected.setdefault(fi, {}).setdefault(ref.target_index, 0)
                    expected[fi][ref.target_index] += 1
        self.assertEqual(scan.calls, expected)
        self.assertTrue(expected)
        for ti in range(len(full.types)):
            self.assertEqual(scan.allocs.get(ti, 0), len(xrefs.allocators_of(ti)))
        conn = self.index.conn
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
                         sum(len(c) for c in expected.values()))

    def test_patched_copy_is_refused(self):
        patched = Path(self.tmp.name) / "g2" / "hlmod_cache" / "bytecode" / "hlboot.dat"
        patched.parent.mkdir(parents=True)
        shutil.copy(self.bytecode, patched)
        code, _, err = run_cli("find", "x", "--bytecode", str(patched))
        self.assertEqual(code, 1)
        self.assertIn("patched copy", err)

    def test_function_hits(self):
        update = self.hits("en.Hero.update", "function", mode="exact")[0]
        self.assertEqual(update["hook_string"], "en.Hero.update")
        self.assertEqual(update["signature"], "(this: en.Hero, v: Int) -> Void")
        self.assertEqual(update["member_kind"], "method")
        self.assertFalse(update["static"])
        self.assertTrue(update["hookable"])
        self.assertEqual(update["stub_import"], "from stubs.en import Hero")
        self.assertRegex(update["source"], r"^en/Hero\.hx:\d+$")
        self.assertEqual(update["call_snippet"], "hero.update(v)")
        self.assertIn('@hook("en.Hero.update")', update["hook_snippet"])
        self.assertEqual(update["ncallers"], 1)  # Main.main

        add = self.hits("en.Hero.addF", "function", mode="exact")[0]
        self.assertEqual(add["signature"], "(this: en.Hero, id: String, noStats: Null<Bool>) -> Void")

        boot = self.hits("boot", "function", mode="exact")[0]
        self.assertEqual(boot["hook_string"], "en.$Base.boot")
        self.assertTrue(boot["static"])
        self.assertEqual(boot["signature"], "(label: String) -> Int")
        self.assertEqual(boot["call_snippet"], "Base.boot(label)")

        ctor = self.hits("en.$Hero.__constructor__", "function", mode="exact")[0]
        self.assertEqual(ctor["member_kind"], "constructor")
        self.assertEqual(ctor["signature"], "(this: en.Hero, hp: Int) -> Void")
        self.assertEqual(ctor["call_snippet"], "Hero(hp)")

    def test_inherited_method_points_at_the_declaring_class(self):
        tick = self.hits("Hero.tick", "function")[0]
        self.assertEqual(tick["hook_string"], "en.Base.tick")
        self.assertEqual(tick["inherited_by"], ["en.Hero"])

    def test_hook_strings_resolve_like_the_native_name_map(self):
        """Every printed hook string maps back to its findex through crashlink's own proto/field name map
        (first function wins, exactly like hlmod_py_findex_for_name)."""
        from crashlink.core import Bytecode
        code = Bytecode.from_path(str(self.bytecode), init_globals=False)
        first: dict[str, int] = {}
        for func in code.functions:
            name = code.full_func_name(func)
            if name != "<none>":
                first.setdefault(name, func.findex.value)
        rows = self.index.conn.execute("SELECT findex, name, resolves_to FROM functions WHERE name IS NOT NULL").fetchall()
        self.assertGreater(len(rows), 20)
        for row in rows:
            self.assertEqual(first[row["name"]], row["resolves_to"], row["name"])
            func = code.get_findex_map()[row["findex"]]
            self.assertEqual(code.full_func_name(func), row["name"])
        self.assertIn(self.hits("en.Hero.update", "function", mode="exact")[0]["findex"],
                      [r["findex"] for r in rows])

    def test_type_hits(self):
        hero = self.hits("en.Hero", "type", mode="exact")[0]
        self.assertEqual((hero["type_kind"], hero["super_chain"]), ("class", ["en.Base"]))
        self.assertEqual((hero["nfields"], hero["nmethods"]), (1, 2))  # hp; update, addF
        self.assertEqual(hero["companion"]["name"], "en.$Hero")
        self.assertEqual(hero["stub_import"], "from stubs.en import Hero")
        color = self.hits("Color", "type", mode="exact")[0]
        self.assertEqual(color["type_kind"], "enum")
        self.assertEqual([c["name"] for c in color["constructs"]], ["Red", "Green"])
        static = self.hits("en.$Hero", "type", mode="exact")[0]
        self.assertEqual(static["type_kind"], "static")
        self.assertEqual(static["instance"]["name"], "en.Hero")

    def test_field_hits(self):
        dx = self.hits("dx", "field", mode="exact")[0]
        owners = {o["type"]: o for o in dx["owners"]}
        self.assertEqual(set(owners), {"en.Base"})
        self.assertGreaterEqual(owners["en.Base"]["reads"], 3)    # update, tick, addF
        self.assertGreaterEqual(owners["en.Base"]["writes"], 3)
        self.assertEqual(owners["en.Base"]["field_type"], "Float")

    def test_string_found_through_the_constant_table(self):
        hit = self.hits("NunchuckPan", "string", mode="exact")[0]
        self.assertTrue(hit["constant_globals"], "the literal is a constant-table global, not a direct load")
        by_function = {r["function"]: r for r in hit["references"]}
        self.assertIn("$Main.main", by_function)
        self.assertEqual(by_function["$Main.main"]["uses"][0]["via"], "const")
        self.assertEqual(hit["nfunctions"], 2)  # main and the (unnamed) static initialiser building WEAPONS
        # a string that is only ever loaded directly still shows up with its function
        direct = self.hits("Sword", "string", mode="exact")
        self.assertEqual(len(direct), 1)

    def test_text_output_is_paste_ready(self):
        code, out, _ = run_cli("find", "Hero.update", "--bytecode", str(self.bytecode), "--kind", "function",
                               "--exact")
        self.assertEqual(code, 0)
        self.assertIn('@hook("en.Hero.update")', out)
        self.assertIn("(this: en.Hero, v: Int) -> Void", out)
        self.assertIn("from stubs.en import Hero", out)
        code, out, _ = run_cli("find", "nonexistentthing", "--bytecode", str(self.bytecode))
        self.assertEqual(code, 1)
        self.assertIn("No matches", out)

    def test_find_via_registered_install(self):
        reg = Path(self.tmp.name) / "installs.json"
        reg.write_text(json.dumps({"schema_version": 1, "installs": {str(self.game): {
            "mods_dir": str(self.game / "mods"), "version": "abc", "build_type": "x", "installed_at": "2025-01-01"}}}))
        with patch("hlmod_sdk.registry.registry_path", return_value=reg):
            code, out, _ = run_cli("find", "addF", "--kind", "function", "--json")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["bytecode"], str(self.bytecode))
            code, out, _ = run_cli("find", "addF", "--game", str(self.game), "--kind", "function", "--limit", "1")
            self.assertEqual(code, 0)

    def test_show_prints_pseudo_haxe_and_call_counts(self):
        code, out, err = run_cli("show", "en.Hero.update", "--bytecode", str(self.bytecode))
        self.assertEqual(code, 0, err)
        self.assertIn("callers: 1", out)
        self.assertRegex(out, r"callees: \d+")
        self.assertIn("pseudo-Haxe", out)
        self.assertIn("update", out.split("pseudo-Haxe", 1)[1])

    def test_show_accepts_findex_and_unique_suffix(self):
        findex = self.hits("en.Hero.update", "function", mode="exact")[0]["findex"]
        for ref in (str(findex), f"f@{findex}", "Hero.update"):
            with patch.object(finder, "decompile", return_value="body"):
                code, out, _ = run_cli("show", ref, "--bytecode", str(self.bytecode))
            self.assertEqual(code, 0, ref)
            self.assertIn("en.Hero.update", out)
        code, _, err = run_cli("show", "update", "--bytecode", str(self.bytecode))
        self.assertEqual(code, 1)
        self.assertIn("ambiguous", err)

    def test_decompile_timeout_is_reported(self):
        with patch.object(finder, "decompile", side_effect=finder.DecompileTimeout("decompilation did not finish within 1s")):
            code, _, err = run_cli("find", "en.Hero.update", "--bytecode", str(self.bytecode), "--show", "--exact",
                                   "--kind", "function")
        self.assertEqual(code, 1)
        self.assertIn("--timeout", err)

    def test_full_flag_reaches_the_decompiler(self):
        for argv, expected in ((["show", "en.Hero.update"], False), (["show", "en.Hero.update", "--full"], True)):
            with patch.object(finder, "decompile", return_value="BODY") as decompile:
                code, _, _ = run_cli(*argv, "--bytecode", str(self.bytecode))
            self.assertEqual(code, 0)
            self.assertIs(decompile.call_args.kwargs["full"], expected)

    def test_default_and_full_decompile_agree_on_a_small_function(self):
        findex = self.hits("en.Hero.update", "function", mode="exact")[0]["findex"]
        quick = finder.decompile(self.bytecode, findex=findex)
        self.assertEqual(quick, finder.decompile(self.bytecode, findex=findex, full=True))
        self.assertIn("update", quick)

    def test_find_show_decompiles_the_top_hit(self):
        with patch.object(finder, "decompile", return_value="BODY") as decompile:
            code, out, _ = run_cli("find", "en.Hero.update", "--bytecode", str(self.bytecode), "--show", "--exact")
        self.assertEqual(code, 0)
        self.assertIn("BODY", out)
        self.assertEqual(decompile.call_args.kwargs["findex"],
                         self.hits("en.Hero.update", "function", mode="exact")[0]["findex"])


class CrashlinkDiscoveryTests(unittest.TestCase):
    def test_missing_crashlink_gives_instructions_and_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {bytecode_index.ENV_CACHE: str(Path(tmp) / "cache")}), \
                patch.object(bytecode_index, "import_crashlink", side_effect=bytecode_index.CrashlinkUnavailable(
                    "crashlink is needed ... HLMOD_CRASHLINK")):
            fake = Path(tmp) / "hlboot.dat"
            fake.write_bytes(b"HLB\x04" + b"\0" * 16)
            code, _, err = run_cli("find", "x", "--bytecode", str(fake))
        self.assertEqual(code, 1)
        self.assertIn("HLMOD_CRASHLINK", err)

    def fake_package(self, root: Path, name: str = "crashlink") -> None:
        (root / name).mkdir(parents=True)
        (root / name / "__init__.py").write_text("")

    def test_search_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.fake_package(Path(tmp) / "explicit")
            self.fake_package(Path(tmp) / "install" / "mods" / "_vendor")
            env = {bytecode_index.ENV_CRASHLINK: str(Path(tmp) / "explicit")}
            roots = bytecode_index._crashlink_roots(env, [str(Path(tmp) / "install" / "mods")])
            self.assertEqual(roots[0], Path(tmp) / "explicit")
            self.assertEqual(roots[1], Path(tmp) / "install" / "mods" / "_vendor")
            self.assertEqual(roots[2], REPO / "vendor" / "crashlink")
            # the package directory itself is accepted as well
            roots = bytecode_index._crashlink_roots(
                {bytecode_index.ENV_CRASHLINK: str(Path(tmp) / "explicit" / "crashlink")}, [])
            self.assertEqual(roots[0], Path(tmp) / "explicit")

    def test_finds_crashlink_in_an_installs_vendor_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "game" / "mods" / "_vendor").mkdir(parents=True)
            root = Path(tmp) / "game" / "mods" / "_vendor"
            (root / "crashlink").mkdir()
            (root / "crashlink" / "__init__.py").write_text("MARK = 'from install'")
            saved_path = list(sys.path)
            try:
                with patch.dict(sys.modules), patch.object(bytecode_index, "_missing_api", return_value=None):
                    sys.modules.pop("crashlink", None)
                    module = bytecode_index.import_crashlink([str(Path(tmp) / "game" / "mods")], env={})
                    self.assertEqual(module.MARK, "from install")
            finally:
                sys.path[:] = saved_path

    def test_not_found_names_the_fixes(self):
        with patch.dict(sys.modules), patch.object(bytecode_index, "_crashlink_roots", return_value=[]), \
                patch("importlib.util.find_spec", return_value=None):
            sys.modules.pop("crashlink", None)
            with self.assertRaises(bytecode_index.CrashlinkUnavailable) as raised:
                bytecode_index.import_crashlink()
        text = str(raised.exception)
        self.assertIn("hlmod-sdk install", text)
        self.assertIn("no-base-mods", text)
        self.assertIn(bytecode_index.ENV_CRASHLINK, text)
        self.assertIn("pip install crashlink` is not an option", text)

    def test_an_outdated_crashlink_is_rejected_with_the_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.fake_package(Path(tmp) / "old")
            saved_path = list(sys.path)
            try:
                with patch.dict(sys.modules), patch.object(bytecode_index, "_missing_api", return_value="RefKind"):
                    sys.modules.pop("crashlink", None)
                    with self.assertRaises(bytecode_index.CrashlinkUnavailable) as raised:
                        bytecode_index.import_crashlink(env={bytecode_index.ENV_CRASHLINK: str(Path(tmp) / "old")})
            finally:
                sys.path[:] = saved_path
        text = str(raised.exception)
        self.assertIn("too old", text)
        self.assertIn("RefKind", text)
        self.assertIn("hlmod-sdk install", text)

    @unittest.skipUnless(have_crashlink(), "needs crashlink")
    def test_vendored_crashlink_offers_the_streaming_api(self):
        self.assertIsNone(bytecode_index._missing_api(bytecode_index.import_crashlink()))


class StubNamingTests(unittest.TestCase):
    @unittest.skipUnless((REPO / "hlmod-hl" / "python" / "stub_renderer.py").exists(), "stub renderer not in this checkout")
    def test_matches_the_stub_generator(self):
        spec = importlib.util.spec_from_file_location("stub_renderer", REPO / "hlmod-hl" / "python" / "stub_renderer.py")
        renderer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(renderer)
        for name in ("Hero", "$Hero", "class", "_hx_a", "__x", "list", "a-b", "S_x", "hlmod", "_Tfoo", "Any"):
            self.assertEqual(bytecode_index.stub_identifier(name), renderer.identifier(name), name)
            self.assertEqual(bytecode_index.stub_global_identifier(name), renderer.global_identifier(name), name)

    def test_locations_pair_statics_with_their_class(self):
        objs = [(1, "en.Hero"), (2, "en.$Hero"), (3, "String"), (4, "list")]
        loc = bytecode_index.stub_locations(objs)
        self.assertEqual(loc[1], ("stubs.en.Hero", "Hero"))
        self.assertEqual(loc[2], ("stubs.en.Hero", "_HeroStatic"))
        self.assertNotIn(3, loc)
        self.assertTrue(loc[4][1].startswith("_hx_"))  # names shadowing builtins are escaped


if __name__ == "__main__":
    unittest.main()
