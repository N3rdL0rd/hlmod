---
sidebar_position: 1
---

# dcmod gameplay event hooks

Contributor notes for `dcmod.events`. Mod authors only need [dcmod: gameplay events](../dcmod-events.md).

Every hook behind the events is `optional` and `safe`. The hooked game functions:

| Events | Game function |
|---|---|
| `hero_damaged` / `hero_healed` / `hero_died` | `en.Hero.onDamage` / `en.Hero.heal` / `en.Hero.onDie` |
| `mob_spawned` / `mob_damaged` / `mob_killed` | `en.Mob.init` / `en.Mob.onDamage` / `en.Mob.onDie` |
| `item_picked_up` | `en.Hero.applyItemPickEffect` (outermost call only) |
| `loot_picked_up` / `loot_spawned` | `en.Loot.pickUp` (the base every loot class calls first) / `en.$Loot.create` |
| `item_dropped` | `en.inter.ItemDrop.init` |
| `serialize_begin_save` / `serialize_end_save` | `hxbit.Serializer.beginSave` / `endSave` (emitted after the original returns) |
| `serialize_begin_load` / `serialize_end_load` | `hxbit.Serializer.beginLoad` / `endLoad` (emitted before the original runs) |
| `level_entered` / `level_left` | `pr.Level.resume` / `pr.Level.hide` and `pr.Level.onDispose` (`Level.__constructor__` and `Game.activateSubLevel` take by-reference parameters and cannot be hooked) |

`hero_placed` subscribes to `hero_update` for the single frame it needs and unsubscribes again.

Hero attack, dash and jump have no event: the hero's movement and attack states are driven from one large `fixedUpdate` and a state machine with no function that fires once per action with plain parameters.
