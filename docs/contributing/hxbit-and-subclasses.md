---
sidebar_position: 6
---

# hxbit and Python subclasses

Contributor reference: what the game's `hxbit.Serializer` writes and reads for ordinary game objects and for instances of a [Python subclass](../subclassing.md) of a serialisable game class, and what that means for mods. `tools/hxbit_probe.py` reproduces every statement here inside a running game.

## Class table

`hxbit.Serializer.CLASSES` lists the 754 serialisable classes; a class's id (`getCLID()`, the static `__clid`) is its index (`tool.InventItem` is 690, `tool.GameData` 686, `User` 6). The ids are fixed per build. A stream names every class it uses in its header, so loading maps names to the running build's ids.

A stream is `HXS` (string), version byte `1`, then `(class name, u16 index, i32 schema checksum)` for each class used, a zero byte, the schema section and the objects. Loading a name that `CLASSES` does not contain fails with `Missing class <name> found in HXS data` before any object is read.

## Plain game objects

`new Serializer()`, `beginSave()`, `addKnownRef(obj)` (or `addAnyRef`), `endSave(null)` returns the `haxe.io.Bytes`. Loading is `beginLoad(bytes, null)`, `getRef(cls, clid)` (or `getAnyRef()`), `endLoad()`. This round trip returns an equal, new object for `tool.InventItem`, `Inventory`, `User`, `tool.GameData` and the hero (`en.hero.Beheaded` loads as `en.hero.Beheaded`). `getAnyRef` returns a `virtual` view of the object, not the class; use `getRef` to get fields.

A save file (`Save.genSave(user, onlyGameData)`) is a 59-byte header followed by zlib data holding one hxbit stream per chunk. A run produces three streams: the user, the run (`pr.Game`, with the hero and every entity of the level; the hero alone is 0.76 MB), and the user with `tool.GameData`. An in-run autosave (`Save.save(user, true)`) writes the first and last. The hero's stream names `tool.hero.weap.BeheadedWeaponsManager` but no weapon class: a weapon slot is a `tool.InventItem` whose `kind` carries the weapon id.

## Python subclass instances

For `class PyItem(InventItem)` with a Python-only attribute:

| Observation | Result |
|---|---|
| `getCLID()` | 690, the same as a plain `InventItem` (the method returns the base class's static) |
| native type name | `<module>.<locals>.PyItem`; it never reaches a stream |
| stream written | byte-identical to a plain `InventItem` with the same field values, apart from the object's uid; the class table lists only `tool.InventItem#690` |
| the subclass's extra native field and Python attributes | not written |
| unserialising it (`getRef`) | a new plain `tool.InventItem`: not the original object, not a `PyItem`, no Python attribute; field values (`kind`, `posID`) are kept |
| as `altItem` of another item, in `Inventory.items`, in the hero's `inventory` | the same: the container loads with plain `tool.InventItem` elements; no exception |
| the game's own save (`genSave`) with a `PyItem` in the hero's inventory | succeeds; the payload contains no `PyItem` or `<locals>` text; `Save.readSave` of it returns a `User` whose hero's inventory holds plain `tool.InventItem`s |
| live objects after saving | untouched; the `PyItem` instance is still in the inventory with its Python state |

So a Python subclass of a serialised class saves as its base class and reloads as its base class. The save stays loadable without the mod. Python state, overridden methods and the subclass's identity are lost on reload.

`Weapon` classes (`tool.Weapon` and its subclasses, including [custom weapons](../dcmod-weapons.md)) are not serialised at all; only the `InventItem` id is, and the game rebuilds the weapon from it after loading.

## Identity of objects across a save and load

A stable key for an object needs a value that the stream stores and the game never rewrites.

| Value | Behaviour |
|---|---|
| `InventItem.permanentId` | assigned in the `InventItem` constructor from `GameData.itemPermaId` (`getNextItemPermanentId`, a counter starting at 0 per run) when a game exists, otherwise `-1`; a serialised field; the same value after `Save.readSave` and after a fresh process loads the file (a weapon item created in a run kept id 259) |
| start-of-run items (`PrisonerCloth`, `StartSword`) | `-1`: created before `Game.ME` exists, no identity |
| `Inventory.onReload` (runs after load) | gives a later item with the same `permanentId` as an earlier one a new id |
| `GameData.curRunId` | `user.userStats.runs` at run start; serialised; equal after load; identifies the run |
| `__uid` of items and the hero | unchanged by `genSave`/`readSave` and by `Save.save(user, true)` in one process and after loading in a fresh process; `Save.syncGameData` runs `Serializer.set_remapIds(true)`, which rewrites the uids of live objects, so it is not a key |
| `GameData.inventory` | a second inventory with the same items (same `permanentId`, other `__uid`) |
| `Weapon` objects | not serialised; `Weapon.item` is the item the weapon was built for, so a weapon's key is its item's key |

`dcmod.persist` keys weapons and items by `"<curRunId>:<permanentId>"`; see [dcmod: persistent state](../dcmod-persist.md). Entities have no stable identity of this kind and need a mod-supplied `persist_key`.

## Limits for mods

- Keep per-run or per-slot data in [`dcmod.saves`](../dcmod.md#per-slot-mod-data-dcmodsaves) (or declare it with [`dcmod.persist`](../dcmod-persist.md)), not in subclass attributes, and re-attach it when the objects exist again (`events.save_loaded`, `hero_ready`).
- A Python subclass has no `hl.Class`, no entry in `CLASSES` and no class id of its own. A mod cannot add a class to a stream: a name outside `CLASSES` makes the whole load fail with `Missing class`, so a save written with such a class would not load without the mod.
- The class table of a stream is readable in Python (`hxbit_probe.parse_hxs_header`); the serializer events in [dcmod: gameplay events](../dcmod-events.md#serialisation) report each stream's bytes.

## Running the probe

`tools/hxbit_probe.py` runs inside the game on a background thread. A mod that calls `start(output_path)` at its top level (after executing the file) starts a new run at the title screen, performs the steps above and writes one line per observation to `output_path`:

```python
MOD_INFO = {"id": "zz_hxprobe", "dependencies": ["modcore", "dcmod"]}
exec(open("tools/hxbit_probe.py").read())
start("hxbit-probe.txt")
```

Only the game's own thread may call into game objects; the probe moves every game call to `scheduler.next_tick`. The probe writes no save except one `Save.save(user, True)` to the working directory's `save/` folder; run it with Steam Cloud writes blocked.
