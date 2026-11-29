---
sidebar_position: 29
---

# dcmod: persistent state for subclasses (`dcmod.persist`)

A [Python subclass](./subclassing.md) of a game class that the game saves is written to the save as its base class and loads as a plain base-class object, so attributes that exist only in Python are lost. `dcmod.persist` keeps the attributes you declare in the mod's [per-slot data](./dcmod.md#per-slot-mod-data-dcmodsaves) and gives them back to the object your own code creates for the same item.

```python
from dcmod import persist, weapons
from stubs.tool.weap import DashSword

@persist.register
class Charged(DashSword):
    __persist__ = ("charges", "tag")      # JSON-serialisable attributes
    charges = 0

    def fixedUpdate(self):
        super().fixedUpdate()
        ...

    def on_restore(self):                 # optional: runs after the values are back
        self.charges = min(self.charges, 10)

weapons.define("ChargedSword", base=Charged, data_from="DashSword", name="Charged Sword")
```

`charges` and `tag` are written to `hlmod_data/<mod id>/slots/<slot>.json` whenever the game saves. When the game loads that save and rebuilds the weapon, `weapons.define` builds a `Charged` through its factory and `persist` sets `charges` and `tag` on it before the game uses it.

## Declaring a class

| Part | Meaning |
|---|---|
| `__persist__` | Tuple of attribute names. Values must survive a JSON round trip (numbers, strings, booleans, `None`, lists and dicts of those). A class-level default is stored like any other value. |
| `persist_key(self)` | Optional method returning a `str` or `int`: the identity of this object across a save and load. Classes without it use the default identity below. |
| `persist_alive(cls, key)` | Optional classmethod for classes with `persist_key`: return whether stored state for `key` is still wanted when a save is written. Without it, state of objects that do not exist at save time is dropped. |
| `on_restore(self)` | Optional method called after stored values were applied. |

`persist.register(cls)` (a class decorator, or a plain call; also exported by `modcore.persist` for other games) checks the declaration when it runs and raises `persist.PersistError` with a message that names the problem: a missing or empty `__persist__`, an attribute listed twice, a native game field (the game's own save stores those), a method, a default that is not JSON-serialisable, or a class with no identity. A class with neither `persist_key` nor a default identity is refused rather than stored under a guessed key. `name=` sets the key the class's state is stored under (default: the class's qualified name); two classes of one mod cannot share a name.

The registration belongs to the mod that makes it: unloading or reloading the mod removes it and restores the class's `__init__`.

## Identity per kind of object

| Object | Key | Notes |
|---|---|---|
| `tool.Weapon` subclasses (including custom weapons) | `"<run>:<permanentId>"` of the weapon's item | The key follows the `InventItem` the weapon was built for. |
| `InventItem` subclasses | `"<run>:<permanentId>"` of the item itself | |
| anything else (entities, the hero, ...) | none | Give the class a `persist_key`; `register` refuses it otherwise. |

`<run>` is the number of the run in progress (`GameData.curRunId`, stored in the game's save). `permanentId` is a per-run counter the game assigns to every item created while a run exists; it is part of the item's own save data. Items created before a run exists have the id `-1`, among them the starting equipment; they have no identity, so a registered object for such an item is not stored and a warning names its class once.

Limits of the identity:

- Two items with the same `permanentId` in one inventory (a clone that keeps the id) are renumbered by the game when a save loads; the later one loses its stored state.
- A new run has a new run number, so state never carries over between runs.
- A mod's own `persist_key` must return the same value after a save and load, and must not depend on Python objects or the process.

## What happens when

| Moment | Effect |
|---|---|
| The game saves (`Save.save`) | State of every live registered object is written to the slot's mod data. Entries whose item no longer exists in the saved run (hero inventory and game-data inventory) are removed. |
| The game disposes a weapon object | Its state is remembered for the next weapon built for the same item (equipping a weapon builds a new `Weapon` object). |
| The game builds a weapon through a registered factory | State for the item's key is applied and `on_restore` runs. |
| You create an object yourself | `persist.restore(obj)` applies stored state and runs `on_restore`; it returns whether anything was stored. |
| Slot copy and delete | The mod data follows the slot ([`dcmod.saves`](./dcmod.md#per-slot-mod-data-dcmodsaves)). |

Other functions: `persist.state(obj)` returns the JSON form of the declared attributes; `persist.key(obj)` returns the key; `persist.forget(obj)` or `persist.forget(cls, key)` removes the stored state of one identity; `persist.snapshot(obj)` remembers the state of an object you are about to drop; `persist.unregister(cls)` ends a registration made outside a mod.

## What is and is not restored

- Restored: the declared attributes, onto the object your factory (or your call to `persist.restore`) creates for the same item.
- Not restored: the loaded object is a plain base-class object and stays one. Python subclass objects are not re-created from the save for classes whose instances the game loads itself (items in the inventory). Restore state when your code builds the subclass instance (weapons: automatically).
- The game's save does not contain the state. A save written with persisted state loads normally without the mod; the state stays in the mod data and is applied again when the mod is back.
- The state is not synced by Steam Cloud ([`dcmod.saves`](./dcmod.md#per-slot-mod-data-dcmodsaves) has the details).

## Limits and failures

- One mod's persisted document is limited to 256 KiB of JSON (`persist.MAX_BYTES`). A save that would exceed it keeps the previous document and logs a warning naming the mod.
- A document written by a newer format version is left untouched and not read.
- Errors while capturing or restoring (a value that is not JSON-serialisable, a failing `persist_key`, `on_restore` or store) are logged with the mod id. They never stop a save or a load; the affected object is skipped.
- State is written when the game saves with `Save.save`. A direct call of `Save.genSave` does not write it.
