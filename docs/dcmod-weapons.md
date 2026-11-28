---
sidebar_position: 19.7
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

One call does what used to take three: it copies the base weapon's `item` and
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

`base` as an id needs the id -> class table (next section). `base` as a class
does not, as long as `data_from=` names the rows to copy.

### Weapons that come in sets

Off-hand crossbows, the lantern, the hard-light sword, `GoldDigger` and its evolved form, the snake
sword and a dozen more are several items linked in `data.cdb` (the full list and how the game
links them: [`clone_weapon`](./dcmod-data.md#clone_weapon)). `define(..., linked="clone")` (the default)
copies the whole set under derived ids (`define("MyBow", base="CrossBow")` also makes
`MyBowOffHand`), points the links of the copies at each other, and registers a factory for every
copied partner that the game builds through `tool.Weapon.create` with the partner's own class and
constructor arguments (the evolved form of `GoldDigger` is `GoldDigger(hero, item, True)`).
Unlocking, `drops=False` and cell cost apply to the partners too; blueprints are for the weapon itself.

```python
weapons.define("MyBow", base="CrossBow", name="My Bow",
               partner_texts={"CrossBowOffHand": {"name": "My Reload", "description": "Reloads My Bow."}})
weapons.define("MyBow", base=MyBowClass, data_from="CrossBow",
               partner_base={"CrossBowOffHand": MyOffHandClass})    # your own classes for either half
```

`partner_texts` registers `<NEW_ID>_<PARTNER ID>_NAME` etc.; without it a partner keeps the
original's texts. `linked="keep"` is the old behaviour (only the weapon is copied, its links still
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

`define` deliberately has no "when the hero attacks, do X" shortcuts: a weapon
that behaves differently is a subclass.

### Trying a weapon

`weapons.drop("SlowPan")` drops one at the hero's feet (in a run), and the
console command `/giveweapon <id>` calls it.

## The game's id -> class table

The game maps an item id to a weapon class in one hard-coded `switch` inside
`tool.$Weapon.create`. `weapons.define(base="NunchuckPan")` needs that mapping,
which exists nowhere as data, so it is extracted once per game build into
[`mods/dcmod/weapon_classes.json`](https://github.com/N3rdL0rd/hlmod/blob/main/mods/dcmod/weapon_classes.json)
by `tools/gen_weapon_classes.py`:

```sh
PYTHONPATH=vendor/crashlink python3 tools/gen_weapon_classes.py "/path/to/Dead Cells/hlboot.dat"
```

(About a minute; decompiles one function; no game needed.) The table is keyed
by the SHA-256 of the *original* `hlboot.dat` (the one hlmod reports before its
bytecode patches), so one file can carry several game versions; running the
tool for another build adds it. The Steam build this was written against
(`59350cad475a...`, 141 weapon ids) is included.

On a build that is not in the file, `dcmod` still loads and everything else
works; `define(base="SomeId")` raises `WeaponTableError` saying exactly this
and how to regenerate. Passing a class as `base` (with `data_from=`) works on
any build. `weapons.classes()` returns the table.

Some ids construct their class with extra arguments (`GoldDiggerEvolved` is
`GoldDigger(o, i, true)`); the table records them and `define` passes them on.

## Obtainability

How a weapon id becomes obtainable in an ordinary run was worked out from the
game's own code, not guessed:

* **Loot pools are built from `Data.item`, not from lists of ids.**
  `level.LootGen.initPools` keeps every `item` row that is `droppable`, whose
  `group` is a weapon group (4, 5, 6) and whose tier (`tier1`/`tier2`:
  Brutality, Tactic, Survival) fits the pool, and that the player has
  *unlocked*. Chests, shop stalls, mob and elite drops all draw from these
  pools. There is no per-id weapon loot table to edit.
* **A clone is therefore in the pools automatically**: `data.clone_weapon`
  keeps the base's `group`, tiers and `droppable`. `drops=False` takes it out;
  `drops=None` (default) keeps the base's flag.
* **Unlocked** is decided by `ItemMetaManager.hasUnlockedItem(id)`: true when
  the row's `cellCost <= 0` and it lacks the `NeedManualUnlock` tag, otherwise
  true only once the player has bought it at the Collector (progress stored in
  the save, which a mod cannot extend). `unlocked=True` (default) sets
  `cellCost` 0 and removes `NeedManualUnlock`, so the weapon is lootable at
  once on every save with no save state of its own. DLC requirements of the
  base (`dlc` column) are kept.
* **`unlocked=False`** leaves the base's rules: the weapon appears only after the
  player finds its *blueprint* and spends cells at the Collector. Blueprints
  come from mobs: each `mob` row has a `blueprints` list of `{item, rarity,
  minDifficulty}` (rarity is a `blueprintDrop` row: Always, Common, Uncommon,
  Rare, Legendary, OverrideLimit) read by `LootGen.addBlueprintOnMobs`.
  `blueprint_from=["Zombie"]` (or `{"Zombie": "Rare"}`) adds those rows.
  Items tagged `InstantBlueprint`/`UnlockOnPick` skip the Collector step: put the tag
  in `item={"tags": [...]}` if you want that.
* Not covered: the `UnlockInPublicEvent` tag and cinematic/lore-room unlocks
  (hand-built game scripts), boss-specific drops (`genTags` bit 2 mobs use a
  different path), and Boss Rush / custom-game loot rules.

What was verified, and what was not, is listed at the end of this page.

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
  frame's name and index (the game looks tiles up by them). The packed files
  follow the shipped format, but a replaced atlas has not been tried in-game.
* **Mob palettes** (`<name>_<variant>_s.png`) round-trip with `res.py colorswap`;
  see [Resource tooling](./heaps.md#resource-tooling).

### Limits

Not attempted: building new animation libraries or effect atlases from
scratch (the `.atlas`/`anims` formats and `backFrames` data), new hero
attack animations, and new strike-chain art. A custom weapon today reuses
the base weapon's (or any other weapon's) animation and effect ids and can
change its numbers, sounds and icon.

## Resource overlay notes

* The game's `sfx/**/*.wav` files are **Ogg Vorbis** data under a `.wav`
  name. Replace them with Ogg Vorbis files, not RIFF WAV.
* A loose file replacing a resource used to crash Dead Cells during start-up
  (`path() not implemented` from `Assets.init`): the overlay's file entry now
  answers `path`, `directory`, `extension` and the availability getters itself.
* Replaced and transformed resources are served on every way the game reads
  an entry, not just `getBytes`: images too (`Image.getSize` probes the header
  through the entry's `open`/`read` stream, which used to see nothing of a
  loose file), `getSign`, and directory listings, so a loose-only file shows up
  in `Res.load(dir).entry.iterator()`. Dead Cells does not stream sound or music
  from the entry; the whole file is read, so Ogg size is no obstacle. What the
  game reads, per resource class, is tabulated in [heaps](./heaps.md#what-dead-cells-actually-reads).

## What was verified

Live, in the real game (Steam build `59350cad475a`), by scripts and a
self-driving test mod run through `/tmp/dc-live.sh`:

* `define` from an id (`NunchuckPan`), from a plain stub class `Pan`, and from a
  Python subclass (`DashSword` subclass): the `item`/`weapon` rows exist in
  `Data.item`/`Data.weapon` with the overridden fields, the lang keys are set,
  `Data.mob` Zombie got the `LockedPan` blueprint row, `weapons.verify()` is clean.
* `tool.Weapon.create(hero, InventItem(Weapon("SlowPan")))` with a real hero
  returns a `NunchuckPan`; `"MyDash"` returns the Python subclass; built-in ids are
  untouched.
* The game's own `ItemMetaManager.hasUnlockedItem` says yes for `unlocked=True`
  weapons and no for `unlocked=False` and for the locked built-in base; applying
  `LootGen`'s pool filter (`droppable`, group 4-6, unlocked) with the game's
  function includes the unlocked clones and excludes `drops=False` and locked ones.
* `weapons.drop("MyDash")` and `ItemDrop.onActivate` equip the weapon
  (`hasWeaponEquipped`), and its Python `fixedUpdate` runs (cells 0 -> 900).
* `assets.add_dir` replaces a real resource (`sfx/weapon/weapon_nunchukpan_hit1.wav`:
  the game's 9104-byte file became the 12988-byte file in the directory) and
  `assets.replace` serves a different file for another resource, both read through
  `hxd.Res.load(...).entry.getBytes()`; untouched resources still come from `res.pak`.
* Streamed paths, live: with `heaps.replace` on one `sfx/weapon` file and a
  `heaps.transform` on another, reading them through a real `hxd.fs.FileInput`
  (the stream `Image.getSize` uses) returned the replacement and the
  transformed bytes, `Sound.getData` decoded both, a loose-only directory
  listed and `exists` found it, and the game started with no errors.
* `tools/gen_weapon_classes.py` regenerated the table (141 ids). The table and the `weapon`
  sheet (141 rows) differ by two: `GoldDiggerEvolved` has an `item` row but no `weapon` row
  (a skill-like weapon: `define` clones just the item row, constructor arg `True`), and
  `FlyingSword` has a `weapon` row but no table entry (and is in the Power group, so
  clones of it are not lootable as weapons).
* Offline, against the real `data.cdb` (`python3 tools/check_weapons.py`; ~90 s): `clone_weapon`
  of each of the 141 weapons that have an item and a weapon row: 141 checked, 141 clean
  (no new validator problems, sub-sheets copied, group/tiers/droppable kept, no lang-key
  clash); `define` data side (defaults, `unlocked=False` with `drops=False` and
  `blueprint_from`, `name`/`description`/`flavor`/`icon`, item overrides, path edits on the
  clone) on `Rapier`, `FastBow`, `ParryShield`, `GoldDiggerEvolved`, including the factory's
  extra constructor args. Linked weapons (off-hands, legendary forms): `linked="clone"` copies the
  whole set and re-points it, all 22 checked offline, see [`clone_weapon`](./dcmod-data.md#clone_weapon).

Not verified: a *natural* drop from a chest/mob in a real run (the pool filter above is
reproduced, not observed; it needs a human run: start a run with the
playtest mod and keep opening chests, or check the console `/giveweapon`), picking up
and unlocking a `blueprint_from` blueprint at the Collector (data only), a custom
icon atlas rendering in the inventory (`icon=`), attacking with a re-skinned weapon
(the base class drives the base's animations and effects), the `/giveweapon`
console command itself (it calls the verified `weapons.drop`), and any game build
other than the Steam one above. For linked sets: a cloned pair equipped and fired in a fight (only
`createPairedItem` and `Weapon.create` were run live), and the hard-coded-id cases in
[`clone_weapon`](./dcmod-data.md#linked-weapons).
