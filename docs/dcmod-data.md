---
sidebar_position: 19.62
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
re-supplying the rest of it. The path syntax is deliberately tiny:

| Syntax | Meaning |
|---|---|
| `power` | field of the line |
| `area.width` | field of an object |
| `strikeChain[2]` | list item (negative counts from the end: `[-1]`) |
| `strikeChain[2].power[0]` | any combination |

The last segment may name a column the line has no value for yet
(`strikeChain[0].coolDown`); a column the sheet does not have is an error. A bad
path says which segment failed and what is there:

```
weapon 'Sword', path 'strikeChain[5].power': index [5] is out of range (2 items; 0..1)
weapon 'Sword', path 'strikeChain[0].powr': no column 'powr'; columns: power, props, coolDown, ...
```

`Sheet.get(key, path, default)` returns `default` instead of raising.

### Validation

`CastleDB.validate()` returns a list of `Problem`s (it never raises on bad
data; `str(problem)` is readable). It finds columns a line has but its sheet
does not, missing or duplicate unique ids, references (`"6:sheet"` columns, also
to `sheet@sub` sub-sheets) to lines that do not exist, with *did you mean*
suggestions, and values of the wrong type (a string in an integer column, an
enum index out of range, a list where an object belongs...). Nested lists and
property objects are checked through their `sheet@column` sub-sheets.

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
data. On the Steam build the unpatched `data.cdb` has 114 problems of its own
(leftover columns in `room`, `item`, `skin`... and one dangling affix reference);
they are not reported at runtime.

### Overlap warnings

When two *different* mods change the same line of the same sheet, the log says so:

```
CastleDB data.cdb: mods mod_a and mod_b both change item line 'Sword'; the later patch (mod_b) applies on top of the earlier one
```

Both patches still apply, in priority then registration order. Adding a clone of
a line does not count as changing the source.

### `clone_weapon`

`data.clone_weapon(source, new_id, item=..., weapon=...)` fails with a clear
error (naming similar ids) when `source` has no `item` row, and warns when its
item group is not a weapon group (4 Melee, 5 Ranged, 6 Shield) and it has no
`weapon` row (the game's `FlyingSword` is a Power-group item *with* a `weapon`
row: cloning it is fine, but the copy is not lootable as a weapon).

Checked against the real `data.cdb` (`python3 tools/check_weapons.py`, offline, reads
`res.pak`): all 141 `weapon` rows clone cleanly through the real patch path. The
item row, the `weapon` row and every sub-sheet (`item@props`, `item@commonProps`,
`item@tags`, `weapon@strikeChain` and its `props`/`area`/`fxProps`/...) are deep
copies with only the key changed; the clone sits in the source's group and keeps
`group`, `tier1`/`tier2`, `droppable`. `validate()` reports nothing for a clone
beyond what its source already has: the game's data ships with 114 stale-column
problems (e.g. `item.legendAffix`, `weapon@strikeChain.fxFrame`), and a clone repeats
those of its source, which `CastleDB.new_problems` (used for the log) does not count
as new. Sub-sheet rows have no ids of their own, so nothing collides.

Limitations:

* **Linked weapons still point at the originals.** The row is copied verbatim, so
  `item.commonProps.item` / `legendaryForm` / `reqItem` and `props.item2` keep naming
  the source's partner: a clone of `CrossBow` has `CrossBowOffHand` as its off-hand
  (whose own link points back at `CrossBow`, not the clone). Affects 22 weapons
  (the crossbow/lantern/tick-scythe/snake-sword/club pairs, `GoldDigger` ->
  `GoldDiggerEvolved`, `MachetePistol`, `HardLightSword`, `FlyingSword`); override with
  `item={"commonProps": {...}}` after cloning the partner too.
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

Checked against the game: all of `lang/main.<id>.mo` from `res.pak` parse (the
French one gives about 6000 entries).

## Saves and Steam Cloud

`saves.data()` keeps one JSON file per mod per slot in `hlmod_data/<mod id>/slots/`,
copied and deleted along with the game's own slot operations.

**Steam Cloud does not sync `hlmod_data/`.** When the cloud is on, the game
routes its own save files through it (`tool.File.saveBytes` uses
`steam.Cloud.write` when the user is logged in and `steam.Cloud.isEnabled()`),
so the base save follows the player to another computer but mod slot data
stays behind, and restoring a cloud save can pair it with older mod data.
`dcmod` logs one warning per session, the first time slot data is opened or
written while the game reports the cloud enabled (`saves.cloud_enabled()`).
Syncing is not attempted: keep anything the player cannot afford to lose on
one machine out of slot data, or tell players to copy `hlmod_data/`.
