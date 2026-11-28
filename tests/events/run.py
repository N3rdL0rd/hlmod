"""Run core-library event broadcast and mod lifecycle regressions on custom Haxe."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def main() -> None:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hl", type=Path, default=root / "hlmod-hl/build/bin/hl")
    parser.add_argument("--haxe", default="haxe")
    args = parser.parse_args()
    fixture = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="hlmod-events-") as temporary:
        work = Path(temporary)
        mods = work / "mods"
        mods.mkdir()
        for name in ("hlobj.py", "hlvalues.py"):
            shutil.copy2(root / "mods" / name, mods / name)
        shutil.copytree(root / "mods/modcore", mods / "modcore", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("fixture_core.py", "plugin_a.py", "plugin_b.py", "zz_controller.py"):
            shutil.copy2(fixture / name, mods / name)
        bytecode = work / "EventsFixture.hl"
        for mode in ("debug", "release"):
            print(f"=== Events fixture: {mode} ===", flush=True)
            subprocess.run(
                [args.haxe, "-cp", str(fixture), "-main", "EventsFixture", "-hl", str(bytecode)]
                + (["-debug"] if mode == "debug" else []),
                check=True, timeout=60,
            )
            result = subprocess.run(
                [str(args.hl.resolve()), str(bytecode)], cwd=work,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120,
            )
            print(result.stdout, end="")
            if result.returncode:
                raise SystemExit(f"Events fixture exited with status {result.returncode}")
            for marker in ("EVENTS_LIFECYCLE_OK", "EVENTS_FIXTURE_OK"):
                if marker not in result.stdout:
                    raise SystemExit(f"Events fixture did not reach {marker}")
    _check_load_failure_banner(root, fixture, args)
    _check_external_mods_directory(root, fixture, args)
    _check_relocated_mods_directory(root, fixture, args)
    _check_version_constraints(root, fixture, args)


def _check_load_failure_banner(root, fixture, args) -> None:
    """A mod that raises on import must abort startup with a clear banner
    printed to stderr *before* the raw traceback, not buried after it."""
    with tempfile.TemporaryDirectory(prefix="hlmod-events-loadfail-") as temporary:
        work = Path(temporary)
        mods = work / "mods"
        mods.mkdir()
        for name in ("hlobj.py", "hlvalues.py"):
            shutil.copy2(root / "mods" / name, mods / name)
        shutil.copytree(root / "mods/modcore", mods / "modcore", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(fixture / "broken_mod.py", mods / "broken_mod.py")
        bytecode = work / "EventsFixture.hl"
        subprocess.run(
            [args.haxe, "-cp", str(fixture), "-main", "EventsFixture", "-hl", str(bytecode)],
            check=True, timeout=60,
        )
        result = subprocess.run(
            [str(args.hl.resolve()), str(bytecode)], cwd=work,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60,
        )
        if result.returncode == 0:
            raise SystemExit("Load-failure fixture unexpectedly exited with status 0")
        # One merged stream: on Windows hlmod routes Python's stderr (the traceback) into C stdout
        # (console_proxy.c), so only the interleaving of both streams shows the order.
        banner = "Failed to load mod 'broken_mod' - aborting startup:"
        banner_index = result.stdout.find(banner)
        traceback_index = result.stdout.find("Traceback")
        if banner_index < 0:
            raise SystemExit(f"Load-failure banner missing from the output:\n{result.stdout}")
        if traceback_index < 0 or banner_index > traceback_index:
            raise SystemExit(f"Load-failure banner did not precede the traceback:\n{result.stdout}")
        print("LOAD_FAILURE_BANNER_OK", flush=True)


def _check_external_mods_directory(root, fixture, args) -> None:
    """A mod's source does not have to live inside the game's own `mods/`:
    HLMOD_EXTRA_MODS adds directories the loader also searches and imports
    from, alongside the primary directory that still supplies hlobj.py,
    hlvalues.py, and modcore."""
    with tempfile.TemporaryDirectory(prefix="hlmod-events-external-") as temporary:
        work = Path(temporary)
        mods = work / "mods"
        mods.mkdir()
        for name in ("hlobj.py", "hlvalues.py"):
            shutil.copy2(root / "mods" / name, mods / name)
        shutil.copytree(root / "mods/modcore", mods / "modcore", ignore=shutil.ignore_patterns("__pycache__"))
        external = work / "author_project"
        external.mkdir()
        (external / "author_mod.py").write_text(
            'MOD_INFO = {"id": "author_mod", "dependencies": []}\n\n'
            "from modcore import hook\n"
            "import hlmod\n\n\n"
            '@hook(hlmod.findex_for_name("$EventsFixture.verify"))\n'
            "def verify(context, game):\n"
            '    print("EXTERNAL_MOD_OK", flush=True)\n',
            encoding="utf-8",
        )
        bytecode = work / "EventsFixture.hl"
        subprocess.run(
            [args.haxe, "-cp", str(fixture), "-main", "EventsFixture", "-hl", str(bytecode)],
            check=True, timeout=60,
        )
        result = subprocess.run(
            [str(args.hl.resolve()), str(bytecode)], cwd=work,
            env={**os.environ, "PYTHONUNBUFFERED": "1", "HLMOD_EXTRA_MODS": str(external)},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60,
        )
        print(result.stdout, end="")
        if result.returncode:
            raise SystemExit(f"External-mods fixture exited with status {result.returncode}")
        for marker in ("EXTERNAL_MOD_OK", "EVENTS_FIXTURE_OK"):
            if marker not in result.stdout:
                raise SystemExit(f"External-mods fixture did not reach {marker}")


def _check_relocated_mods_directory(root, fixture, args) -> None:
    """HLMOD_MODS_DIR moves the primary mods directory itself, so an entire
    game/mod install does not have to be named or located at `./mods`."""
    with tempfile.TemporaryDirectory(prefix="hlmod-events-relocated-") as temporary:
        work = Path(temporary)
        relocated = work / "not_named_mods"
        relocated.mkdir()
        for name in ("hlobj.py", "hlvalues.py"):
            shutil.copy2(root / "mods" / name, relocated / name)
        shutil.copytree(root / "mods/modcore", relocated / "modcore", ignore=shutil.ignore_patterns("__pycache__"))
        (relocated / "relocated_mod.py").write_text(
            'MOD_INFO = {"id": "relocated_mod", "dependencies": []}\n\n'
            "from modcore import hook\n"
            "import hlmod\n\n\n"
            '@hook(hlmod.findex_for_name("$EventsFixture.verify"))\n'
            "def verify(context, game):\n"
            '    print("RELOCATED_MOD_OK", flush=True)\n',
            encoding="utf-8",
        )
        bytecode = work / "EventsFixture.hl"
        subprocess.run(
            [args.haxe, "-cp", str(fixture), "-main", "EventsFixture", "-hl", str(bytecode)],
            check=True, timeout=60,
        )
        result = subprocess.run(
            [str(args.hl.resolve()), str(bytecode)], cwd=work,
            env={**os.environ, "PYTHONUNBUFFERED": "1", "HLMOD_MODS_DIR": str(relocated)},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60,
        )
        print(result.stdout, end="")
        if result.returncode:
            raise SystemExit(f"Relocated-mods fixture exited with status {result.returncode}")
        for marker in ("RELOCATED_MOD_OK", "EVENTS_FIXTURE_OK"):
            if marker not in result.stdout:
                raise SystemExit(f"Relocated-mods fixture did not reach {marker}")
        if not (relocated / "stubs").is_dir():
            raise SystemExit("Relocated mods directory did not receive generated stubs")


def _check_version_constraints(root, fixture, args) -> None:
    """Unmet version constraints skip only the affected mods (and their dependents)
    with one banner; optional dependencies load first when present and are no error
    when absent; modcore.mods()/skipped_mods() expose the outcome."""
    with tempfile.TemporaryDirectory(prefix="hlmod-events-versions-") as temporary:
        work = Path(temporary)
        mods = work / "mods"
        mods.mkdir()
        for name in ("hlobj.py", "hlvalues.py"):
            shutil.copy2(root / "mods" / name, mods / name)
        shutil.copytree(root / "mods/modcore", mods / "modcore", ignore=shutil.ignore_patterns("__pycache__"))
        sources = {
            "vlib": ('{"id": "vlib", "version": "0.2.0", "dependencies": ["modcore>=0.2", "hlmod>=0.0.1a"]}', ""),
            "needy": ('{"id": "needy", "dependencies": ["vlib>=0.5"]}', 'print("NEEDY_LOADED", flush=True)\n'),
            "needy_child": ('{"id": "needy_child", "dependencies": ["needy"]}', 'print("CHILD_LOADED", flush=True)\n'),
            "vopt": ('{"id": "vopt", "dependencies": ["?vlib>=0.1,<1", "?absent_mod>=1"]}', ""),
            "vcheck": ('{"id": "vcheck", "dependencies": ["modcore"]}', (
                "import modcore\nimport hlmod\n\n\n"
                '@modcore.hook(hlmod.findex_for_name("$EventsFixture.verify"))\n'
                "def verify(context, game):\n"
                "    loaded = {mod.id: mod for mod in modcore.mods()}\n"
                '    assert loaded["vopt"].resolved == {"vlib": "0.2.0"}, loaded["vopt"].resolved\n'
                '    assert loaded["vopt"].dependencies == ("vlib",), loaded["vopt"].dependencies\n'
                '    assert loaded["vlib"].version == "0.2.0"\n'
                '    assert loaded["modcore"].version, "modcore has a version"\n'
                '    assert "needy" not in loaded and "needy_child" not in loaded\n'
                "    skipped = {item.id: item for item in modcore.skipped_mods()}\n"
                '    assert set(skipped) == {"needy", "needy_child"}, skipped\n'
                '    assert "needs vlib>=0.5 but vlib 0.2.0 is installed; update vlib" in skipped["needy"].reasons[0]\n'
                '    assert skipped["needy_child"].requires_skipped == ("needy",)\n'
                '    print("VERSIONS_API_OK", flush=True)\n')),
        }
        for name, (info, body) in sources.items():
            (mods / f"{name}.py").write_text(f"MOD_INFO = {info}\n\n{body}", encoding="utf-8")
        bytecode = work / "EventsFixture.hl"
        subprocess.run(
            [args.haxe, "-cp", str(fixture), "-main", "EventsFixture", "-hl", str(bytecode)],
            check=True, timeout=60,
        )
        result = subprocess.run(
            [str(args.hl.resolve()), str(bytecode)], cwd=work,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60,
        )
        print(result.stdout, end="")
        if result.returncode:
            raise SystemExit(f"Version-constraint fixture exited with status {result.returncode}:\n{result.stderr}")
        for marker in ("VERSIONS_API_OK", "EVENTS_FIXTURE_OK"):
            if marker not in result.stdout:
                raise SystemExit(f"Version-constraint fixture did not reach {marker}:\n{result.stderr}")
        for text in ("NEEDY_LOADED", "CHILD_LOADED"):
            if text in result.stdout:
                raise SystemExit(f"Skipped mod was loaded ({text})")
        for text in ("2 mod(s) skipped", "needs vlib>=0.5 but vlib 0.2.0 is installed; update vlib",
                     "needs 'needy', which is skipped"):
            if text not in result.stderr:
                raise SystemExit(f"Version banner is missing {text!r}:\n{result.stderr}")
        print("VERSION_CONSTRAINTS_OK", flush=True)


if __name__ == "__main__":
    main()
