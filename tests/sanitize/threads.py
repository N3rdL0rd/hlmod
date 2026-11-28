"""Run the profiler (sampler thread, dump writer) and uncaught (watchdog thread) fixtures under helgrind or drd.

Scenarios are run one process each and their pass/fail is ignored: the fixtures assert wall-clock timing, which valgrind's
slowdown breaks. Only the race reports matter. Prints the distinct race contexts left after tests/sanitize/valgrind.supp.
"""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
PROFILER_CASES = ["worker", "threaded", "gc", "callback", "start_only", "repeat", "misuse"]
UNCAUGHT_SCENARIOS = [  # (case, mode, watchdog seconds, extra env)
    ("hook", "propagate", "1", {"UNCAUGHT_HANDLER": "sleep"}),
    ("hook", "propagate", "1", {"UNCAUGHT_HANDLER": "busy"}),
    ("hook", "continue", None, {}),
    ("callback", "continue", None, {}),
    ("idle", "propagate", "1", {}),
    ("caught", "exit", "1", {"UNCAUGHT_PAUSE": "1.5"}),
]


def fixture_dir(name: str, work: Path, main: str, mod: str) -> Path:
    fixture = ROOT / "tests" / name
    mods = work / "mods"
    mods.mkdir()
    for module in ("hlobj.py", "hlvalues.py"):
        shutil.copy2(ROOT / "mods" / module, mods / module)
    shutil.copytree(ROOT / "mods/modcore", mods / "modcore", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(fixture / mod, mods / mod)
    subprocess.run(["haxe", "-cp", str(fixture), "-main", main, "-hl", str(work / f"{main}.hl")], check=True, timeout=60)
    return work / f"{main}.hl"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hl", type=Path, default=ROOT / "hlmod-hl/build/bin/hl")
    parser.add_argument("--tool", default="helgrind", choices=["helgrind", "drd"])
    parser.add_argument("--timeout", type=int, default=600, help="seconds per scenario; a scenario that times out is killed and its races are still reported")
    parser.add_argument("--only", nargs="*", help="run only scenarios whose name contains one of these strings")
    parser.add_argument("--log-dir", type=Path, default=ROOT / "hlmod-hl/build/threads-logs")
    args = parser.parse_args()
    shutil.rmtree(args.log_dir, ignore_errors=True)
    args.log_dir.mkdir(parents=True)
    base = [shutil.which("valgrind") or "/usr/bin/valgrind", f"--tool={args.tool}", "--fair-sched=yes", "--smc-check=all-non-file",
            "--num-callers=30", f"--suppressions={ROOT / 'tests/sanitize/valgrind.supp'}", f"--suppressions={ROOT / 'tests/sanitize/threads.supp'}", f"--log-file={args.log_dir}/%p.log",
            str(args.hl.resolve())]
    with tempfile.TemporaryDirectory(prefix="hlmod-threads-") as temporary:
        work = Path(temporary)
        (work / "p").mkdir()
        (work / "u").mkdir()
        profiler = fixture_dir("profiler", work / "p", "ProfilerFixture", "profiler_mod.py")
        uncaught = fixture_dir("uncaught", work / "u", "UncaughtFixture", "uncaught_mod.py")
        clean = {k: v for k, v in os.environ.items() if not k.startswith("HLMOD_")}

        def launch(name: str, command: list[str], cwd: Path, env: dict[str, str]) -> None:
            if args.only and not any(token in name for token in args.only):
                return
            print(name, flush=True)
            try:
                subprocess.run(command, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=args.timeout)
            except subprocess.TimeoutExpired:
                print("  (timed out; valgrind killed)", flush=True)

        for case in PROFILER_CASES:
            launch(f"profiler/{case}", base + [str(profiler)], work / "p", {**clean, "PYTHONUNBUFFERED": "1", "PROFILER_CASE": case})
        for case, mode, watchdog, extra in UNCAUGHT_SCENARIOS:
            env = {**clean, "PYTHONUNBUFFERED": "1", "UNCAUGHT_CASE": case, "HLMOD_ON_UNCAUGHT": mode, "HLMOD_CRASH_DIR": str(work / "u"), **extra}
            if watchdog:
                env["HLMOD_UNCAUGHT_WATCHDOG"] = watchdog
            launch(f"uncaught/{case}/{mode}/{watchdog}/{extra}", base + [str(uncaught)], work / "u", env)
    contexts: dict[str, int] = {}
    for log in sorted(args.log_dir.glob("*.log")):
        for block in re.split(r"\n==\d+== \n", log.read_text(errors="replace")):
            if re.search(r"data race|conflicting|Lock order|Possible data race", block):
                lines = [re.sub(r"^==\d+== ", "", l).strip() for l in block.splitlines()]
                shown = [x for x in lines if x.startswith(("Possible", "Lock order", "at ", "by "))][:6]
                key = "\n    ".join(re.sub(r"^(at|by) 0x[0-9A-F]+: ", "", l) for l in shown)
                contexts[key] = contexts.get(key, 0) + 1
    print(f"\n=== {args.tool} race contexts ===")
    for key, count in contexts.items():
        print(f"[x{count}] {key}")
    print(f"{len(contexts)} context(s); logs in {args.log_dir}")
    raise SystemExit(1 if contexts else 0)


if __name__ == "__main__":
    main()
