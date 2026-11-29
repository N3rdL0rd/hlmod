---
sidebar_position: 23
---

# dcmod: game data, languages and saves

Three small APIs for changing what the game *contains*: `dcmod.data` (the
`data.cdb` tables), `dcmod.lang` (text) and `dcmod.saves` (per-slot mod data).
All of them register through `modcore`, so unloading your mod removes its
changes.

## Editing `data.cdb` (`dcmod.data`)

Register edits in `initialize()` (or at import); they apply as the game reads
the file.

```python
from dcmod import data

data.modify("item", "HealthFlask", name="Bigger Flask")
data.set("weapon", "Rapier", "strikeChain[2].power[0]", 40)   # one value, by path
data.clone_weapon("Rapier", "MyRapier", item={"name": "My Rapier"})

@data.patch()
def rebalance(db):                       # full access, any logic
    for line in db["weapon"]:
        line["strikeChain"][0]["coolDown"] *= 0.5
```

### Paths

`data.set(sheet, key, path, value)` (and `Sheet.get` / `Sheet.set` /
`cdb.set(..., target=...)` in `heaps.cdb`) edit one value inside a line without
re-supplying the rest of it. The path syntax is small:

| Syntax | Meaning |
|---|---|
| `power` | field of the line |
| `area.width` | field of an object |
| `strikeChain[2]` | list item (negative counts from the end: `[-1]`) |
| `strikeChain[2].power[0]` | any combination |
| `perks[id=Heavy].level` | the list item whose `id` field equals `Heavy` |

The last segment may name a column the line has no value for yet
(`strikeChain[0].coolDown`); a column the sheet does not have is an error. A bad
path says which segment failed and what is there:

```
weapon 'Sword', path 'strikeChain[5].power': index [5] is out of range (2 items; 0..1)
weapon 'Sword', path 'strikeChain[0].powr': no column 'powr'; columns: power, props, coolDown, ...
```

`Sheet.get(key, path, default)` returns `default` instead of raising;
`decode=True` shows enum values by name and flags as a list of names.

### Removing fields and editing nested lists

`data.set` replaces one value; `data.modify` replaces a whole field (a whole
`strikeChain` too, so two mods editing different strikes would erase each other).
For anything finer there are precise operations, which only touch what they name:

```python
data.unset("weapon", "Rapier", "strikeChain[1].fxId")            # drop a field: the game default applies
data.append("weapon", "Rapier", "strikeChain", {"power": [30], "props": {}, "coolDown": 0.4})
data.insert("weapon", "Rapier", "strikeChain", 1, {...})         # before position 1
data.remove_at("weapon", "Rapier", "strikeChain[2]")
data.merge_list("item", "Rapier", "legendAffixes", [{"affix": "Fire"}], key_field="affix")  # keyed
data.edit("weapon", "Rapier", [{"op": "set", "path": "strikeChain[0].coolDown", "value": 0.2},
                               {"op": "unset", "path": "strikeChain[0].fxId"}])   # several, all or nothing
```

`data.modify(..., field={"$remove": True})` also removes a field. The same
operations exist as methods on `Sheet` for `@data.patch()` functions
(`remove_field`, `append`, `insert`, `remove_at`, `merge_list`, `edit`) and as the
`"edit"` section and `{"$remove": true}` marker of JSON patch documents
(`data.apply_file`, `tools/res.py cdb diff/apply`); see the
[`heaps.cdb` reference](./heaps.md#castledb-heapscdb) for the format and for how
`merge_list` picks its key (the sub-sheet's id column, or `key_field=`).
Almost no Dead Cells sub-sheet has an id column, so index paths are the usual
choice for `strikeChain`.

### Adding and changing columns and sheets

`data.set` needs the column to exist. To give a sheet a field of your own (for example one
your Python or hscript code reads), add the column first:

```python
data.add_column("weapon", "rarity", "3", default=1)                 # int, optional, 1 on every weapon
data.add_column("weapon@strikeChain", "scale", "4", default=1.0)    # a column of the nested strikes
data.add_column("item", "twin", "6:item")                           # reference to an item line
data.set("weapon", "Rapier", "rarity", 3)
data.set("weapon", "Rapier", "glow", True, create=True)             # add_column + set in one step
```

New columns are optional by default, so lines without a value stay valid and the game's own
code ignores the extra field. `default` is written to every existing line (every nested item for a
`sheet@column` sheet). `data.set` on a column that does not exist is logged as an error that
names `add_column`.

The rest of the schema operations:

```python
data.rename_column("item", "note", "memo")             # rewrites every line
data.retype_column("item", "kind", "5:Melee,Ranged,Magic")   # only lossless conversions by default
data.retype_column("item", "tier", "3", convert={"map": {"low": 1, "high": 3}, "default": 2})
data.remove_column("item", "legacy")
data.add_sheet("quest", [{"name": "id", "type": "0", "opt": False}, {"name": "reward", "type": "6:item"}],
               lines=[{"id": "q1", "reward": "Rapier"}])
data.remove_sheet("quest")
```

`retype_column` converts int to float, int/float/bool to string, string/file/id among each other,
enum to string and back, wider enums and flags, and reference to string and back; every other
change needs an explicit `convert` (`"drop"`, a `{"map": ...}` table, or a function) and
otherwise raises with the suggestion. Removing an id column or a sheet that a reference column
elsewhere points at is refused unless `force=True`. The same operations are the `columns`,
`create` and `drop` sections of JSON patch documents (see the
[`heaps.cdb` reference](./heaps.md#changing-the-schema)); `tools/res.py cdb diff` produces them.

When two mods add the same column with the same definition, it is added once. A different
definition of an existing column is logged as a warning and the first one stays. A mod that sets
a column another mod removed reports the remover in the log, and a mod that removes a column
another mod wrote values into warns.

### Validation

`CastleDB.validate()` returns a list of `Problem`s (it never raises on bad
data; `str(problem)` is readable). It finds columns a line has but its sheet
does not, missing or duplicate unique ids, references (`"6:sheet"` columns, also
to `sheet@sub` sub-sheets) to lines that do not exist, with *did you mean*
suggestions, and values of the wrong type (a string in an integer column, an
enum index out of range, a list where an object belongs, a flags value with bits
the column does not declare, a tile position missing its `file`...). Nested lists and
property objects are checked through their `sheet@column` sub-sheets. Custom types
(`customTypes`: constructors with typed arguments) are checked too, and `Sheet.set`
accepts `("Case", arg...)` tuples, enum constructor names and flag-name lists for such
columns; the Steam build declares no custom types, see the reference above.

```python
from heaps.cdb import CastleDB
for problem in CastleDB.load("data.cdb").validate():
    print(problem)
```

You do not have to call it: after the patches run on the game's load, `dcmod`
validates the result and logs **every problem your mods introduced** as a warning,
naming the mod that last changed the line (and, for a reference to a deleted line,
the mod that deleted it). Problems already present in the game's unpatched data
are not repeated. Warnings never block loading: the game still gets the patched
data.

### Overlap warnings and merge order

Patches apply in priority order (a *higher* `priority` runs first, so for the
same value the lowest priority, then the latest registered, wins), each seeing the
previous one's result. When two *different* mods write the same **path** of a line
(or one writes a container the other wrote inside), the log says so and names the path:

```
CastleDB data.cdb: mods mod_a and mod_b both change weapon line 'Rapier' at strikeChain[1].coolDown; the later patch (mod_b) applies on top of the earlier one
```

Mods that write *different* paths of the same line - strike 0's `power` and strike 2's
`coolDown`, an `append` and an edit, merges of different keys - merge silently.
Inserting or removing in front of an index another mod edited shifts that index, which
counts as an overlap. Both patches still apply either way. Adding a clone of a line
does not count as changing the source.

### `clone_weapon`

`data.clone_weapon(source, new_id, item=..., weapon=..., linked="clone", partners=...)` fails with a clear
error (naming similar ids) when `source` has no `item` row, and warns when its
item group is not a weapon group (4 Melee, 5 Ranged, 6 Shield) and it has no
`weapon` row (the game's `FlyingSword` is a Power-group item *with* a `weapon`
row: cloning it is fine, but the copy is not lootable as a weapon).

The item row, the `weapon` row and every sub-sheet (`item@props`, `item@commonProps`,
`item@tags`, `weapon@strikeChain` and its `props`/`area`/`fxProps`/...) are deep
copies with only the key (and the links, below) changed; the clone sits in the source's
group and keeps `group`, `tier1`/`tier2`, `droppable`. `validate()` reports nothing for a clone
beyond what its source already has, and `CastleDB.new_problems` (used for the log) does not
count those as new. Sub-sheet rows have no ids of their own, so nothing collides.

#### Linked weapons

22 weapons belong to a set: off-hand halves (`CrossBow` + `CrossBowOffHand`, the multi, frost
and explosive crossbows, `Lantern` + `LanternOffHand`, `HardLightSword` + `HardLightGun`),
`TickScytheLeft`/`TickScytheRight` and their `CombinedTickScythe` form, `Club` + `ClubBroken`,
`GoldDigger` -> `GoldDiggerEvolved`, `MachetePistol` -> `Pistol`, the snake sword's three items,
`FlyingSword` + `FlyingSwordCallback`.

**How the game links them.** Through `item` row fields, not names:

| Field | Meaning |
|---|---|
| `commonProps.item` | the other half / next form |
| `commonProps.legendaryForm` | the item it becomes (`TickScythe*` -> `CombinedTickScythe`, `MachetePistol` -> `Pistol`) |
| `props.item2` | second partner (snake sword) |
| `commonProps.linkedItems[].item` | list of related items (none of the 22 uses it, dcmod handles it anyway) |
| `commonProps.reqItem` | the Collector's unlock chain; not a partner, rewritten only if it points into the copied set |

A derived id needs no particular shape for the links to work. dcmod picks `<new_id>OffHand` for
`CrossBow` -> `CrossBowOffHand` because that reads naturally.

**What `linked=` does.**

```python
data.clone_weapon("CrossBow", "MyBow")                       # linked="clone": also MyBowOffHand
data.clone_weapon("CrossBow", "MyBow", linked="keep")        # only MyBow; still points at CrossBowOffHand
data.clone_weapon("CrossBow", "MyBow", linked="none")        # only MyBow, links and DualWeapon* tags removed
data.clone_weapon("CrossBow", "MyBow", linked={"CrossBowOffHand": "MyHand"})   # name a partner yourself
data.clone_weapon("CrossBow", "MyBow", partners={"CrossBowOffHand": {"item": {"cellCost": 0}}})
```

* `"clone"` (default) follows every link above outwards (and `item`/`item2` links backwards), recursively,
  copies each linked item (its `item` row and, if it has one, its `weapon` row) under a derived id and
  re-points the links of all copies at each other. A cycle (`CrossBow` <-> `CrossBowOffHand`, the
  three-way snake set, a self link) is copied once. The copied set refers only to itself; the originals
  are untouched. `plan_clone(db, source, new_id, linked)` returns `{original id: new id}`.
* Derived ids keep the partner's name relative to the source's: `CrossBow` -> `CrossBowOffHand` with
  `new_id="MyBow"` gives `MyBowOffHand`; `TickScytheLeft` as `TwinLeft` makes `TwinRight`;
  cloning `ExplosiveCrossBowOffHand` as `MyHandOffHand` makes `MyHand`; `GoldDigger` as `Miner` makes
  `MinerEvolved`. A partner whose name shares no such pattern becomes `<new_id>_<partner id>`
  (`MachetePistol` as `Blade` makes `Blade_Pistol`). A derived id that is taken is an error that says how to
  name the partner (`linked={"CrossBowOffHand": "SomeFreeId"}`); `None` as a value leaves that partner
  uncloned and linked to the original.
* A link you set yourself in `item=` (`item={"commonProps": {"item": "Other"}}`) is left alone; only values
  still equal to the source's are re-pointed. `partners=` overrides fields of a copied partner's rows,
  keyed by its original id.
* `"none"` also removes the `DualWeaponBase`/`DualWeaponOffhand` tags: an item with the tag but no
  partner would make `createPairedItem` fail on pickup.
* Lang keys: the copy of a partner shares the original partner's `name`/`gameplayDesc`/`ambiantDesc`
  keys, like the main weapon does; `dcmod.weapons.define(..., partner_texts=...)` gives partners texts of
  their own.

**What stays bound to the originals.** A few `tool.weap` classes hard-code ids, so a copy of those
still reaches an original there, whatever the data says. This is code, not data, and `linked=` cannot
change it (`dcmod.data.CLASS_LITERALS` lists it; `clone_weapon` logs it at info level, `weapons.define`
warns):

* `CrossBowOffHand.onExecute` refills the ammo of the weapon whose id is exactly `"CrossBow"`: the
  copied off-hand does not refill `MyBow` (only a main `CrossBow` equipped next to it). The other three
  crossbow off-hands, `LanternRanged` and `HardLightGun` use the data link and work.
* `CombinedTickScythe` (the legendary form of the tick scythes) builds its halves from the items
  `"TickScytheRight"` / `"TickScytheLeft"`; the copy of the combined scythe is made of the originals' items.
* `SnakeSwordWeapon` / `SnakeSwordWeaponAlt` swap by `item.clone(false, "SnakeSwordWeaponAlt" / "SnakeSwordWeapon")`
  and `SnakeSwordSwap` only recognises those two ids as its other weapon: after a swap a copied snake
  sword turns into the original items.
* The constructors of `Club` and `ClubBroken` read the legend affixes of the items `"ClubBroken"` /
  `"Club"` (harmless unless you change those affixes on the copy).
* `InventItem.getBaseWeaponDPS` special-cases a few original ids for its damage estimate (display only).

The other linked sets (the other three crossbow pairs, `Lantern`, `HardLightSword`, `GoldDigger`,
`MachetePistol`, `Club` apart from the affix lookup, `FlyingSword`) are fully data driven.

Other limitations:

* The copy shares the source's `name`/`gameplayDesc`/`ambiantDesc` lang keys (and
  icon) unless you override them (`dcmod.weapons.define` does, with `<ID>_NAME` ...).
* A text key is generated as `<ID upper>_NAME`: the game has no two item ids that
  differ only by case, so these are unique, but two of *your* ids differing only in
  case would share keys.
* `weapon` rows are keyed by their `item` column and the sheet has no unique-id
  column, so `validate()` does not flag a duplicate `weapon` row; `clone_weapon`
  refuses a new id that already exists in `item`, which prevents it.

## Languages (`dcmod.lang`)

```python
from dcmod import lang

lang.add({"MY_MOD_HELLO": "Hello!"})                       # every language
lang.add({"MY_MOD_HELLO": "Bonjour !"}, language="fr")
lang.add_file(Path(__file__).parent / "fr.po", language="fr")   # .po or .mo
```

`add_file` reads gettext catalogues, text `.po` or binary `.mo` (either byte
order; the format of the game's own `lang/main.<id>.mo`), in pure Python, into a
msgid -> msgstr table. The header entry is ignored, `fuzzy` and untranslated
(empty) entries are skipped, multi-line strings and escapes (`\n \t \" \\ \xNN`,
octal) are handled, text is UTF-8 unless the header names another charset.
Plural entries are skipped and a `msgctxt` is dropped (the game's text ids are
plain keys). A missing, unreadable or malformed file raises `LangFileError`
naming the file and line when you call `add_file`. It returns a `Registration`
like `lang.add`. `lang.load_file(path)` gives the dict without registering it.

## Saves and Steam Cloud

`saves.data()` keeps one JSON file per mod per slot in `hlmod_data/<mod id>/slots/`,
copied and deleted along with the game's own slot operations.

**Steam Cloud does not sync `hlmod_data/`.** When the cloud is on, the game
routes its own save files through it, so the base save follows the player to
another computer but mod slot data stays behind, and restoring a cloud save can
pair it with older mod data.
`dcmod` logs one warning per session, the first time slot data is opened or
written while the game reports the cloud enabled (`saves.cloud_enabled()`).
`dcmod` does not sync it: keep anything the player cannot afford to lose on
one machine out of slot data, or tell players to copy `hlmod_data/`.
