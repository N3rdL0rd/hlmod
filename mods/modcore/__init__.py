"""Common modding routines for HashLink games."""

from importlib import import_module
from pathlib import Path

from . import config, persist, scheduler, storage
from ._events import Event, mods_loaded, shutting_down
from ._harmony import patch, postfix_hook, prefix_hook
from ._hooks import HookContext, SkippedHook, UnhookableTarget, hook, register_hook, skipped_hooks
from ._logging import get_logger
from ._uncaught import configure as configure_uncaught
from ._lifecycle import (
    Mod,
    ModError,
    Registration,
    SkippedMod,
    current_mod,
    finish_loading,
    load_mod,
    mods,
    record_skipped_mods,
    reload_mod,
    shutdown,
    skipped_mods,
    unload_mod,
)

MOD_INFO = {
    "id": "modcore",
    "name": "hlmod Modding Core",
    "description": "Core utilities, tools, and functions for instrumenting HashLink.",
    "version": "0.2.0",
    "dependencies": [],
}

__all__ = [
    "Event", "HookContext", "Mod", "ModError", "Registration", "SkippedHook", "SkippedMod", "UnhookableTarget", "config", "current_mod",
    "finish_loading", "get_logger", "hook", "load_all_stubs", "load_mod", "mods", "mods_loaded",
    "record_skipped_mods",
    "patch", "persist", "postfix_hook", "prefix_hook", "register_hook", "reload_mod",
    "scheduler", "shutdown", "shutting_down", "skipped_hooks", "skipped_mods", "storage", "unload_mod",
]


def load_all_stubs(base_dir: str = "./mods/stubs") -> None:
    """Import generated runtime modules/packages, never editor stubs or cache data."""
    root = Path(base_dir)
    import_module("stubs")
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        if "__pycache__" in parts or any(not part.isidentifier() for part in parts):
            continue
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:
            import_module("stubs." + ".".join(parts))
