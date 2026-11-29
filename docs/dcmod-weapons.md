---
sidebar_position: 24
---

# dcmod: custom weapons and assets

`dcmod.weapons` makes new weapons; `dcmod.assets` gets your icons and sounds
in front of the game. A re-skinned or re-balanced weapon takes one call and no
Python class:

```python
MOD_INFO = {"id": "slow_pan", "dependencies": ["dcmod"]}

from dcmod import weapons

weapons.define("SlowPan", base="NunchuckPan",
               name="Slow Pan", description="A heavier frying pan.",
               weapon={"allowCrouch": True})
```

Start a run and type `/giveweapon SlowPan` in the console (`Ctrl+Shift+F1`):
the weapon drops at your feet. It also appears in the game's normal loot
(chests, shops, elite drops) because it is unlocked and in the weapon group
(see [Obtainability](#obtainability)).

## `weapons.define`

```python
weapons.define(new_id, base, *, name=None, description=None, flavor=None, icon=None,
               item=None, weapon=None, data_from=None, unlocked=True, drops=None,
               blueprint_from=(), blueprint_rarity="Common", linked="clone",
               partner_texts=None, partner_base=None) -> Registration
```

One call copies the base weapon's `item` and
`weapon` rows of `data.cdb` ([`data.clone_weapon`](./dcmod.md)), adds the
loot/unlock plumbing, and registers a factory that builds the base weapon's
class for the new item id. Everything is undone when your mod unloads.

| Argument | Meaning |
|---|---|
| `base` | An existing weapon id (`"NunchuckPan"`), a stub class (`stubs.tool.weap.NunchuckPan`), or your Python subclass of a stub class. |
| `name`, `description`, `flavor` | Texts, registered with [`dcmod.lang`](./dcmod.md) under `<ID>_NAME`, `<ID>_GAMEPLAYDESC`, `<ID>_AMBIANTDESC`. Omit them and the copy keeps the base weapon's texts. |
| `icon` | `("file.png", x, y)` or `(file, x, y, size)`: the item picture's atlas tile. |
| `item`, `weapon` | Field overrides for the copied CastleDB rows (`item={"cellCost": 8}`, `weapon={"strikeChain": [...]}`). Column names are the game's own. |
| `data_from` | The id whose rows to copy, when `base` is a class and several (or no) ids use it. |
| `unlocked`, `drops`, `blueprint_from` | How the player gets it, see below. |
| `linked` | What to do with the weapon's partners: `"clone"` (default), `"keep"`, `"none"` or `{partner: new id}`, see below. |
| `partner_texts`, `partner_base` | Texts / class for a copied partner, keyed by the partner's original id. |

`base` as an id needs the game's id -> class mapping, which dcmod ships for the
supported Steam build; on another build `define(base="SomeId")` raises
`WeaponTableError`. `base` as a class always works, as long as `data_from=` names
the rows to copy. `weapons.classes()` returns the mapping. A skill-like weapon
with no `weapon` row, such as `GoldDiggerEvolved`, copies only its `item` row.

### Weapons that come in sets

Off-hand crossbows, the lantern, the hard-light sword, `GoldDigger` and its evolved form, the snake
sword and a dozen more are several items linked in `data.cdb` (the full list and how the game
links them: [`clone_weapon`](./dcmod-data.md#clone_weapon)). `define(..., linked="clone")` (the default)
copies the whole set under derived ids (`define("MyBow", base="CrossBow")` also makes
`MyBowOffHand`), points the links of the copies at each other, and registers a factory for every
copied partner using the partner's own class and constructor arguments.
Unlocking, `drops=False` and cell cost apply to the partners too; blueprints are for the weapon itself.

```python
weapons.define("MyBow", base="CrossBow", name="My Bow",
               partner_texts={"CrossBowOffHand": {"name": "My Reload", "description": "Reloads My Bow."}})
weapons.define("MyBow", base=MyBowClass, data_from="CrossBow",
               partner_base={"CrossBowOffHand": MyOffHandClass})    # your own classes for either half
```

`partner_texts` registers `<NEW_ID>_<PARTNER ID>_NAME` etc.; without it a partner keeps the
original's texts. `linked="keep"` copies only the weapon (its links still
name the originals) and `"none"` makes a lone weapon. A handful of game classes hard-code partner ids
(`CrossBowOffHand`, the snake sword, `CombinedTickScythe`); `define` logs a warning naming those cases,
see [the list](./dcmod-data.md#linked-weapons).

### Behaviour: subclass a native weapon

```python
from dcmod import weapons
from stubs.tool.weap import DashSword

class OtherDashSword(DashSword):
    def fixedUpdate(self):
        super().fixedUpdate()
        self.owner.addCells(10, None)

weapons.define("OtherDashSword", base=OtherDashSword, name="Other Dash Sword")
```

The game's weapon classes (`stubs.tool.weap...`) are subclassable like any
other (see [Subclassing game classes](./subclassing.md)); override whatever
you need and call `super()`. `define` copies the data of the id that maps to
the native ancestor (`DashSword`). A third form, `weapons.register(id,
factory)`, remains for full control: `factory(hero, item)` returns the
`Weapon` itself.

`define` has no "when the hero attacks, do X" shortcuts: a weapon
that behaves differently is a subclass.

A weapon is rebuilt from its item whenever it is equipped or a save loads, so Python
attributes of the subclass (a charge counter) do not survive by themselves. Decorating the
class with `@persist.register` and declaring `__persist__ = ("charges",)` stores them with
the save slot and sets them on the rebuilt weapon; see [dcmod.persist](./dcmod-persist.md).

### Trying a weapon

`weapons.drop("SlowPan")` drops one at the hero's feet (in a run), and the
console command `/giveweapon <id>` calls it.

## Obtainability

* Chests, shops and mob/elite drops draw from the `item` rows that are `droppable`, in a weapon
  group (4, 5, 6), fit the pool's tier (`tier1`/`tier2`: Brutality, Tactic, Survival) and are
  unlocked by the player. There is no per-id weapon loot table to edit.
* A clone keeps the base's `group`, tiers and `droppable`, so it is in the pools automatically.
  `drops=False` takes it out; `drops=None` (default) keeps the base's flag. A weapon in the Power
  group such as `FlyingSword` is not lootable as a weapon, cloned or not.
* An item is unlocked when its `cellCost` is <= 0 and it lacks the `NeedManualUnlock` tag;
  otherwise the player must buy it at the Collector (progress lives in the save, which a mod
  cannot extend). `unlocked=True` (default) sets `cellCost` 0 and removes `NeedManualUnlock`, so
  the weapon is lootable at once on every save. DLC requirements of the base (`dlc` column) are kept.
* `unlocked=False` keeps the base's rules: the weapon appears only after the player finds its
  *blueprint* and spends cells at the Collector. Blueprints come from mobs: each `mob` row has a
  `blueprints` list of `{item, rarity, minDifficulty}` (rarity is a `blueprintDrop` row: Always,
  Common, Uncommon, Rare, Legendary, OverrideLimit). `blueprint_from=["Zombie"]` (or
  `{"Zombie": "Rare"}`) adds those rows. Items tagged `InstantBlueprint`/`UnlockOnPick` skip the
  Collector step: put the tag in `item={"tags": [...]}` if you want that.
* Not covered: the `UnlockInPublicEvent` tag and cinematic/lore-room unlocks, boss-specific drops,
  and Boss Rush / custom-game loot rules.

## Assets (`dcmod.assets`)

```python
from dcmod import assets

assets.add_dir("assets")     # a folder next to your mod; relative to the calling file
assets.replace("sfx/weapon/weapon_pan_hit1.wav", "my_hit.wav")
assets.add_pak("assets.pak")  # or ship the assets as one archive (see below)
```

`add_dir` is a thin wrapper over `heaps.add_overlay_dir`: a loose file at the
same *game resource path* replaces the game's resource when loaded through
`hxd.Res`, and a file at a new path becomes loadable. List game paths with
`python3 tools/res.py pak list <game>/res.pak 'sfx/weapon/*'`. Both calls return
a `Registration`, so unloading your mod removes them. `replace` is
[`heaps.replace`](./heaps.md#replacing-one-resource-heapsreplace): one file for
one game path, read from disk on each load, any size. `add_pak` mounts a `.pak`
(`heaps.pak.PakFile.from_dir("assets").write("assets.pak")`) as a
[layer](./heaps.md#layered-paks-heapsadd_pak) with the same replace/add rule, a
`priority` (higher wins; loose `add_dir` files are priority 0) and no 2 GiB limit;
`replace` beats all layers. A `data.cdb` inside a pak replaces the game's whole
data file (with a warning): keep using `dcmod.data` / `heaps.cdb` patches for data.

What a custom weapon usually needs:

| Need | Where it goes |
|---|---|
| Icon | An atlas PNG of 24 px tiles. The `item` row's `icon` is `{file, x, y, size}`; the game's own are tiles of `cardIcons.png`. Ship your own atlas in the assets folder and set `icon=("mymod_icons.png", 0, 0)`. |
| Sounds | `sfx/...wav` paths in the weapon's `strikeChain` (`sfxCharge`, `sfxRelease`, `sfxHit`). Point them at files you ship (`weapon={"strikeChain": [...]}`) or replace the originals. |
| Effects | `fxId` names an effect in the game's atlases (`NunchukPanAtk/NunchukPanAtkA`). Reuse a game effect. |
| Attack animation | `animId` names an animation in the hero's sprite library. Reuse an existing id. |

Custom weapon art, step by step (offline, game not needed):

* **Item icon.** `icon=` points at an ordinary PNG tile grid, *not* a `.atlas`.
  Draw a 24 x 24 tile (or copy `cardIcons.png`'s grid out of the pak with
  `python3 tools/res.py pak unpack <game>/res.pak out 'cardIcons.png'`), save it as
  `assets/mymod_icons.png` and use `icon=("mymod_icons.png", 0, 0)`.
* **Sprites and effects** are different: they are `atlas/<name>.atlas` + sheet PNGs.
  To re-skin one, `res.py atlas unpack "<game>/res.pak:atlas/<name>.atlas" frames/`,
  edit the untrimmed `frames/<tile>-<index>.png`, then `res.py atlas pack frames/
  assets/atlas/<name>.atlas` and ship `assets/` with `assets.add_dir`. Keep every
  frame's name and index (the game looks tiles up by them).
* **Mob palettes** (`<name>_<variant>_s.png`) round-trip with `res.py colorswap`;
  see [Resource tooling](./heaps.md#resource-tooling).

### Limits

Not supported: building new animation libraries or effect atlases from
scratch (the `.atlas`/`anims` formats and `backFrames` data), new hero
attack animations, and new strike-chain art. A custom weapon reuses
the base weapon's (or any other weapon's) animation and effect ids and can
change its numbers, sounds and icon.

## Resource overlay notes

* The game's `sfx/**/*.wav` files are **Ogg Vorbis** data under a `.wav`
  name. Replace them with Ogg Vorbis files, not RIFF WAV.
