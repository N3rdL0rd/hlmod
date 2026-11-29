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
    from stubs import Entity
    from stubs.en import Hero, Loot, Mob
    from stubs.en.inter import ItemDrop
    from stubs.pr import Game, Level
    from stubs.ui import Console
    from stubs import User
    from stubs.haxe.io import Bytes
    from stubs.hxbit import Serializer
    from stubs.tool import InventItem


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

hero_placed: Event[[Hero]] = Event("dcmod.hero_placed")
"""The hero stands at its real spawn point. Fires on the first `hero_update`
after each `hero_ready` (the game wakes the hero at tile (0, 0) and moves it
just before the first frame), so ``hero.cx`` / ``hero.cy`` are final here.
It fires once per `hero_ready`, i.e. every time the hero enters a level; it
costs no per-frame work after it has fired."""

hero_damaged: Event[[Hero, int, "Entity | None"]] = Event("dcmod.hero_damaged")
"""The hero took a hit (`Hero.onDamage`, after the game applied it):
``(hero, amount, source)``. ``amount`` is the damage actually inflicted
(``AttackData.inflictedDmg``; it can be 0 when a shield absorbed it), ``source``
the attacking entity or ``None`` (traps, falls, poison). ``hero.life`` is
already reduced; the full attack is ``hero.lastAtkData``. A hit that kills the
hero fires this and then `hero_died`."""

hero_healed: Event[[Hero, int]] = Event("dcmod.hero_healed")
"""The hero regained life (`Hero.heal`): ``(hero, amount)`` with the life
actually gained (capped by max life). Not emitted when nothing was gained."""

hero_died: Event[[Hero]] = Event("dcmod.hero_died")
"""The hero is dying (`Hero.onDie`, just before the game's death handling:
``hero.life`` is 0, the death cinematic has not started). Not emitted when the
game prevents the death (e.g. a revive), and at most once per death."""

# -- mobs -------------------------------------------------------------------

mob_spawned: Event[[Mob]] = Event("dcmod.mob_spawned")
"""A mob (any `en.Mob` subclass) was created and initialised (`Mob.init`
returned), once per mob; it already has its level and position. Fires for
every mob a level creates while loading, so expect a burst at `level_entered`."""

mob_damaged: Event[[Mob, int, "Entity | None"]] = Event("dcmod.mob_damaged")
"""A mob took a hit (`Mob.onDamage`, after the game applied it):
``(mob, amount, source)`` with the damage actually inflicted and the attacking
entity (the hero, a projectile, a trap, ...) or ``None``. The mob may have
died from this hit; `mob_killed` follows."""

mob_killed: Event[[Mob, "Entity | None"]] = Event("dcmod.mob_killed")
"""A mob is dying (`Mob.onDie`, before its loot and death effects run):
``(mob, killer)`` where ``killer`` is the source of the last hit
(``mob.lastAtkData.source``) or ``None`` when it was killed without an attack
(`Entity.kill`, level cleanup). Once per mob."""

# -- items and loot ---------------------------------------------------------

item_picked_up: Event[[Hero, "InventItem", "Entity | None"]] = Event("dcmod.item_picked_up")
"""The hero got an inventory item - a weapon, skill, mutation, scroll, amulet,
blueprint-unlocked item... (`Hero.applyItemPickEffect` returned):
``(hero, item, source)``. ``item.kind`` is an enum such as ``Weapon("Sword")``
(``item.kind.parameters[0]`` is the item id) and ``source`` the entity it came
from (the altar, shop booth, drop) or ``None``. Fires once per pickup, after the
item is in the inventory; gold, cells and other loot are reported by `loot_picked_up` instead."""

loot_picked_up: Event[[Hero, "Loot"]] = Event("dcmod.loot_picked_up")
"""The hero picks up a loot entity: gold, gems, cells, hearts, ammo, boss cells
(`Loot.pickUp`, which every loot class runs first): ``(hero, loot)``. The loot
class tells what it was (``type(loot).__name__`` e.g. ``GoldOre``); its effect is
applied right after this event, so for gold read the new total on the next frame."""

item_dropped: Event[["ItemDrop"]] = Event("dcmod.item_dropped")
"""An item lies on the ground (`ItemDrop.init` returned): chest and enemy drops,
altars' items, dropped weapons. ``drop.item`` is the `InventItem`; it is picked
up later through `item_picked_up`. Once per drop."""

loot_spawned: Event[["Loot"]] = Event("dcmod.loot_spawned")
"""A loot entity (gold, cells, hearts...) was created through the game's
`Loot.create` factory, which covers the usual drops (enemies, breakables,
chests, piles of gold). Loot built by other code paths is not reported."""

# -- levels -----------------------------------------------------------------

level_entered: Event[["Level", str]] = Event("dcmod.level_entered")
"""A `pr.Level` became the active one (`Level.resume` returned): ``(level,
level_id)`` where ``level_id`` is the biome/level id such as ``"PrisonStart"``
(``level.map.id``). Fires on every level change and when a save is reloaded.
The level's mobs exist already (`mob_spawned` fired for them); the hero is
placed *after* this event (`hero_ready`, `hero_placed`)."""

level_left: Event[["Level", str]] = Event("dcmod.level_left")
"""The active level stops being active: the hero went through an exit
(`Level.hide`) or the level is being disposed (run over, death, return to the
menu): ``(level, level_id)``. Always follows a `level_entered` for the same
level, at most once."""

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

# -- hxbit serialisation ----------------------------------------------------
# The game serialises through `hxbit.Serializer` for saves (one serializer per
# chunk: user, run, game data...) and for every other use of it. The events fire
# for every stream, so tell them apart by the objects written, the class names in
# the stream header (a `Bytes` stream starts with the varstring "HXS", a version
# byte, then one `(name, index, checksum)` entry per class), or by the call stack.

serialize_begin_save: Event[[Serializer]] = Event("dcmod.serialize_begin_save")
"""A serializer started a write (`Serializer.beginSave` returned). Nothing has
been written yet; the next calls on it add objects."""

serialize_end_save: Event[[Serializer, Bytes, int]] = Event("dcmod.serialize_end_save")
"""A serializer finished a write (`Serializer.endSave` returned):
``(serializer, data, position)``. ``data`` is the complete `haxe.io.Bytes` stream
(`data.toHex()` gives its hex); ``position`` is the ``savePosition`` argument
(0 when the caller passed none): the stream bytes before it are caller data
and the HXS header starts there."""

serialize_begin_load: Event[[Serializer, Bytes, int]] = Event("dcmod.serialize_begin_load")
"""A serializer is about to read ``(serializer, data, position)``
(`Serializer.beginLoad`, before it parses the header, so a stream that the game
rejects with ``Missing class ...`` was announced). ``position`` is where the HXS
header starts (0 when the caller passed none)."""

serialize_end_load: Event[[Serializer]] = Event("dcmod.serialize_end_load")
"""A serializer finished reading (`Serializer.endLoad`, before it drops its
input): ``serializer.input`` is still the stream and ``serializer.inPos`` is the
offset just after the last object the game read."""
