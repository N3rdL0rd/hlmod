"""The game's own debug commands (`game_debug_commands` setting).

`ui.Console`'s constructor registers a short list of always-on commands and
calls `activateDebug()` (which registers `goto`, `gold`, `cells`, ...) only when
`Main.ME.options.debug != null`. That field is not a switch for the console
alone: `Options.load` forces it to null, and non-null it also skips the title
screen, autosaves on level change, changes starting equipment and shows a debug
HUD. So dcmod never touches `options.debug`; it calls `activateDebug()` itself
on the freshly built console, which registers exactly the same commands.

Pure Python (no game imports) so it is unit tested.
"""

from __future__ import annotations

from typing import Any, Callable


def activate(console: Any, settings: Any, log: Callable[[str], None]) -> bool:
    """Register the game's debug commands on `console` when the setting is on.

    Returns whether it did. Warns, because those commands (`gold`, `cells`,
    `tiers`, `ilevel`, `life`, `tourist`, ...) change real run and save state,
    and the game keeps no 'cheated' marker: achievements and the run
    statistics sent to the game's server are not gated on them."""
    if not settings.game_debug_commands:
        return False
    console.activateDebug()
    log("game_debug_commands is on: the game's debug commands are available "
        "(see /help). They can alter saves and unlock achievements; score "
        "submission is blocked while this setting is on.")
    return True


def score_submission_blocked(settings: Any) -> bool:
    """Whether `ServerApi.canSaveScore` must report false: the user asked for it,
    or the game's cheat commands are enabled."""
    return bool(settings.block_score_submission or settings.game_debug_commands)
