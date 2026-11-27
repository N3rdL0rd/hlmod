"""Dead Cells notifications published by the core's native hook bridges.

Subscribe with `@events.<name>.listen()`; subscriptions are owned by the
subscribing mod and removed when it unloads. A listener that raises is logged
and never stops other mods' listeners (see `modcore.Event`).

Dead Cells has two kinds of "game": the *process* (`Boot`, alive from launch
to exit) and a *run* (`pr.Game`, created every time a run or the hub is
entered and disposed when it ends). The event names keep them apart.

Startup order: `before_init` -> `assets_ready` -> `game_init` -> `game_ready`,
with `data_loaded` firing when the game parses `data.cdb` (and again if it
reloads it). Everything after is per run and per hero.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from heaps.events import frame as _heaps_frame
from modcore import Event

if TYPE_CHECKING:
    from stubs import Boot
    from stubs.en import Hero
    from stubs.pr import Game
    from stubs.ui import Console
    from stubs import User


# -- process lifecycle ------------------------------------------------------

before_init: Event[[]] = Event("dcmod.before_init")
"""Earliest Haxe point (`Boot.main`), before the game mounts `res.pak`. Only
useful for work that must precede everything; most mods want `assets_ready`."""

assets_ready: Event[[]] = Event("dcmod.assets_ready")
"""`res.pak` is mounted and `hxd.Res` can load files. `data.cdb` has not been
parsed yet - register `dcmod.data` patches before this point."""

game_init: Event[[Boot]] = Event("dcmod.game_init")
"""The engine is up (`Boot.init` returned): window, `s2d` and controller are valid."""

game_ready: Event[[Boot]] = Event("dcmod.game_ready")
"""`Main` has been constructed (`Boot.endInit` returned); the game is about to
show its logo and title screen."""

data_loaded: Event[[]] = Event("dcmod.data_loaded")
"""The game finished parsing `data.cdb`; `stubs.Data.*` tables are populated.
Fires again whenever the game reloads its data."""

frame: Event[[]] = _heaps_frame
"""Every engine frame, including pause, loading and the title screen
(re-exported from `heaps.events`)."""

console_ready: Event[[Console]] = Event("dcmod.console_ready")
"""Emitted once a native console has been initialized and activated."""

# -- runs -------------------------------------------------------------------

run_started: Event[[Game]] = Event("dcmod.run_started")
"""A `pr.Game` (a run or the hub) was constructed and initialised."""

run_ended: Event[[Game]] = Event("dcmod.run_ended")
"""A `pr.Game` is about to be disposed. Its state is still intact."""

game_update: Event[[Game]] = Event("dcmod.game_update")
"""Emitted after each successful ``pr.Game.update`` call (gameplay only)."""

game_post_update: Event[[Game]] = Event("dcmod.game_post_update")
"""Emitted after each successful ``pr.Game.postUpdate`` call (gameplay only)."""

# -- hero -------------------------------------------------------------------

hero_ready: Event[[Hero]] = Event("dcmod.hero_ready")
"""The hero is awake in a level (`Hero.wakeup` returned): it has a level and a
team. Its position is *not* final yet: the game wakes the hero at tile (0, 0)
and moves it to the spawn point just before the first frame, so read the spawn
position from the first `hero_update` instead. `Hero.init` itself runs twice per
hero and its first call is a half-built hero; this is the event you want for
"a hero exists in this level"."""

hero_update: Event[[Hero]] = Event("dcmod.hero_update")
"""Once per frame after the hero's `postUpdate`."""

hero_dispose: Event[[Hero]] = Event("dcmod.hero_dispose")
"""The hero is about to be disposed."""

# -- saves ------------------------------------------------------------------

save_loading: Event[[]] = Event("dcmod.save_loading")
"""The game is about to read the current slot."""

save_loaded: Event[[User]] = Event("dcmod.save_loaded")
"""A save was read for the current slot (not emitted for an empty slot)."""

before_save: Event[[User]] = Event("dcmod.before_save")
"""The game is about to write the current slot."""

after_save: Event[[User]] = Event("dcmod.after_save")
"""The game wrote the current slot. `dcmod.saves` data was flushed just before."""

save_copied: Event[[int, int]] = Event("dcmod.save_copied")
"""A slot was copied: ``(from_slot, to_slot)``. `dcmod.saves` data already followed."""

save_deleted: Event[[int]] = Event("dcmod.save_deleted")
"""A slot's save file was deleted; its `dcmod.saves` data went with it."""
