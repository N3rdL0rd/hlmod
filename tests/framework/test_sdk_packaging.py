"""`hlmod-sdk pack`, `install-mod`, `list-mods` and `remove-mod` against real hlmod modules
(the embedded mod sorter, the .hlpatch parser, heaps.pak), with a fake install directory."""

import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sdk"))
from hlmod_sdk import cli, modinstall, registry
from hlmod_sdk.modinstall import ModInstallError, install_mod, list_mods, read_ledger, remove_mod
from hlmod_sdk.pack import MANIFEST_NAME, PackError, inspect_project, pack, validate_manifest
from hlmod_sdk.registry import Install
from hlmod_sdk.scaffold import scaffold, template_names

PACKAGE_TEMPLATES = {"weapon", "patch"}


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def mod_source(mod_id: str, version: str = "1.0.0", dependencies=()) -> str:
    return f'MOD_INFO = {{"id": "{mod_id}", "version": "{version}", "dependencies": {list(dependencies)!r}}}\n'


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.game = self.root / "game"
        self.mods = self.game / "mods"
        write(self.mods / "modcore" / "__init__.py", mod_source("modcore", "0.2.0"))
        write(self.mods / "heaps" / "__init__.py", mod_source("heaps", "0.3.0", ["modcore>=0.2"]))
        write(self.mods / "dcmod" / "__init__.py", mod_source("dcmod", "0.2.0", ["modcore>=0.2", "heaps>=0.3"]))
        self.install = Install(path=str(self.game), mods_dir=str(self.mods), version="abc",
                               build_type="Linux-gcc-Release", installed_at="2025-01-01T00:00:00+00:00")

    def project(self, mod_id="demo", version="1.0.0", dependencies=(), package=False) -> Path:
        directory = self.root / f"project_{mod_id}_{version}"
        if package:
            write(directory / mod_id / "__init__.py", mod_source(mod_id, version, dependencies))
        else:
            write(directory / f"{mod_id}.py", mod_source(mod_id, version, dependencies))
        return directory

    def archive(self, mod_id="demo", version="1.0.0", dependencies=(), package=False) -> Path:
        return pack(self.project(mod_id, version, dependencies, package), self.root / f"{mod_id}-{version}.zip").path

    def mods_listing(self):
        return sorted(p.name for p in self.mods.iterdir())


class ValidationTests(Workspace):
    def problems(self, directory, **kwargs):
        with self.assertRaises(PackError) as caught:
            inspect_project(directory, **kwargs)
        return caught.exception.problems

    def test_ids_the_loader_would_skip_are_rejected_with_the_reason(self):
        for mod_id, expected in (("_hidden", "starts with an underscore"), ("3cool", "starting with a letter"),
                                 ("class", "Python keyword"), ("hlmod", "reserved")):
            directory = self.root / f"id_{mod_id}"
            write(directory / "holder.py", mod_source(mod_id))
            self.assertIn(expected, "\n".join(self.problems(directory)), mod_id)

    def test_underscore_module_file_is_reported_instead_of_silently_ignored(self):
        directory = self.root / "hidden"
        write(directory / "_hidden.py", mod_source("_hidden"))
        text = "\n".join(self.problems(directory))
        self.assertIn("_hidden.py: the loader skips modules whose names start with '_'", text)

    def test_reports_all_problems_at_once(self):
        directory = self.root / "bad"
        write(directory / "_Bad-Name.py", "")  # ignored by the loader (leading underscore)
        write(directory / "wrongname.py", 'MOD_INFO = {"id": "bad id", "version": "one", "dependencies": ["dcmod>=x", "modcore>=0.2", "modcore<9"]}\n')
        text = "\n".join(self.problems(directory))
        for expected in ("not a valid id", "must match the module file name", "invalid version", "MOD_INFO.dependencies: invalid version",
                         "'modcore' is listed twice"):
            self.assertIn(expected, text)

    def test_missing_version_and_syntax_error(self):
        directory = self.root / "p"
        write(directory / "demo" / "__init__.py", 'MOD_INFO = {"id": "demo"}\n')
        write(directory / "demo" / "broken.py", "def (:\n")
        text = "\n".join(self.problems(directory))
        self.assertIn("MOD_INFO.version is required", text)
        self.assertIn("demo/broken.py:1: syntax error", text)

    def test_non_literal_mod_info_and_no_mod(self):
        directory = self.root / "p"
        write(directory / "demo.py", 'MOD_INFO = dict(id="demo")\n')
        self.assertIn("MOD_INFO must be a literal dictionary", "\n".join(self.problems(directory)))
        empty = self.root / "empty"
        write(empty / "readme.py", "x = 1\n")
        self.assertIn("no mod found", "\n".join(self.problems(empty)))

    def test_junk_files_are_reported_or_stripped(self):
        directory = self.project("demo", package=True)
        write(directory / "demo" / "__pycache__" / "x.cpython-312.pyc", "")
        write(directory / "demo" / "notes.txt~", "")
        write(directory / "demo" / ".swp", "")
        text = "\n".join(self.problems(directory))
        self.assertIn("demo/__pycache__", text)
        self.assertIn("demo/notes.txt~", text)
        project = inspect_project(directory, strip=True)
        self.assertEqual([name for name, _ in project.files], ["demo/__init__.py"])

    def test_symlinks_are_refused(self):
        directory = self.project("demo", package=True)
        os.symlink(self.root, directory / "demo" / "link")
        self.assertIn("symbolic links", "\n".join(self.problems(directory)))

    def test_bad_patch_is_reported_with_its_location(self):
        directory = self.project("demo", package=True)
        write(directory / "demo" / "patches" / "oops.hlpatch", "id: demo.x\ntarget: a.b\nexpect: nope\n---\n.ops\n  Ret reg0\n")
        write(directory / "demo" / "other" / "stray.hlpatch", "")
        text = "\n".join(self.problems(directory))
        self.assertIn("oops.hlpatch", text)
        self.assertIn("expect must look like", text)
        self.assertIn("patches are only loaded from demo/patches/*.hlpatch", text)

    def test_edit_mode_patch_is_parsed_with_its_steps(self):
        directory = self.project("demo", package=True)
        write(directory / "demo" / "patches" / "edit.hlpatch",
              "id: demo.edit\ntarget: a.b\nmode: edit\n---\nmatch: Float $r, 30.0\nreplace operand 1 with 60.0\n")
        self.assertEqual(inspect_project(directory).mod_id, "demo")
        write(directory / "demo" / "patches" / "edit.hlpatch",
              "id: demo.edit\ntarget: a.b\nmode: edit\n---\nfrobnicate everything\n")
        self.assertIn("edit.hlpatch", "\n".join(self.problems(directory)))

    def test_duplicate_patch_ids(self):
        directory = self.project("demo", package=True)
        body = "id: demo.same\ntarget: a.b\n---\n.ops\n    Ret reg0\n"
        write(directory / "demo" / "patches" / "a.hlpatch", body)
        write(directory / "demo" / "patches" / "b.hlpatch", body)
        self.assertIn("also used by", "\n".join(self.problems(directory)))

    def test_several_mods_need_a_selection(self):
        directory = self.root / "multi"
        write(directory / "one.py", mod_source("one"))
        write(directory / "two.py", mod_source("two"))
        self.assertIn("--mod", "\n".join(self.problems(directory)))
        self.assertEqual(inspect_project(directory, mod="two").mod_id, "two")

    def test_output_inside_the_package_is_refused(self):
        directory = self.project("demo", package=True)
        with self.assertRaises(PackError):
            pack(directory, directory / "demo" / "out.zip")


class ToolLocationTests(Workspace):
    """Without a checkout (a installed wheel) the patch parser comes from the target install."""

    def test_patches_are_validated_from_the_install_when_there_is_no_checkout(self):
        import shutil
        directory = self.project("demo", package=True)
        write(directory / "demo" / "patches" / "bad.hlpatch", "id: demo.x\ntarget: a.b\n---\n")
        with patch("hlmod_sdk._tools.repo_roots", return_value=[]):
            result = pack(directory, self.root / "a.zip")
            self.assertTrue(any("patches were not validated" in w for w in result.warnings))
            shutil.copytree(ROOT / "mods" / "modcore" / "_patches", self.mods / "modcore" / "_patches",
                            ignore=shutil.ignore_patterns("__pycache__"))
            with self.assertRaisesRegex(PackError, "bad.hlpatch.*body is empty"):
                pack(directory, self.root / "b.zip", mods_dir=self.mods)


class PackTests(Workspace):
    def test_templates_pack_to_archives_whose_manifest_matches_the_file_hashes(self):
        import hashlib
        for template in template_names():
            with self.subTest(template=template):
                project = self.root / f"t_{template}"
                scaffold("my_mod", self.install, project, template)
                result = pack(project, self.root / f"{template}.hlmod.zip", mods_dir=self.mods)
                self.assertEqual(result.warnings, [])
                with zipfile.ZipFile(result.path) as archive:
                    manifest = json.loads(archive.read(MANIFEST_NAME))
                    self.assertEqual(validate_manifest(manifest), [])
                    self.assertEqual(manifest["id"], "my_mod")
                    self.assertEqual(manifest["version"], "0.1.0")
                    self.assertEqual(manifest["pack_tool"]["name"], "hlmod-sdk")
                    names = {name for name in archive.namelist() if name != MANIFEST_NAME}
                    self.assertEqual(names, set(manifest["files"]))
                    for name, entry in manifest["files"].items():
                        data = archive.read(name)
                        self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"])
                        self.assertEqual(len(data), entry["size"])
                    self.assertFalse(any("README.md" in n or "pyrightconfig" in n for n in names))
                    if template in PACKAGE_TEMPLATES:
                        self.assertIn("my_mod/__init__.py", names)
                    else:
                        self.assertIn("my_mod.py", names)

    def test_manifest_fields(self):
        directory = self.root / "p"
        write(directory / "demo.py",
              'MOD_INFO = {"id": "demo", "name": "Demo Mod", "version": "2.1.0rc1", "description": "d", '
              '"authors": ["A", "B"], "license": "MIT", "dependencies": ["dcmod>=0.2", "?extra", "hlmod>=0.1.0,<1"]}\n')
        digest = "ab" * 32
        result = pack(directory, self.root / "demo.zip", builds=[digest])
        manifest = result.manifest
        self.assertEqual((manifest["name"], manifest["description"], manifest["authors"], manifest["license"]),
                         ("Demo Mod", "d", ["A", "B"], "MIT"))
        self.assertEqual(manifest["hlmod"], ">=0.1.0,<1")
        self.assertEqual(manifest["builds"], [digest])
        self.assertEqual(manifest["dependencies"], ["dcmod>=0.2", "?extra", "hlmod>=0.1.0,<1"])
        with self.assertRaisesRegex(PackError, "sha256"):
            pack(directory, self.root / "x.zip", builds=["nothex"])

    def test_default_output_name_and_determinism(self):
        directory = self.project("demo", "1.2.3")
        cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, cwd)
        first = pack(directory)
        self.assertEqual(first.path.name, "demo-1.2.3.hlmod.zip")
        data = first.path.read_bytes()
        self.assertEqual(pack(directory, self.root / "again.zip").path.read_bytes(), data)

    def test_pak_option_builds_res_pak_from_assets(self):
        from hlmod_sdk._tools import pak_module
        directory = self.project("demo", package=True)
        write(directory / "demo" / "assets" / "sfx" / "hit.wav", "RIFF")
        result = pack(directory, self.root / "demo.zip", pak=True)
        self.assertIn("demo/res.pak", result.manifest["files"])
        self.assertIn("demo/assets/sfx/hit.wav", result.manifest["files"])
        with zipfile.ZipFile(result.path) as archive:
            pak_file = self.root / "extracted.pak"
            pak_file.write_bytes(archive.read("demo/res.pak"))
        with pak_module().PakFile.open(pak_file) as pak:
            self.assertEqual(pak.read("sfx/hit.wav"), b"RIFF")

    def test_pak_option_errors(self):
        with self.assertRaisesRegex(PackError, "single-file|package mod"):
            pack(self.project("demo"), self.root / "a.zip", pak=True)
        with self.assertRaisesRegex(PackError, "assets"):
            pack(self.project("other", package=True), self.root / "b.zip", pak=True)

    def test_cli_reports_every_problem(self):
        directory = self.root / "bad"
        write(directory / "demo.py", 'MOD_INFO = {"id": "demo", "dependencies": ["x>>1"]}\n')
        err = io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["pack", str(directory), "-o", str(self.root / "o.zip")])
        self.assertEqual(code, 1)
        self.assertIn("2 problem(s)", err.getvalue())
        self.assertFalse((self.root / "o.zip").exists())


class InstallTests(Workspace):
    def test_install_file_and_package_then_list_and_remove(self):
        result = install_mod(self.archive("single"), self.mods)
        self.assertEqual((result.mod_id, result.version, result.replaced), ("single", "1.0.0", None))
        install_mod(self.archive("pkg", package=True), self.mods)
        self.assertEqual(self.mods_listing(), [".hlmod-installed.json", "dcmod", "heaps", "modcore", "pkg", "single.py"])
        rows = {row.mod_id: row for row in list_mods(self.mods)}
        self.assertTrue(rows["single"].managed)
        self.assertFalse(rows["dcmod"].managed)
        self.assertEqual(read_ledger(self.mods)["pkg"]["path"], "pkg")
        remove_mod(self.mods, "single")
        remove_mod(self.mods, "pkg")
        self.assertEqual(self.mods_listing(), [".hlmod-installed.json", "dcmod", "heaps", "modcore"])
        self.assertEqual(read_ledger(self.mods), {})

    def test_install_from_unpacked_directory_and_project(self):
        archive = self.archive("unpacked", package=True)
        unpacked = self.root / "unpacked_dir"
        with zipfile.ZipFile(archive) as z:
            z.extractall(unpacked)
        install_mod(unpacked, self.mods)
        self.assertIn("unpacked", self.mods_listing())
        install_mod(self.project("fromsrc"), self.mods)
        self.assertIn("fromsrc.py", self.mods_listing())
        write(unpacked / "unpacked" / "extra.py", "x = 1\n")
        with self.assertRaisesRegex(ModInstallError, "not listed in the manifest"):
            install_mod(unpacked, self.mods, force=True)

    def test_missing_dependency_is_a_clear_error_and_installs_nothing(self):
        archive = self.archive("needy", dependencies=["absent>=1", "dcmod>=0.2"])
        with self.assertRaises(ModInstallError) as caught:
            install_mod(archive, self.mods)
        message = str(caught.exception)
        self.assertIn("requirements are not met", message)
        self.assertIn("needs absent>=1 which is not installed", message)
        self.assertEqual(self.mods_listing(), ["dcmod", "heaps", "modcore"])

    def test_dependency_version_conflict(self):
        archive = self.archive("needy", dependencies=["dcmod>=0.5"])
        with self.assertRaisesRegex(ModInstallError, r"needs dcmod>=0.5 but dcmod 0.2.0 is installed"):
            install_mod(archive, self.mods)

    def test_optional_dependency_with_wrong_version_is_only_a_note(self):
        result = install_mod(self.archive("soft", dependencies=["?dcmod>=9"]), self.mods)
        self.assertTrue(any("optional dependency not used" in note for note in result.notes))

    def test_hlmod_constraint(self):
        archive = self.archive("hl", dependencies=["hlmod>=0.1"])
        with self.assertRaisesRegex(ModInstallError, "needs hlmod>=0.1 but hlmod 0.0.9 is installed"):
            install_mod(archive, self.mods, hlmod_version="0.0.9")
        result = install_mod(archive, self.mods, hlmod_version="0.2")
        self.assertEqual(result.notes, [])
        result = install_mod(archive, self.mods, force=True)
        self.assertTrue(any("hlmod>=0.1 is not checked" in note for note in result.notes))

    def test_upgrade_requires_force_and_checks_dependents(self):
        install_mod(self.archive("lib", "1.0.0"), self.mods)
        install_mod(self.archive("app", dependencies=["lib<2"]), self.mods)
        newer = self.archive("lib", "2.0.0")
        with self.assertRaisesRegex(ModInstallError, "already installed .*--force"):
            install_mod(newer, self.mods)
        with self.assertRaisesRegex(ModInstallError, r"(?s)mod 'app' 1.0.0.*needs lib<2 but lib 2.0.0 is installed"):
            install_mod(newer, self.mods, force=True)
        self.assertIn("1.0.0", (self.mods / "lib.py").read_text())
        compatible = self.archive("lib", "1.5.0")
        result = install_mod(compatible, self.mods, force=True)
        self.assertEqual(result.replaced, "1.0.0")
        self.assertIn("1.5.0", (self.mods / "lib.py").read_text())
        self.assertEqual(read_ledger(self.mods)["lib"]["version"], "1.5.0")

    def test_same_version_reinstall_is_allowed_but_foreign_mods_are_protected(self):
        archive = self.archive("again")
        install_mod(archive, self.mods)
        install_mod(archive, self.mods)  # idempotent: same version, ours
        write(self.mods / "handmade.py", mod_source("handmade"))
        with self.assertRaisesRegex(ModInstallError, "not installed by hlmod-sdk"):
            install_mod(self.archive("handmade"), self.mods)
        write(self.mods / "other_file.py", mod_source("elsewhere"))
        with self.assertRaisesRegex(ModInstallError, "already provided by other_file"):
            install_mod(self.archive("elsewhere"), self.mods, force=True)
        self.assertEqual((self.mods / "handmade.py").read_text(), mod_source("handmade"))

    def test_switching_between_file_and_package_form_replaces_the_old_one(self):
        install_mod(self.archive("shape", "1.0.0"), self.mods)
        install_mod(self.archive("shape", "1.1.0", package=True), self.mods, force=True)
        self.assertIn("shape", self.mods_listing())
        self.assertNotIn("shape.py", self.mods_listing())

    def malicious(self, name, data=b"x = 1\n", mode=None, manifest_files=None):
        path = self.root / "evil.zip"
        digest = __import__("hashlib").sha256(data).hexdigest()
        manifest = {"schema_version": 1, "id": "evil", "version": "1.0.0", "kind": "package", "dependencies": [],
                    "files": manifest_files or {name: {"sha256": digest, "size": len(data)}}}
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(MANIFEST_NAME, json.dumps(manifest))
            info = zipfile.ZipInfo(name)
            if mode is not None:
                info.external_attr = mode << 16
            z.writestr(info, data)
        return path

    def test_zip_slip_and_absolute_paths_are_rejected(self):
        outside = self.root / "outside.txt"
        for name in ("evil/../../outside.txt", "../outside.txt", "/tmp/hlmod-evil.txt", "evil\\..\\x.py", "C:/x.py"):
            with self.subTest(name=name):
                manifest_files = {name: {"sha256": "0" * 64, "size": 6}}
                with self.assertRaises(ModInstallError):
                    install_mod(self.malicious(name, manifest_files=manifest_files), self.mods)
                self.assertFalse(outside.exists())
                self.assertEqual(self.mods_listing(), ["dcmod", "heaps", "modcore"])

    def test_files_outside_the_mod_are_rejected(self):
        with self.assertRaisesRegex(ModInstallError, "outside"):
            install_mod(self.malicious("modcore/__init__.py"), self.mods)
        self.assertEqual(self.mods_listing(), ["dcmod", "heaps", "modcore"])

    def test_symlinks_in_archives_are_rejected(self):
        with self.assertRaisesRegex(ModInstallError, "symbolic link"):
            install_mod(self.malicious("evil/__init__.py", b"/etc/passwd", mode=0o120777), self.mods)
        self.assertEqual(self.mods_listing(), ["dcmod", "heaps", "modcore"])

    def test_tampered_content_hash_mismatch(self):
        good = self.archive("tamper")
        tampered = self.root / "tampered.zip"
        with zipfile.ZipFile(good) as source, zipfile.ZipFile(tampered, "w") as target:
            for item in source.infolist():
                data = source.read(item)
                if item.filename == "tamper.py":
                    data = data.replace(b"1.0.0", b"1.0.1")
                target.writestr(item, data)
        with self.assertRaisesRegex(ModInstallError, "does not match the manifest"):
            install_mod(tampered, self.mods)
        self.assertEqual(self.mods_listing(), ["dcmod", "heaps", "modcore"])

    def test_missing_manifest_and_bad_zip(self):
        bare = self.root / "bare.zip"
        with zipfile.ZipFile(bare, "w") as z:
            z.writestr("x.py", "")
        with self.assertRaisesRegex(ModInstallError, "hlmod-mod.json is missing"):
            install_mod(bare, self.mods)
        junk = write(self.root / "junk.zip", "not a zip")
        with self.assertRaisesRegex(ModInstallError, "not a zip"):
            install_mod(junk, self.mods)
        with self.assertRaisesRegex(ModInstallError, "does not exist"):
            install_mod(self.root / "nowhere", self.mods)

    def test_failed_install_leaves_no_partial_files_and_restores_the_old_mod(self):
        install_mod(self.archive("atomic", "1.0.0", package=True), self.mods)
        before = {p.relative_to(self.mods).as_posix(): p.read_bytes() for p in self.mods.rglob("*") if p.is_file()}
        newer = self.archive("atomic", "1.1.0", package=True)
        with patch.object(modinstall, "_write_ledger", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                install_mod(newer, self.mods, force=True)
        after = {p.relative_to(self.mods).as_posix(): p.read_bytes() for p in self.mods.rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        self.assertEqual(self.mods_listing(), [".hlmod-installed.json", "atomic", "dcmod", "heaps", "modcore"])
        fresh = self.archive("fresh", package=True)
        with patch.object(modinstall, "_write_ledger", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                install_mod(fresh, self.mods)
        self.assertNotIn("fresh", self.mods_listing())

    def test_failure_while_extracting_cleans_the_staging_directory(self):
        archive = self.archive("half", package=True)
        with patch.object(modinstall, "_verify", side_effect=ModInstallError("boom")):
            with self.assertRaises(ModInstallError):
                install_mod(archive, self.mods)
        self.assertEqual(self.mods_listing(), ["dcmod", "heaps", "modcore"])

    def test_remove_mod_refuses_unmanaged_and_required_mods(self):
        with self.assertRaisesRegex(ModInstallError, "was not installed by hlmod-sdk"):
            remove_mod(self.mods, "dcmod")
        install_mod(self.archive("base"), self.mods)
        install_mod(self.archive("top", dependencies=["base"]), self.mods)
        with self.assertRaisesRegex(ModInstallError, "required by top"):
            remove_mod(self.mods, "base")
        self.assertTrue((self.mods / "base.py").exists())
        remove_mod(self.mods, "base", force=True)
        self.assertFalse((self.mods / "base.py").exists())

    def test_remove_never_follows_a_tampered_ledger(self):
        install_mod(self.archive("victim"), self.mods)
        ledger = read_ledger(self.mods)
        ledger["victim"]["path"] = "../game"
        (self.mods / ".hlmod-installed.json").write_text(json.dumps({"schema_version": 1, "mods": ledger}))
        with self.assertRaisesRegex(ModInstallError, "refusing"):
            remove_mod(self.mods, "victim")
        self.assertTrue(self.game.exists())

    def test_corrupt_ledger_is_not_overwritten(self):
        write(self.mods / ".hlmod-installed.json", "{nope")
        with self.assertRaisesRegex(ModInstallError, "corrupt"):
            install_mod(self.archive("x"), self.mods)
        self.assertEqual((self.mods / ".hlmod-installed.json").read_text(), "{nope")

    def test_hlmod_extra_mods_does_not_leak_into_the_check(self):
        extra = self.root / "extra"
        write(extra / "ghost.py", mod_source("ghost"))
        before = list(sys.path)
        with patch.dict(os.environ, {"HLMOD_EXTRA_MODS": str(extra)}):
            with self.assertRaisesRegex(ModInstallError, "needs ghost"):
                install_mod(self.archive("spooked", dependencies=["ghost"]), self.mods)
            self.assertEqual(os.environ["HLMOD_EXTRA_MODS"], str(extra))
        self.assertEqual(sys.path, before)


class CliTests(Workspace):
    def setUp(self):
        super().setUp()
        self.registry_file = self.root / "installs.json"
        self.registry_file.write_text(json.dumps({"schema_version": 1, "installs": {
            str(self.game): {"mods_dir": str(self.mods), "version": "abc", "build_type": "Linux-gcc-Release",
                             "installed_at": "2025-01-01T00:00:00+00:00"}}}))
        patcher = patch("hlmod_sdk.registry.registry_path", return_value=self.registry_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_pack_install_list_remove_round_trip(self):
        project = self.root / "proj"
        scaffold("my_weapon", self.install, project, "weapon")
        archive = self.root / "w.hlmod.zip"
        code, out, err = self.run_cli("pack", str(project), "-o", str(archive))
        self.assertEqual((code, err), (0, ""), out)
        code, out, err = self.run_cli("install-mod", str(archive))
        self.assertEqual(code, 0, err)
        self.assertIn("Installed my_weapon 0.1.0", out)
        code, out, _ = self.run_cli("list-mods")
        self.assertIn("my_weapon 0.1.0", out)
        self.assertIn("dcmod 0.2.0", out)
        self.assertIn("not installed by hlmod-sdk", out)
        code, _, err = self.run_cli("install-mod", str(archive), "--install", str(self.game))
        self.assertEqual(code, 0, err)
        code, out, _ = self.run_cli("remove-mod", "my_weapon")
        self.assertEqual(code, 0)
        self.assertFalse((self.mods / "my_weapon").exists())

    def test_install_mod_error_exit_code_and_pack_install_after(self):
        archive = self.archive("needy", dependencies=["nothere"])
        code, _, err = self.run_cli("install-mod", str(archive))
        self.assertEqual(code, 1)
        self.assertIn("needs nothere which is not installed", err)
        project = self.project("later")
        code, out, err = self.run_cli("pack", str(project), "-o", str(self.root / "l.zip"), "--install-after")
        self.assertEqual(code, 0, err)
        self.assertTrue((self.mods / "later.py").exists())

    def test_no_registered_install(self):
        self.registry_file.write_text(json.dumps({"schema_version": 1, "installs": {}}))
        code, _, err = self.run_cli("install-mod", str(self.archive()))
        self.assertEqual(code, 1)
        self.assertIn("no hlmod installs are registered", err)

    def test_new_prefixes_a_digit_name_and_prints_the_id(self):
        out_dir = self.root / "cool"
        code, out, err = self.run_cli("new", "3cool", "--dir", str(out_dir))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Mod id: m_3cool", out)
        self.assertTrue((out_dir / "m_3cool.py").is_file())
        code, out, err = self.run_cli("pack", str(out_dir), "-o", str(self.root / "cool.zip"))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Packed m_3cool", out)

    def test_new_rejects_a_name_without_usable_characters(self):
        code, _, err = self.run_cli("new", "!!!", "--dir", str(self.root / "bang"))
        self.assertEqual(code, 1)
        self.assertIn("does not contain a usable identifier", err)

    @unittest.skipIf(os.name == "nt", "the fake launcher is a shell script")
    def test_install_mod_checks_hlmod_against_the_runtime_of_the_install(self):
        launcher = write(self.game / "run_hlmod.sh", '#!/bin/sh\n[ "$1" = "--hlmod-version" ] && echo 0.1.0\n')
        launcher.chmod(0o755)
        archive = self.archive("needs_new", dependencies=["hlmod>=0.2"])
        code, _, err = self.run_cli("install-mod", str(archive))
        self.assertEqual(code, 1)
        self.assertIn("needs hlmod>=0.2 but hlmod 0.1.0 is installed", err)
        ok = self.archive("needs_old", dependencies=["hlmod>=0.0.1"])
        code, _, err = self.run_cli("install-mod", str(ok))
        self.assertEqual((code, err), (0, ""))
        code, _, err = self.run_cli("install-mod", str(archive), "--hlmod-version", "0.3")
        self.assertEqual((code, err), (0, ""))

    def test_install_mod_falls_back_to_the_recorded_version_then_to_a_note(self):
        archive = self.archive("needs_new", dependencies=["hlmod>=0.2"])
        code, _, err = self.run_cli("install-mod", str(archive))
        self.assertEqual(code, 0)
        self.assertIn("not checked", err)
        self.registry_file.write_text(json.dumps({"schema_version": 1, "installs": {
            str(self.game): {"mods_dir": str(self.mods), "version": "abc", "build_type": "Linux-gcc-Release",
                             "hlmod_version": "0.1.0", "installed_at": "2025-01-01T00:00:00+00:00"}}}))
        code, _, err = self.run_cli("install-mod", str(self.archive("needs_newer", dependencies=["hlmod>=0.2"])))
        self.assertEqual(code, 1)
        self.assertIn("hlmod 0.1.0 is installed", err)

    def test_new_accepts_template_and_rejects_unknown(self):
        out_dir = self.root / "hooked"
        code, _, err = self.run_cli("new", "hooked", "--template", "hook", "--dir", str(out_dir))
        self.assertEqual(code, 0, err)
        self.assertIn("postfix_hook", (out_dir / "hooked.py").read_text())
        code, _, err = self.run_cli("new", "x", "--template", "nope", "--dir", str(self.root / "x"))
        self.assertEqual(code, 1)
        self.assertIn("unknown template", err)


if __name__ == "__main__":
    unittest.main()
