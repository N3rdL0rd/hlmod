"""Compile and run the profiler fixture (hlmod.profile_start/profile_end driven from a Python mod) in debug and
release builds: repeated sessions, wrong-state calls, other threads, callbacks, a concurrent GC."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

# case -> markers that must all appear, in this order
CASES = {
    "repeat": ["REPEAT_OK"],
    "worker": ["WORKER_STARTED", "WORKER_OK"],
    "callback": ["CALLBACK_OK 2"],
    "threaded": ["HLTHREAD_SESSION", "PYTHREAD_SESSION", "THREADED_OK"],
    "gc": ["GC_OK"],
    "start_only": ["START_ONLY_EXITING", "profile samples saved"],
    "misuse": [
        "end-without-start RAISED RuntimeError: the profiler is not running",
        "DUMP_AFTER_IDLE_END -1",
        "start OK",
        "start-again RAISED RuntimeError: the profiler is already running",
        "end OK",
        "FRESH_DUMP True",
        "end-again RAISED RuntimeError: the profiler is not running",
        "start-zero RAISED ValueError",
        "end-to-bad-path RAISED OSError: the profiler stopped but could not write",
        "end-after-failed-write RAISED RuntimeError: the profiler is not running",
        "CUSTOM_DUMP True True",
        "MISUSE_DONE",
    ],
}


def main() -> None:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hl", type=Path, default=root / "hlmod-hl/build/bin/hl")
    parser.add_argument("--haxe", default="haxe")
    args = parser.parse_args()
    fixture = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="hlmod-profiler-") as temporary:
        work = Path(temporary)
        mods = work / "mods"
        mods.mkdir()
        shutil.copy2(root / "mods/hlobj.py", mods / "hlobj.py")
        shutil.copy2(root / "mods/hlvalues.py", mods / "hlvalues.py")
        shutil.copytree(root / "mods/modcore", mods / "modcore", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(fixture / "profiler_mod.py", mods / "profiler_mod.py")
        bytecode = work / "ProfilerFixture.hl"

        def run(case: str) -> None:
            for stale in work.glob("*.dump"):
                stale.unlink()
            env = {key: value for key, value in os.environ.items() if not key.startswith("HLMOD_")}
            env.update(PYTHONUNBUFFERED="1", PROFILER_CASE=case)
            result = subprocess.run([str(args.hl.resolve()), str(bytecode)], cwd=work, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
            output = result.stdout

            def fail(message: str) -> None:
                raise SystemExit(f"FAILED {case}: {message}\n--- output (exit {result.returncode}) ---\n{output}")

            if result.returncode != 0 or "SIGNAL" in output or "Traceback" in output or "FATAL" in output:
                fail(f"exit status {result.returncode}")
            if "FIXTURE_DONE" not in output:
                fail("the fixture did not finish")
            position = 0
            for marker in CASES[case]:
                found = output.find(marker, position)
                if found < 0:
                    fail(f"{marker!r} missing (or out of order)")
                position = found + len(marker)

        for build in ("debug", "release"):
            print(f"=== Profiler fixture: {build} ===", flush=True)
            subprocess.run([args.haxe, "-cp", str(fixture), "-main", "ProfilerFixture", "-hl", str(bytecode)]
                           + (["-debug"] if build == "debug" else []), check=True, timeout=60)
            for case in CASES:
                run(case)
                print(f"  {case}: ok", flush=True)
    print("PROFILER_FIXTURE_OK")


if __name__ == "__main__":
    main()
