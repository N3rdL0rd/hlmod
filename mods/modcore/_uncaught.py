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


def resolve(environ: Mapping[str, str], table: Mapping[str, Any], default_dir: str,
            profile: Mapping[str, Any] | None = None) -> tuple[str, float, str, list[str], str]:
    """`(mode, watchdog_seconds, crash_dir, problems, watchdog_source)` from the environment, then `[hlmod]`, then defaults.

    The watchdog default is the game profile's `uncaught_watchdog` (the dict from `hlmod.game_profile()`)
    when it has one, else `DEFAULT_WATCHDOG_SECONDS`; `watchdog_source` names where the value came from.
    A bad value never stops the game from starting: it is reported in `problems`
    and the next source down (finally the default) is used."""
    problems: list[str] = []

    sources: dict[str, str] = {}

    def pick(env_name: str, key: str, convert, default, default_source: str = "default"):
        for source, raw in (("$" + env_name, environ.get(env_name, "")), (f"[hlmod] {key}", table.get(key))):
            if raw is None or raw == "":
                continue
            try:
                value = convert(raw)
            except (TypeError, ValueError) as error:
                problems.append(f"{source}={raw!r} ignored: {error}")
                continue
            sources[key] = source
            return value
        sources[key] = default_source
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

    watchdog_default, watchdog_source = DEFAULT_WATCHDOG_SECONDS, "default"
    if profile and isinstance(profile.get("uncaught_watchdog"), (int, float)):
        watchdog_default, watchdog_source = float(profile["uncaught_watchdog"]), f"profile {profile.get('name', '?')}"
    return (pick("HLMOD_ON_UNCAUGHT", "on_uncaught_error", mode, DEFAULT_MODE),
            pick("HLMOD_UNCAUGHT_WATCHDOG", "uncaught_watchdog", seconds, watchdog_default, watchdog_source),
            pick("HLMOD_CRASH_DIR", "crash_dir", directory, default_dir),
            problems, sources["uncaught_watchdog"])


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
        native = import_module("hlmod")
        profile = native.game_profile()
        mode, watchdog, crash_dir, problems, source = resolve(os.environ, table, str(Path.cwd()), profile)
        for problem in problems:
            _log.warning("%s", problem)
        native.set_uncaught_policy(mode, watchdog, crash_dir, source)
        print(f"[hlmod] Uncaught-error policy: on_uncaught_error={mode}, watchdog {f'{watchdog:g} s' if watchdog else 'off'} "
              f"({source}), crash reports in {crash_dir}", flush=True)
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
