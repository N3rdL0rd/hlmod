"""The `game [seed]` console command, replacing the game's own.

The game's `game` command (registered by `ui.Console.activateDebug`) does
`Main.ME.options.debug.seed = seed` and launches a `LaunchMode.Debug` run. With dcmod's
`game_debug_commands`, `options.debug` is deliberately left null (non-null it also skips the title
screen, stops the autosave on level change, changes the starting equipment and shows a debug HUD),
so the original fails with a null access. This one starts the same run the title screen's "New game"
does (`Main.launchGame(LaunchMode.NewGame(false, false), ...)`) and gives the chosen seed to
`User.newGame` (see `dcmod.debug.override_seed`), the single place the run's seed is consumed.
Without a seed it is the game's behaviour: a random one. See `docs/dcmod-console.md`.
"""
from __future__ import annotations

from modcore import Registration

from . import console, debug


def launch() -> None:
    """Begin a new run like the title screen's New game button (no options, no custom or stream mode)."""
    import hlmod
    from hlobj import HlEnum
    from stubs import Main

    mode = HlEnum.create(hlmod.type_index_for_name("LaunchMode"), "NewGame", False, False)
    Main.ME.launchGame(mode, None, None)


def game(seed: int | None = None) -> str:
    """Start a new run, with a given seed (the game's `game` command, without its `options.debug` need)"""
    return debug.start_game(seed, launch)


def register() -> Registration:
    """Register `/game`, which wins over the game's own command of that name."""
    return console.add_command("game", game, "Start a new run, with a specific seed if given")
