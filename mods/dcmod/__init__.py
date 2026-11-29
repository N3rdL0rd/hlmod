MOD_INFO = {
    "id": "dcmod",
    "name": "Dead Cells core for hlmod",
    "description": "Core utilities for modding Dead Cells.",
    "version": "0.2.0",
    "dependencies": ["modcore>=0.2", "heaps>=0.4"],
    "enabled": True
}

from modcore import load_all_stubs, scheduler
from . import assets, builds, console, data, events, hooks, hooks_content, hooks_events, hooks_menu, keys, lang, menu, persist, saves, scripts, weapons
from .settings import settings as settings
from .util import *

def initialize() -> None:
    # Register a Python proxy class for every type in the bytecode. Without
    # this, only the handful of `stubs.*` modules some mod happened to import
    # are registered, and every other native value - a field read, a hook
    # argument - arrives as an opaque `hlmod.HlPtr` with no fields or methods.
    load_all_stubs()
    # Timers should not run down while the game is paused (menus, modal dialogs).
    from stubs.pr import Game
    scheduler.pause_when(lambda: Game.ME is not None and bool(Game.ME.paused))
    builds.check()
