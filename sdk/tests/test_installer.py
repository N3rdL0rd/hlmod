import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import requests

from hlmod_sdk import installer


@unittest.skipIf(os.name == "nt", "the fake launcher is a shell script")
class RuntimeVersionTests(unittest.TestCase):
    def launcher(self, body):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "run_hlmod.sh"
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
        return directory.name

    def test_reads_the_last_line_of_the_flag_output(self):
        game = self.launcher('[ "$1" = "--hlmod-version" ] && echo 0.1.0\n')
        self.assertEqual(installer.read_runtime_version(game), "0.1.0")

    def test_prerelease_version_is_accepted(self):
        game = self.launcher("echo 0.2.0rc1\n")
        self.assertEqual(installer.read_runtime_version(game), "0.2.0rc1")

    def test_runtime_without_the_flag_gives_none(self):
        # an older runtime prints its usage text and exits 1
        game = self.launcher("echo 'HL/JIT 1.15.0'; echo '  Usage: hl <file>'; exit 1\n")
        self.assertIsNone(installer.read_runtime_version(game))
        self.assertIsNone(installer.read_runtime_version(self.launcher("echo not-a-version\n")))

    def test_missing_launcher_and_hung_launcher_give_none(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertIsNone(installer.read_runtime_version(empty))
        self.assertIsNone(installer.read_runtime_version(self.launcher("sleep 5\n"), timeout=0.2))


class RunSelectionTests(unittest.TestCase):
    def test_picks_first_successful_match_not_last(self):
        callbacks = installer.InstallCallbacks()
        fake_response = MagicMock()
        fake_response.raise_for_status = lambda: None
        fake_response.json.return_value = {
            "workflow_runs": [
                {"name": "Nightly Build", "conclusion": "success", "id": 999},  # newest
                {"name": "Nightly Build", "conclusion": "success", "id": 111},  # older re-run
            ]
        }
        with patch("hlmod_sdk.installer.requests.get", return_value=fake_response):
            _, run_id = installer.resolve_run_id("abc123", callbacks)
        self.assertEqual(run_id, 999)

    def test_no_successful_run_raises_install_error(self):
        callbacks = installer.InstallCallbacks()
        fake_response = MagicMock()
        fake_response.raise_for_status = lambda: None
        fake_response.json.return_value = {"workflow_runs": []}
        with patch("hlmod_sdk.installer.requests.get", return_value=fake_response):
            with self.assertRaises(installer.InstallError):
                installer.resolve_run_id("abc123", callbacks)

    def test_network_failure_raises_install_error(self):
        callbacks = installer.InstallCallbacks()
        bad_response = MagicMock()
        bad_response.raise_for_status.side_effect = requests.RequestException("boom")
        with patch("hlmod_sdk.installer.requests.get", return_value=bad_response):
            with self.assertRaises(installer.InstallError):
                installer.resolve_run_id("latest", callbacks)


class CancellationTests(unittest.TestCase):
    def test_check_cancelled_raises_install_cancelled(self):
        callbacks = installer.InstallCallbacks(should_cancel=lambda: True)
        with self.assertRaises(installer.InstallCancelled):
            callbacks.check_cancelled()

    def test_install_raises_cancelled_before_any_network_call(self):
        callbacks = installer.InstallCallbacks(should_cancel=lambda: True)
        with self.assertRaises(installer.InstallCancelled):
            installer.install("/tmp", "Linux-gcc-Release", callbacks=callbacks)


def write_pe(path: str, machine: int) -> None:
    """Minimal PE image header: MZ stub, e_lfanew, PE signature, machine."""
    header = bytearray(0x48)
    header[0:2] = b"MZ"
    header[0x3C:0x40] = (0x40).to_bytes(4, "little")
    header[0x40:0x44] = b"PE\0\0"
    header[0x44:0x46] = machine.to_bytes(2, "little")
    with open(path, "wb") as handle:
        handle.write(header)


def write_elf(path: str, elf_class: int) -> None:
    header = bytearray(0x10)
    header[0:4] = b"\x7fELF"
    header[4] = elf_class
    with open(path, "wb") as handle:
        handle.write(header)


class DetectTweaksTests(unittest.TestCase):
    def test_sdl_detected_regardless_of_platform(self):
        with tempfile.TemporaryDirectory() as d:
            write_pe(os.path.join(d, "sdl.hdll"), 0x8664)
            tweaks = installer.detect_tweaks(d)
            self.assertIn(installer.Tweak.USE_EXISTING_SDL, tweaks)

    def test_32_bit_library_is_not_reused(self):
        with tempfile.TemporaryDirectory() as d:
            write_pe(os.path.join(d, "sdl.hdll"), 0x014C)  # i386
            self.assertNotIn(installer.Tweak.USE_EXISTING_SDL, installer.detect_tweaks(d))

    def test_elf_class_decides_reuse_on_posix(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sdl.hdll")
            write_elf(path, 1)  # ELFCLASS32
            self.assertFalse(installer.is_reusable_native(path))
            write_elf(path, 2)  # ELFCLASS64
            self.assertTrue(installer.is_reusable_native(path))

    def test_no_hints_means_no_tweaks(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(installer.detect_tweaks(d), [])


class InstallFilesTests(unittest.TestCase):
    def _make_extract_dir(self, base: str) -> str:
        extract_dir = os.path.join(base, "hlmod")
        ex_mods = os.path.join(extract_dir, "mods")
        os.makedirs(ex_mods)
        for name in ("hl", "hl.bin"):
            open(os.path.join(extract_dir, name), "w").close()
        for name in ("hlobj.py", "hlobj.pyi", "hlvalues.py", "hlmod.pyi"):
            open(os.path.join(ex_mods, name), "w").close()
        for package in ("modcore", "heaps"):
            os.makedirs(os.path.join(ex_mods, package))
            open(os.path.join(ex_mods, package, "__init__.py"), "w").close()
        os.makedirs(os.path.join(ex_mods, "_vendor", "crashlink"))
        open(os.path.join(ex_mods, "_vendor", "crashlink", "__init__.py"), "w").close()
        return extract_dir

    def test_preserves_pre_existing_user_mods(self):
        with tempfile.TemporaryDirectory() as d:
            mods_dir = os.path.join(d, "mods")
            os.makedirs(mods_dir)
            with open(os.path.join(mods_dir, "my_custom_mod.py"), "w") as f:
                f.write('MOD_INFO = {"id": "custom"}')
            extract_dir = self._make_extract_dir(d)

            installer.install_files(d, extract_dir, [])

            installed = sorted(os.listdir(mods_dir))
            self.assertIn("my_custom_mod.py", installed)
            for name in ("hlobj.py", "hlobj.pyi", "hlvalues.py", "hlmod.pyi", "modcore", "heaps"):
                self.assertIn(name, installed)

    def test_reinstall_still_preserves_user_mods(self):
        with tempfile.TemporaryDirectory() as d:
            mods_dir = os.path.join(d, "mods")
            os.makedirs(mods_dir)
            with open(os.path.join(mods_dir, "my_custom_mod.py"), "w") as f:
                f.write('MOD_INFO = {"id": "custom"}')
            extract_dir = self._make_extract_dir(d)

            installer.install_files(d, extract_dir, [])
            installer.install_files(d, extract_dir, [])  # simulate an update

            self.assertIn("my_custom_mod.py", os.listdir(mods_dir))

    def test_no_base_mods_skips_framework_but_keeps_hlmod_pyi(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "mods"))
            extract_dir = self._make_extract_dir(d)

            installer.install_files(d, extract_dir, [installer.Tweak.NO_BASE_MODS])

            installed = set(os.listdir(os.path.join(d, "mods")))
            self.assertNotIn("hlobj.py", installed)
            self.assertNotIn("modcore", installed)
            self.assertIn("hlmod.pyi", installed)
            self.assertTrue(os.path.exists(os.path.join(d, "mods", "_vendor", "crashlink", "__init__.py")))

    def test_ships_crashlink_for_the_sdk(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "mods"))
            installer.install_files(d, self._make_extract_dir(d), [])
            self.assertTrue(os.path.exists(os.path.join(d, "mods", "_vendor", "crashlink", "__init__.py")))

    def test_writes_platform_launch_script(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "mods"))
            extract_dir = self._make_extract_dir(d)
            installer.install_files(d, extract_dir, [])
            if os.name == "posix":
                self.assertTrue(os.path.exists(os.path.join(d, "run_hlmod.sh")))
            else:
                self.assertTrue(os.path.exists(os.path.join(d, "run_hlmod.bat")))


@unittest.skipUnless(os.name == "nt", "runs cmd.exe")
class WindowsLauncherTests(unittest.TestCase):
    def test_reports_a_missing_lib_from_a_path_with_spaces_and_parentheses(self):
        # `%~dp0` under "Program Files (x86)" contains a ")" that closed the
        # `if not exist ... (` block early, so cmd aborted with
        # "<...> was unexpected at this time." instead of the error message.
        with tempfile.TemporaryDirectory() as d:
            game = Path(d) / "Program Files (x86)" / "Steam" / "steamapps" / "common" / "Dead Cells"
            game.mkdir(parents=True)
            (game / "run_hlmod.bat").write_text(installer.LAUNCH_SCRIPT_WINDOWS)
            result = subprocess.run(["cmd", "/c", "run_hlmod.bat"], cwd=game, capture_output=True, text=True)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            self.assertIn(str(game / "hlmod" / "Lib"), output)
            self.assertNotIn("unexpected at this time", output)


class InstallEndToEndTests(unittest.TestCase):
    """Exercises `install()` with the network mocked, verifying the full
    pipeline wires callbacks/tweaks/registry recording together correctly."""

    def test_full_install_records_registry_entry(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as reg_dir:
            reg_path = Path(reg_dir) / "installs.json"

            def fake_extract(zip_path, directory, callbacks):
                extract_dir = os.path.join(directory, "hlmod")
                ex_mods = os.path.join(extract_dir, "mods")
                os.makedirs(ex_mods)
                for name in ("hl", "hl.bin"):
                    open(os.path.join(extract_dir, name), "w").close()
                for name in ("hlobj.py", "hlobj.pyi", "hlvalues.py", "hlmod.pyi"):
                    open(os.path.join(ex_mods, name), "w").close()
                os.makedirs(os.path.join(ex_mods, "modcore"))
                open(os.path.join(ex_mods, "modcore", "__init__.py"), "w").close()
                return extract_dir

            with patch.object(installer, "resolve_run_id", return_value=("deadbeef", 123)), \
                 patch.object(installer, "download", return_value="/fake.zip"), \
                 patch.object(installer, "extract", side_effect=fake_extract), \
                 patch("hlmod_sdk.registry.registry_path", return_value=reg_path):
                installer.install(d, "Linux-gcc-Release", auto_detect=True)

            from hlmod_sdk.registry import list_installs
            installs = list_installs(reg_path)
            self.assertEqual(len(installs), 1)
            self.assertEqual(installs[0].version, "deadbeef")
            self.assertEqual(installs[0].build_type, "Linux-gcc-Release")


if __name__ == "__main__":
    unittest.main()
