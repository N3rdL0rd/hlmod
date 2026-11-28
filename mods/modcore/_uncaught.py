"""Policy for Python errors that nothing in Python catches inside the game.

The bridge turns such an error into an HL exception thrown into the game; the
native side logs it completely first and then applies this policy (see
docs/known-issues.md, "Uncaught Python errors"). This module only resolves the
user's settings and hands them, plus the text a crash report needs, to the
native module - the watchdog thread cannot call back into Python.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from importlib import import_module
from pathlib import Path
from typing import Any

_log = logging.getLogger("modcore.uncaught")

MODES = ("propagate", "exit", "continue")
DEFAULT_MODE = "propagate"
DEFAULT_WATCHDOG_SECONDS = 10.0


def resolve(environ: Mapping[str, str], table: Mapping[str, Any], default_dir: str) -> tuple[str, float, str, list[str]]:
    """`(mode, watchdog_seconds, crash_dir, problems)` from the environment, then `[hlmod]`, then defaults.

    A bad value never stops the game from starting: it is reported in `problems`
    and the next source down (finally the default) is used."""
    problems: list[str] = []

    def pick(env_name: str, key: str, convert, default):
        for source, raw in (("$" + env_name, environ.get(env_name, "")), (f"[hlmod] {key}", table.get(key))):
            if raw is None or raw == "":
                continue
            try:
                return convert(raw)
            except (TypeError, ValueError) as error:
                problems.append(f"{source}={raw!r} ignored: {error}")
        return default

    def mode(raw: Any) -> str:
        if not isinstance(raw, str) or raw.strip().lower() not in MODES:
            raise ValueError("expected one of " + ", ".join(MODES))
        return raw.strip().lower()

    def seconds(raw: Any) -> float:
        if isinstance(raw, bool):
            raise ValueError("expected a number of seconds")
        value = float(raw)
        if not 0 <= value <= 86400:
            raise ValueError("expected 0 (off) to 86400 seconds")
        return value

    def directory(raw: Any) -> str:
        if not isinstance(raw, str):
            raise TypeError("expected a path")
        return str(Path(raw).expanduser().absolute())

    return (pick("HLMOD_ON_UNCAUGHT", "on_uncaught_error", mode, DEFAULT_MODE),
            pick("HLMOD_UNCAUGHT_WATCHDOG", "uncaught_watchdog", seconds, DEFAULT_WATCHDOG_SECONDS),
            pick("HLMOD_CRASH_DIR", "crash_dir", directory, default_dir),
            problems)


def configure() -> None:
    """Read `HLMOD_*` / `[hlmod]` and give the native layer the policy. Never raises."""
    try:
        table: Any = {}
        try:
            from . import config
            table = config._load().get("hlmod", {})
        except Exception as error:
            _log.warning("Could not read hlmod.toml for [hlmod] settings: %s", error)
        if not isinstance(table, Mapping):
            _log.warning("[hlmod] in hlmod.toml is not a table; ignored")
            table = {}
        mode, watchdog, crash_dir, problems = resolve(os.environ, table, str(Path.cwd()))
        for problem in problems:
            _log.warning("%s", problem)
        import_module("hlmod").set_uncaught_policy(mode, watchdog, crash_dir)
    except Exception:
        _log.exception("Could not configure the uncaught-error policy; the default stays in force")


def describe_mods(mods: Iterable[Any]) -> str:
    lines = [f"  {mod.id} (module {mod.module_name}, {mod.state})" for mod in mods]
    return "\n".join(lines) + "\n" if lines else "  (none)\n"


def refresh_context(mods: Iterable[Any]) -> None:
    """Tell the native layer which mods are loaded, for crash reports. Never raises."""
    try:
        native = import_module("hlmod")
        setter = getattr(native, "set_uncaught_context", None)
        if setter is not None:
            setter(describe_mods(mods))
    except Exception:
        _log.debug("Could not update the crash report context", exc_info=True)
