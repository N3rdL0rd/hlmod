"""The game's own debug commands (`game_debug_commands` setting).

`ui.Console`'s constructor registers a short list of always-on commands and
calls `activateDebug()` (which registers `goto`, `gold`, `cells`, ...) only when
`Main.ME.options.debug != null`. That field is not a switch for the console
alone: `Options.load` forces it to null, and non-null it also skips the title
screen, autosaves on level change, changes starting equipment and shows a debug
HUD. So dcmod never touches `options.debug`; it calls `activateDebug()` itself
on the freshly built console, which registers exactly the same commands.

The one command that needs `options.debug` to *work* is `game <seed>` (it writes
`options.debug.seed`, a null access here). dcmod replaces it (`dcmod.game_command`)
with a command that starts an ordinary new run and hands the seed to
`User.newGame`, the only consumer of the seed (`Main.initGame` reads
`options.debug.seed` into the local `seed` it passes there), through `override_seed`.

Pure Python (no game imports) so it is unit tested.
"""

from __future__ import annotations

from typing import Any, Callable


def activate(console: Any, settings: Any, log: Callable[[str], None],
             extra: Callable[[], None] | None = None) -> bool:
    """Register the game's debug commands on `console` when the setting is on.

    Returns whether it did. Warns, because those commands (`gold`, `cells`,
    `tiers`, `ilevel`, `life`, `tourist`, ...) change real run and save state,
    and the game keeps no 'cheated' marker: achievements and the run
    statistics sent to the game's server are not gated on them. `extra()` runs after the
    game's commands are registered (it adds dcmod's own `game`)."""
    if not settings.game_debug_commands:
        return False
    console.activateDebug()
    if extra is not None:
        extra()    # dcmod's replacements for debug commands that cannot work without `options.debug`
    log("game_debug_commands is on: the game's debug commands are available "
        "(see /help). They can alter saves and unlock achievements; score "
        "submission is blocked while this setting is on.")
    return True


def score_submission_blocked(settings: Any) -> bool:
    """Whether `ServerApi.canSaveScore` must report false: the user asked for it,
    or the game's cheat commands are enabled."""
    return bool(settings.block_score_submission or settings.game_debug_commands)


# -- game <seed> ---------------------------------------------------------------

INT_MIN, INT_MAX = -(2 ** 31), 2 ** 31 - 1   # Haxe `Int`
_pending_seed: int | None = None


def start_game(seed: int | None, launch: Callable[[], None]) -> str:
    """Start a new run through `launch()` (the game's own run-start path). With a `seed`, the next
    `User.newGame` uses it instead of the game's random one; without, the game picks as it always does.
    Returns a line describing what was started. A failing `launch` leaves no seed behind."""
    global _pending_seed
    if seed is not None and not INT_MIN <= seed <= INT_MAX:
        raise ValueError(f"seed {seed} does not fit a 32-bit integer ({INT_MIN}..{INT_MAX})")
    _pending_seed = seed
    try:
        launch()
    except BaseException:
        _pending_seed = None
        raise
    return "Starting a new run" + (f" with seed {seed}" if seed is not None else " (random seed)")


def override_seed(seed: int) -> int:
    """For the `User.newGame` hook: the seed `game <seed>` asked for, once, else the game's own `seed`."""
    global _pending_seed
    chosen, _pending_seed = (seed if _pending_seed is None else _pending_seed), None
    return chosen


def pending_seed() -> int | None:
    return _pending_seed
