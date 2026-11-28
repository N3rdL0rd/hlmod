"""Compile and run the uncaught-Python-error policy fixture in debug and release builds."""

import argparse
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

EXIT_CODE = 70
UNCAUGHT = "UNCAUGHT PYTHON ERROR"


class Run:
    def __init__(self, output: str, code: int, seconds: float, reports: list[Path]):
        self.output, self.code, self.seconds, self.reports = output, code, seconds, reports

    def index(self, marker: str) -> int:
        position = self.output.find(marker)
        assert position >= 0, f"{marker!r} missing from:\n{self.output}"
        return position

    def has(self, marker: str) -> bool:
        return marker in self.output


def check(condition: bool, message: str, run: Run) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {message}\n--- output (exit {run.code}) ---\n{run.output}")


def main() -> None:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hl", type=Path, default=root / "hlmod-hl/build/bin/hl")
    parser.add_argument("--haxe", default="haxe")
    args = parser.parse_args()
    fixture = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="hlmod-uncaught-") as temporary:
        work = Path(temporary)
        mods = work / "mods"
        mods.mkdir()
        shutil.copy2(root / "mods/hlobj.py", mods / "hlobj.py")
        shutil.copy2(root / "mods/hlvalues.py", mods / "hlvalues.py")
        shutil.copytree(root / "mods/modcore", mods / "modcore", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(fixture / "uncaught_mod.py", mods / "uncaught_mod.py")
        bytecode = work / "UncaughtFixture.hl"

        def run(case: str, mode: str | None = None, watchdog: str | None = None, toml: str | None = None,
                **extra: str) -> Run:
            for stale in work.glob("hlmod_crash_*.txt"):
                stale.unlink()
            config = work / "hlmod.toml"
            config.unlink(missing_ok=True)
            if toml is not None:
                config.write_text(toml)
            env = {key: value for key, value in os.environ.items() if not key.startswith("HLMOD_")}
            env.update(PYTHONUNBUFFERED="1", UNCAUGHT_CASE=case, HLMOD_CRASH_DIR=str(work))
            if mode is not None:
                env["HLMOD_ON_UNCAUGHT"] = mode
            if watchdog is not None:
                env["HLMOD_UNCAUGHT_WATCHDOG"] = watchdog
            env.update(extra)
            started = time.monotonic()
            result = subprocess.run([str(args.hl.resolve()), str(bytecode)], cwd=work, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
            return Run(result.stdout, result.returncode, time.monotonic() - started,
                       sorted(work.glob("hlmod_crash_*.txt")))

        for build in ("debug", "release"):
            print(f"=== Uncaught-error fixture: {build} ===", flush=True)
            subprocess.run([args.haxe, "-cp", str(fixture), "-main", "UncaughtFixture", "-hl", str(bytecode)]
                           + (["-debug"] if build == "debug" else []), check=True, timeout=60)

            # propagate: logged completely first, then the game's own handler, which
            # recovers; the watchdog stands down once the loop is running again.
            for case in ("hook", "callback", "rethrown"):
                r = run(case, "propagate", "1", UNCAUGHT_PAUSE="2.5")
                check(r.code == 0, f"propagate/{case} exit status", r)
                check(r.has("PY_RECEIVED"), "an error Python receives must stay a Python exception", r)
                boom = "BOOM_CALLBACK" if case == "callback" else "BOOM_HOOK"
                check(r.index(UNCAUGHT) < r.index(boom) < r.index("HL stack at the point") < r.index("HANDLER_RAN"),
                      f"propagate/{case}: traceback and HL stack must be logged before the handler runs", r)
                check("Traceback (most recent call last)" in r.output and "RuntimeError" in r.output, "full traceback", r)
                check(r.has("reached the game's top-level handler"), f"propagate/{case}: handler-reached notice", r)
                check(r.index("HANDLER_RAN") < r.index("LOOP_CAUGHT") < r.index("AFTER_ERROR") < r.index("FIXTURE_DONE"),
                      f"propagate/{case}: the game's own handling still happens", r)
                check(not r.reports, f"propagate/{case}: no crash report when the game recovers", r)

            # exit: crash report, non-zero status, game handler and the rest of the program never run.
            for case, boom in (("hook", "BOOM_HOOK"), ("callback", "BOOM_CALLBACK"), ("rethrown", "BOOM_HOOK")):
                r = run(case, "exit")
                check(r.code == EXIT_CODE, f"exit/{case} status {r.code}", r)
                check(r.has(UNCAUGHT) and r.has(boom), "logged", r)
                check(not r.has("HANDLER_RAN") and not r.has("AFTER_ERROR") and not r.has("FIXTURE_DONE"),
                      f"exit/{case}: nothing may run after the error", r)
                check(len(r.reports) == 1, f"exit/{case}: one crash report", r)
                check(re.fullmatch(r"hlmod_crash_\d{8}_\d{6}(_\d+)?\.txt", r.reports[0].name) is not None,
                      f"exit/{case}: crash report name {r.reports[0].name!r} must be portable (no ':' etc.)", r)
                report = r.reports[0].read_text(encoding="utf-8", errors="replace")
                for needle in (boom, "Traceback (most recent call last)", "uncaught_fixture", "modcore",
                               "hlmod version:", "bytecode sha256: ", "HL stack at the point", "on_uncaught_error=exit"):
                    check(needle in report, f"exit/{case}: crash report lacks {needle!r}:\n{report}", r)
                check("bytecode sha256: (unknown)" not in report, "bytecode hash recorded", r)

            # An error the game's own try/catch handles is the game's business, even under `exit`.
            r = run("caught", "exit", "1", UNCAUGHT_PAUSE="1.5")
            check(r.code == 0 and r.has("GAME_CAUGHT") and r.has("FIXTURE_DONE") and not r.reports,
                  "exit must not fire for an error the game catches", r)
            check(r.has("Haxe code further up the stack may still catch it"), "caught case is logged", r)

            # continue: swallowed at the bridge, default result, no handler.
            r = run("hook", "continue")
            check(r.code == 0 and r.has("Swallowed") and r.has("BOOM_HOOK"), "continue/hook logged and swallowed", r)
            check(r.index("ORIGINAL_RAN") < r.index("RESULT 2") and not r.has("HANDLER_RAN"),
                  "continue/hook: the original runs in place of the failed hook", r)
            r = run("callback", "continue")
            check(r.code == 0 and r.has("RESULT 0") and r.has("BOOM_CALLBACK") and not r.has("HANDLER_RAN"),
                  "continue/callback returns the default", r)
            check(r.has("PY_RECEIVED") and r.has("TRIGGER_RETURNED") and not r.reports, "continue completes", r)

            # safe hooks and ordinary caught exceptions are unaffected in every mode.
            for mode in ("propagate", "exit", "continue"):
                r = run("safe", mode)
                check(r.code == 0 and r.has("RESULT 11") and r.has("BOOM_SAFE") and r.has("failed and was skipped"),
                      f"safe hook under {mode}", r)
                check(not r.has(UNCAUGHT) and not r.reports, f"safe hook under {mode} is not an uncaught error", r)

            # The game's own deliberate exception passes back through a hook unchanged in every mode:
            # its caller's catch sees it, nothing is logged as a Python error, nothing exits.
            for mode in ("propagate", "exit", "continue"):
                for case in ("game_throw", "game_throw_safe_before", "game_throw_safe_after", "game_throw_callback"):
                    r = run(case, mode, "1", UNCAUGHT_PAUSE="0")
                    label = f"{case} under {mode}"
                    check(r.code == 0 and r.has("THROWER_RAN"), f"{label}: the original runs, exit status {r.code}", r)
                    check(r.has("GAME_CAUGHT_THROW GAME_THROW"), f"{label}: the game's catch must see its own exception", r)
                    check(not r.has("NO_THROW") and not r.has("Swallowed") and not r.has(UNCAUGHT) and not r.reports
                          and not r.has("BOOM_SAFE_AFTER") and not r.has("HANDLER_RAN"),
                          f"{label}: no Python error, no swallowing, no handler, no report", r)
                r = run("game_throw_safe_before", mode, UNCAUGHT_PAUSE="0")
                check(r.has("BOOM_SAFE_BEFORE") and r.has("failed and was skipped"),
                      f"safe hook failing before call_next under {mode} is logged and skipped", r)
            # A game exception nobody catches reaches the game's handler; it is attributed to the
            # game and the policy does not apply (not even `exit`).
            for mode in ("propagate", "exit", "continue"):
                r = run("game_throw_uncaught", mode, "1", UNCAUGHT_PAUSE="0")
                check(r.code == 0 and not r.reports, f"uncaught game exception under {mode}: status {r.code}", r)
                check(r.has("GAME EXCEPTION (not a Python error)") and r.has("Origin: the GAME")
                      and r.has("mod 'uncaught_fixture'") and not r.has(UNCAUGHT) and not r.has("Origin: PYTHON"),
                      f"uncaught game exception under {mode}: log must name the game as the origin and the mod hook", r)
                check(r.index("GAME EXCEPTION") < r.index("HANDLER_RAN") < r.index("LOOP_CAUGHT") < r.index("FIXTURE_DONE"),
                      f"uncaught game exception under {mode}: the game's own handling runs", r)
            # An error that originates in Python is still swallowed by `continue`, and the original
            # then runs and throws its own exception to the caller.
            r = run("game_throw_pyfail", "continue")
            check(r.code == 0 and r.has("BOOM_PYFAIL") and r.has("Swallowed") and r.has("Origin: PYTHON"),
                  "continue swallows a Python failure around a throwing original", r)
            check(r.index("Swallowed") < r.index("THROWER_RAN") < r.index("GAME_CAUGHT_THROW GAME_THROW"),
                  "continue/pyfail: the original still runs and its exception reaches the game", r)
            r = run("game_throw_pyfail_uncaught", "exit")
            check(r.code == EXIT_CODE and len(r.reports) == 1 and r.has("Origin: PYTHON") and not r.has("THROWER_RAN"),
                  "exit: a Python failure around a throwing original still exits", r)
            report = r.reports[0].read_text(encoding="utf-8", errors="replace")
            check("origin: Python" in report and "Mod hooks on the stack:" in report and "mod 'uncaught_fixture'" in report,
                  f"exit: the crash report names Python as the origin and the hook's mod:\n{report}", r)
            r = run("game_throw_pyfail", "propagate", UNCAUGHT_PAUSE="0")
            check(r.has("Origin: PYTHON") and r.has("Mod hooks on the stack:") and r.has("mod 'uncaught_fixture'"),
                  "propagate: the log names the origin and the hook's mod", r)
            r = run("callback", "propagate", UNCAUGHT_PAUSE="0")
            check(r.has("Origin: PYTHON") and r.has("No mod hook was on the stack"), "callback errors name no hook", r)

            # watchdog default per game profile; hlmod.toml and the environment still override it.
            r = run("hook", "propagate", UNCAUGHT_PAUSE="0")
            check(r.has("watchdog 10 s (default)"), "startup log shows the global default", r)
            r = run("hook", "exit", HLMOD_GAME_PROFILE="dead cells")
            check(r.has("watchdog 60 s (profile Dead Cells)"), "startup log shows the profile default", r)
            report = r.reports[0].read_text(encoding="utf-8", errors="replace")
            check("watchdog 60000 ms, from profile Dead Cells" in report, f"crash report shows the effective value:\n{report}", r)
            r = run("hook", "exit", toml='[hlmod]\nuncaught_watchdog = 7\n', HLMOD_GAME_PROFILE="Dead Cells")
            report = r.reports[0].read_text(encoding="utf-8", errors="replace")
            check(r.has("watchdog 7 s ([hlmod] uncaught_watchdog)") and "watchdog 7000 ms, from [hlmod] uncaught_watchdog" in report,
                  f"hlmod.toml overrides the profile:\n{report}", r)
            r = run("hook", "propagate", "1", UNCAUGHT_HANDLER="sleep", HLMOD_GAME_PROFILE="Dead Cells")
            check(r.code == EXIT_CODE and r.seconds < 15 and r.has("watchdog 1 s ($HLMOD_UNCAUGHT_WATCHDOG)"),
                  "the environment overrides the profile (the watchdog fires after 1 s, not 60)", r)
            report = r.reports[0].read_text(encoding="utf-8", errors="replace")
            check("watchdog 1000 ms, from $HLMOD_UNCAUGHT_WATCHDOG" in report, f"watchdog report source:\n{report}", r)
            r = run("hook", "propagate", UNCAUGHT_PAUSE="0", HLMOD_GAME_PROFILE="No Such Game")
            check(r.has("watchdog 10 s (default)"), "an unknown profile name leaves the global default", r)

            # watchdog: a handler that never returns is cut off within the timeout.
            for handler in ("sleep", "busy"):
                r = run("hook", "propagate", "1", UNCAUGHT_HANDLER=handler)
                check(r.code == EXIT_CODE and r.seconds < 15, f"watchdog/{handler} status {r.code} after {r.seconds:.1f}s", r)
                check(r.has("HANDLER_RAN") and not r.has("AFTER_ERROR") and not r.has("FIXTURE_DONE"), "handler hung", r)
                check(r.index(UNCAUGHT) < r.index("HANDLER_RAN"), "logged before the handler", r)
                check(len(r.reports) == 1, f"watchdog/{handler}: crash report", r)
                report = r.reports[0].read_text(encoding="utf-8", errors="replace")
                check("watchdog" in report and "BOOM_HOOK" in report and "uncaught_fixture" in report,
                      f"watchdog/{handler}: report content:\n{report}", r)
            # ... and a disabled watchdog leaves the handler alone (checked briefly).
            r = run("hook", "propagate", "0", UNCAUGHT_PAUSE="0")
            check(r.code == 0 and not r.reports, "watchdog=0 is off", r)

            # the watchdog never fires without an error.
            r = run("idle", "propagate", "1")
            check(r.code == 0 and r.has("FIXTURE_DONE") and not r.reports and not r.has(UNCAUGHT),
                  "no error, no watchdog", r)
            r = run("idle", "exit", "1")
            check(r.code == 0 and r.has("FIXTURE_DONE") and not r.reports, "no error, no exit", r)

            # configuration: hlmod.toml, environment precedence, bad values.
            r = run("hook", toml='[hlmod]\non_uncaught_error = "exit"\n')
            check(r.code == EXIT_CODE and len(r.reports) == 1, "hlmod.toml selects exit", r)
            r = run("hook", "propagate", toml='[hlmod]\non_uncaught_error = "exit"\n', UNCAUGHT_PAUSE="0")
            check(r.code == 0 and r.has("FIXTURE_DONE"), "the environment overrides hlmod.toml", r)
            r = run("hook", "explode", UNCAUGHT_PAUSE="0")
            check(r.code == 0 and r.has("ignored") and r.has("expected one of"), "a bad mode falls back and warns", r)
            r = run("hook", toml='[hlmod]\nuncaught_watchdog = 1\n', UNCAUGHT_HANDLER="sleep")
            check(r.code == EXIT_CODE and len(r.reports) == 1, "hlmod.toml sets the watchdog", r)
    print("UNCAUGHT_FIXTURE_OK")


if __name__ == "__main__":
    main()
