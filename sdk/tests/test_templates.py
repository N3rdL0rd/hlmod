import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hlmod_sdk import _tools
from hlmod_sdk.registry import Install
from hlmod_sdk.scaffold import TEMPLATE_HELP, scaffold, template_names

REPO = Path(__file__).resolve().parents[2]
EXPECTED_DEPENDENCIES = {
    "basic": [],
    "weapon": ["dcmod>=0.2", "heaps>=0.3"],
    "data": ["dcmod>=0.2", "heaps>=0.3"],
    "menu": ["dcmod>=0.2"],
    "patch": [],
    "hook": ["dcmod>=0.2"],
}
PACKAGE_TEMPLATES = {"weapon", "patch"}
NEEDS_GAME_STUBS = {"weapon", "hook"}


def make_install(root: str, build_type: str = "Linux-gcc-Release") -> Install:
    return Install(path=f"{root}/game", mods_dir=f"{root}/game/mods", version="abc123",
                   build_type=build_type, installed_at="2025-01-01T00:00:00+00:00")


class TemplateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.install = make_install(self.tmp.name)

    def render(self, template: str, name: str = "my_mod") -> Path:
        out = Path(self.tmp.name) / f"{template}_project"
        scaffold(name, self.install, out, template)
        return out

    def test_every_template_is_documented_and_expected(self):
        self.assertEqual(set(template_names()), set(TEMPLATE_HELP))
        self.assertEqual(set(template_names()), set(EXPECTED_DEPENDENCIES))

    def test_every_template_renders_compiles_and_has_valid_mod_info(self):
        sorter = _tools.mod_sorter()
        for template in template_names():
            with self.subTest(template=template):
                out = self.render(template)
                source = out / "my_mod" / "__init__.py" if template in PACKAGE_TEMPLATES else out / "my_mod.py"
                self.assertTrue(source.is_file(), source)
                for path in out.rglob("*.py"):
                    compile(path.read_text(encoding="utf-8"), str(path), "exec")
                info = sorter.get_mod_info(source)
                self.assertEqual(info["id"], "my_mod")
                self.assertEqual(sorter.parse_version(info["version"]), sorter.parse_version("0.1.0"))
                self.assertEqual(info["dependencies"], EXPECTED_DEPENDENCIES[template])
                for dependency in info["dependencies"]:
                    sorter.Requirement(dependency)
                for path in out.rglob("*"):
                    if path.is_file():
                        text = path.read_text(encoding="utf-8")
                        for token in ("{mod_id}", "{MOD_ID}", "{mod_title}", "{item_id}", "{run_command}",
                                      "{install_path}", "{output_dir}", "{common}"):
                            self.assertNotIn(token, text, f"{path} still has {token}")

    def test_readme_has_the_exact_run_command_for_the_install(self):
        for template in template_names():
            with self.subTest(template=template):
                out = self.render(template)
                readme = (out / "README.md").read_text(encoding="utf-8")
                game_file = "<game>.hl" if template == "basic" else "hlboot.dat"
                command = f'cd "{self.install.path}" && HLMOD_EXTRA_MODS="{out.resolve()}" ./run_hlmod.sh {game_file}'
                self.assertIn(command, readme)
                config = json.loads((out / "pyrightconfig.json").read_text())
                self.assertEqual(config["extraPaths"], [self.install.mods_dir])
                self.assertEqual(config["include"], ["my_mod" if template in PACKAGE_TEMPLATES else "my_mod.py"])

    def test_windows_readme_uses_the_batch_launcher(self):
        self.install = make_install(self.tmp.name, "Windows-mingw-Release")
        readme = (self.render("weapon") / "README.md").read_text(encoding="utf-8")
        self.assertIn("run_hlmod.bat hlboot.dat", readme)
        self.assertNotIn("run_hlmod.sh", readme)

    def test_weapon_item_id_is_a_valid_class_name(self):
        out = self.render("weapon", "my_cool_mod")
        source = (out / "my_cool_mod" / "__init__.py").read_text(encoding="utf-8")
        classes = [node.name for node in ast.parse(source).body if isinstance(node, ast.ClassDef)]
        self.assertEqual(classes, ["MyCoolModSword"])
        self.assertIn('weapons.define(', source)
        self.assertIn("console.command", source)
        self.assertTrue((out / "my_cool_mod" / "assets").is_dir())

    def test_patch_template_patch_parses_with_expect_and_edit_example(self):
        fmt = _tools.patch_format()
        out = self.render("patch")
        path = out / "my_mod" / "patches" / "example.hlpatch"
        spec = fmt.load(path, "my_mod")
        self.assertEqual(spec.id, "my_mod.example")
        self.assertRegex(spec.expect, r"^sha1:[0-9a-f]{40}$")
        self.assertIn("#   mode:       edit", path.read_text(encoding="utf-8"))

    def test_unknown_template_is_rejected_before_creating_anything(self):
        out = Path(self.tmp.name) / "nope"
        with self.assertRaisesRegex(ValueError, "unknown template"):
            scaffold("my_mod", self.install, out, "nope")
        self.assertFalse(out.exists())


def find_pyright():
    explicit = os.environ.get("HLMOD_PYRIGHT") or shutil.which("pyright")
    if explicit:
        return explicit
    cached = Path.home() / ".cache/uv/archive-v0/MF2w5b6_nIMjcVb2/bin/pyright"
    return str(cached) if cached.exists() else None


def find_game_mods():
    """A mods directory with generated game stubs (`stubs/en/Hero.pyi`), or None."""
    for candidate in (os.environ.get("HLMOD_STUB_MODS"), "/tmp/dcrun/mods"):
        if candidate and (Path(candidate) / "stubs" / "en" / "Hero.pyi").exists():
            return Path(candidate)
    return None


class PyrightTests(unittest.TestCase):
    """Type-check each rendered template; skipped when pyright (or, for the Dead Cells
    templates, a mods directory with generated Dead Cells stubs) is missing."""

    @classmethod
    def setUpClass(cls):
        cls.pyright = find_pyright()
        if cls.pyright is None:
            raise unittest.SkipTest("pyright is not available")
        cls.game_mods = find_game_mods()

    def test_rendered_templates_type_check(self):
        for template in template_names():
            with self.subTest(template=template), tempfile.TemporaryDirectory() as tmp:
                if template in NEEDS_GAME_STUBS and self.game_mods is None:
                    self.skipTest("no generated Dead Cells stubs (set HLMOD_STUB_MODS)")
                mods = self.game_mods or REPO / "mods"
                install = Install(path=tmp, mods_dir=str(mods), version="x", build_type="Linux-gcc-Release",
                                  installed_at="2025-01-01T00:00:00+00:00")
                out = Path(tmp) / "project"
                scaffold("my_mod", install, out, template)
                result = subprocess.run([self.pyright, "--outputjson", "--project", str(out)],
                                        capture_output=True, text=True, timeout=300)
                report = json.loads(result.stdout)
                errors = [d for d in report["generalDiagnostics"] if d["severity"] == "error"]
                self.assertEqual(errors, [], json.dumps(errors, indent=2))


if __name__ == "__main__":
    unittest.main()
