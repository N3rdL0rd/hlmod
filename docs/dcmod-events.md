---
sidebar_position: 19.63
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

Every hook behind these events is `optional` and `safe`: a bug in a listener is
logged, and a game build that lacks a hooked function only disables the events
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

`hero_placed` costs nothing per frame after it fired: dcmod subscribes to
`hero_update` for the single frame it needs and unsubscribes again.

Not provided: hero attack, dash and jump. The hero's movement and attack states
are driven from one large `fixedUpdate` and a state machine with no function
that fires once per action with plain parameters, so any hook would either
miss cases or run every frame. Poll the hero in `hero_update` if you need them.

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
actually come first while the level is being built), `hero_ready`,
`hero_placed`, ..., `hero_died`, `level_left`, `run_ended`.

## Which game functions are hooked

| Events | Game function |
|---|---|
| `hero_damaged` / `hero_healed` / `hero_died` | `en.Hero.onDamage` / `en.Hero.heal` / `en.Hero.onDie` |
| `mob_spawned` / `mob_damaged` / `mob_killed` | `en.Mob.init` / `en.Mob.onDamage` / `en.Mob.onDie` |
| `item_picked_up` | `en.Hero.applyItemPickEffect` (outermost call only) |
| `loot_picked_up` / `loot_spawned` | `en.Loot.pickUp` (the base every loot class calls first) / `en.$Loot.create` |
| `item_dropped` | `en.inter.ItemDrop.init` |
| `level_entered` / `level_left` | `pr.Level.resume` / `pr.Level.hide` and `pr.Level.onDispose` (`Level.__constructor__` and `Game.activateSubLevel` take by-reference parameters and cannot be hooked) |
