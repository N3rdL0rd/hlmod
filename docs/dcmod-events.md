---
sidebar_position: 25
---

# dcmod: gameplay events

On top of the lifecycle events listed in [`dcmod`](./dcmod.md), `dcmod.events`
publishes what happens *inside* a run: hero hits, mobs, loot, items and levels.
Subscribe with `@events.<name>.listen()`; the subscription belongs to your mod
and disappears when it unloads. A listener that raises is logged and never
affects the game or other mods.

```python
MOD_INFO = {"id": "kill_feed", "dependencies": ["dcmod"]}

from dcmod import events

@events.mob_killed.listen()
def on_kill(mob, killer):
    print("a", mob.type, "died", "by the hero" if killer is not None else "")

@events.level_entered.listen()
def on_level(level, level_id):
    print("entered", level_id)          # e.g. "PrisonStart"
```

A game build that lacks a hooked function only disables the events
that need it (with a warning). All arguments are the game's own objects
(`stubs.en.Hero`, `stubs.en.Mob`, ...), so every field and method is available.

Steam Workshop (hscript) mods can subscribe to every event on this page too, behind an off-by-default
setting with a code-execution warning: see [dcmod hscript mods](./dcmod-scripts.md).

## Hero

| Event | Fires |
|---|---|
| `hero_ready(hero)` | the hero is awake in a level (at tile 0,0 - not placed yet) |
| `hero_placed(hero)` | first `hero_update` after each `hero_ready`: the hero is at its real spawn point, `hero.cx`/`hero.cy` are final |
| `hero_damaged(hero, amount, source)` | after the game applied a hit. `amount` = damage actually inflicted (0 if a shield absorbed it), `source` = attacking entity or `None` (traps, falls, poison). Full attack: `hero.lastAtkData` |
| `hero_healed(hero, amount)` | after `Hero.heal`, with the life actually gained (never 0) |
| `hero_died(hero)` | the hero really dies (not when the game prevents the death); `hero.life` is 0, death cinematic not started |

Not provided: hero attack, dash and jump. Poll the hero in `hero_update` if you need them.

## Mobs

| Event | Fires |
|---|---|
| `mob_spawned(mob)` | a mob (any `en.Mob` subclass) finished `Mob.init`; once per mob. A level creates all its mobs while loading, so expect a burst just before the hero is placed |
| `mob_damaged(mob, amount, source)` | after a hit was applied (`amount` inflicted, `source` attacker or `None`) |
| `mob_killed(mob, killer)` | the mob is dying, before its loot and effects. `killer` is the source of the last hit or `None` (`Entity.kill`, cleanup). Once per mob |

## Items and loot

Dead Cells has two separate systems and the events follow them:

* **Inventory items** (weapons, skills, mutations, scrolls, amulets): `item_dropped(drop)` when an item lies on the ground (`drop.item`), `item_picked_up(hero, item, source)` once the hero has it in its inventory. `item.kind` is an enum such as `Weapon("Sword")`; the id is `item.kind.parameters[0]`.
* **Loot entities** (gold, gems, cells, hearts, ammo, boss cells): `loot_spawned(loot)` when the game's `Loot.create` factory makes one (the usual drops; loot built by other paths is not reported) and `loot_picked_up(hero, loot)` when the hero picks it up (just before the loot applies its effect; use `type(loot).__name__` to tell gold from a heart).

## Levels

| Event | Fires |
|---|---|
| `level_entered(level, level_id)` | a `pr.Level` became the active one (every level change, and when a save reloads). `level_id` is the biome id (`level.map.id`), e.g. `"PrisonStart"`. The level's mobs already exist; the hero follows (`hero_ready`, then `hero_placed`) |
| `level_left(level, level_id)` | the level stops being active: the hero used an exit, or the level is being disposed (death, run ended, quit to menu). Always preceded by `level_entered` for the same level, at most once |

Typical order for a run: `run_started`, `level_entered`, `mob_spawned` x N (these
come first while the level is being built), `hero_ready`,
`hero_placed`, ..., `hero_died`, `level_left`, `run_ended`.

## Serialisation

The game serialises with `hxbit.Serializer`: a save is several streams (user, run, game data), each written by its own serializer, and other game code uses it too. These events fire for every stream.

| Event | Fires |
|---|---|
| `serialize_begin_save(serializer)` | a write started; nothing has been written yet |
| `serialize_end_save(serializer, data, position)` | the write finished. `data` is the complete `haxe.io.Bytes` stream (`data.toHex()`); `position` is the offset where the stream header starts (0 unless the caller wrote its own bytes first) |
| `serialize_begin_load(serializer, data, position)` | a read is about to start, before the header is parsed (so a stream the game rejects was announced). `position` is where the header starts |
| `serialize_end_load(serializer)` | the read finished. `serializer.input` is still the stream and `serializer.inPos` is the offset just after the last object the game read |

To tell streams apart, read the class table in the header: a stream starts with the string `HXS`, a version byte, then one `(class name, index, checksum)` entry per class used (a user stream lists `User`, a run stream lists `en.hero.Beheaded` and the level classes). A full game save fires, in order, the user stream, the run stream and the user-and-game-data stream; an in-run autosave fires the user stream and the user-and-game-data stream. The events are observation only: they cannot change the stream.

The hooked game functions are listed in [dcmod gameplay event hooks](./contributing/dcmod-event-hooks.md).
