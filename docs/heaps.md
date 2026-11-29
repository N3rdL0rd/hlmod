---
sidebar_position: 19
---

# Heaps resource overlay

`mods/heaps` lets a mod add or override game assets - textures, sounds, data files - without depending on Dead Cells or any other particular Heaps game's asset layout. It ships with hlmod (not `modcore`, since not every HashLink game uses [Heaps](https://heaps.io/)), and a mod opts in with an ordinary dependency:

```python
MOD_INFO = {"id": "my_mod", "dependencies": ["heaps"]}

import heaps
from pathlib import Path

def initialize():
    heaps.add_overlay_dir(Path(__file__).parent / "res")
```

Any file placed under that directory wins over the game's own copy at the same relative path - no `.pak` unpacking, no CastleDB awareness. Overlay internals: [Heaps overlay internals](./contributing/heaps-overlay.md).

## Large resources: what is eager and what is left alone

Everything the overlay serves for a changed resource comes from bytes it holds in memory (or, for a big loose file, reads from disk in ranges):

```python
heaps.configure(max_transform_size=32 * 2**20, cache_size=128 * 2**20)   # the defaults
```

* **Transforms are eager, up to a size limit.** The whole original is read, rewritten and cached. The limit is `max_transform_size` unless the transform sets its own `max_size`. A resource over a transform's limit (a long music Ogg that a broad `sfx/*` or `*` pattern happens to match) is **not** transformed by it: the game gets the resource without that transform and `heaps` logs once per resource and transform, `Not applying resource transform '<pattern>' from mod <id> to <path>: <n> bytes is over max_transform_size=<limit>`, or `its max_size=<limit>` for a transform with an override. Other transforms on the same resource still run; limits are checked against the size each transform would receive.
* **Loose files and `heaps.replace` files are always served**, whatever their size. A transform that matches one over its limit is skipped with the same log line.
* **`max_size` transforms large resources on purpose.** `heaps.transform(pattern, fn, max_size=300 * 2**20)` applies `fn` to resources up to that size. While `fn` runs, the source and the result are both in memory, and the result then stays in the cache, so a resource of *n* bytes costs about 2*n* bytes of RAM. `cache_size` is raised to at least the largest `max_size`, otherwise a result over the bound would be recomputed on every read.
* **`view=True` avoids copying the source.** `fn` receives a read-only `memoryview` instead of `bytes`. For a resource served from a mounted pak this is the memory-mapped archive itself, so a transform that only reads it and builds a new `bytes` (a patch of a few ranges, a hash) holds the source once, not twice. The view is valid only during the call. Resources from loose files and from the game's own filesystem are read into memory in either case. A transform still returns whole `bytes`, so the result is always held in memory.
* **The cache is bounded** (`cache_size`, least-recently-used, never smaller than `max_transform_size` or the largest `max_size`). A loose file bigger than the cache is not held in memory; it is read from disk on demand.
* Untouched resources are never read by the overlay.

The cache is cleared when a transform is added or removed (and when `heaps.cdb` patches change); call `heaps.invalidate_cache()` if your transform's output depends on something else that changed. A loose file edited on disk is noticed by its modification time the next time the game loads it.

## Replacing one resource: `heaps.replace`

```python
heaps.replace("sfx/weapon/hit.wav", Path(__file__).parent / "my_hit.ogg")
```

Serves one file for one game path, with no directory layout needed and no size limit. It wins over every layer (loose directories and paks), first registration first; the registration is removed when the mod unloads. `dcmod.assets.replace` is this call.

A replaced path shows in the listing of its directory (`FileEntry.iterator`, `Loader.dir`, `heaps.fs.list`): a new path is added, a path the game already has stays listed once. Directories that exist only because of a replaced path (`rep/sub/x.bin` creates `rep` and `rep/sub`) exist and list too. Removing the registration, or unloading the mod, removes the path and such directories from listings.

## Ordering and precedence

`add_overlay_dir` and `add_pak` can be called any time - from a mod's own `initialize()` or later - and are queued until the game's resource loader exists.

One deterministic order decides which file the game gets for a path:

| Rank | Source | Tie-break |
|---|---|---|
| 1 | `heaps.replace(path, file)` | first registered wins |
| 2 | layers: `.pak` archives (`add_pak`) and loose directories (`add_overlay_dir`), ordered by `priority` | higher `priority` wins; equal priority: first registered wins (so load order, see [Mods, hooks and events](./mods-hooks-events.md#discovery-and-load-order), is the default order) |
| 3 | the game's own resources (`res.pak`, `res1.pak`, ...) | - |

A loose directory's default priority is `0`, the same as a pak's. `transform`s and `heaps.cdb` patches are not layers: they rewrite whatever the table above picked. If the best layer holds a *directory* at a path, directories from all layers merge in listings; if it holds a file, that file wins.

## Layered paks: `heaps.add_pak`

Heaps games layer `.pak` files. `heaps` does the same entirely on the Python side, without ever touching `res.pak`:

```python
reg = heaps.add_pak(Path(__file__).parent / "assets.pak", priority=10, name="mymod-assets")
# build one with heaps.pak.PakFile.from_dir("assets").write("assets.pak"), or tools/res.py
```

* Every file in the archive appears in the game's resource tree: a path the game has is replaced, a new path becomes loadable, directories merge in listings (each name once), `heaps.transform` applies like to any resource, and `max_transform_size` / `cache_size` apply (see [Large resources](#large-resources-what-is-eager-and-what-is-left-alone)).
* The archive is opened at once with `PakFile.open` (zero-copy `mmap`) and read lazily: gigabytes are fine, there is no 2 GiB limit (that limit is the *game's* pak reader). A missing file raises `FileNotFoundError`, an invalid one `heaps.pak.PakError`, both at registration.
* A path in two layers with different content logs **one** warning naming both layers (and their mods); a lower copy with the same size and Adler-32 as the winner is silent. Layers are named `<mod id>:<file>` unless you pass `name=`.
* **`data.cdb`**: a pak that contains `data.cdb` replaces the game's file wholesale (that is how pak layering works) and logs a warning recommending `heaps.cdb` / `dcmod.data` patches, which merge across mods. Those patches still apply on top of a layered `data.cdb`: they are transforms.
* **Unmount**: closing the `Registration`, or unloading the owning mod (also a hot reload), removes the layer, drops every cached resource and closes the `mmap`. The game then sees the layers below again. Resources the game already *loaded* (decoded images, sounds) stay loaded - hlmod cannot recall them - and an entry object the game still holds for an unmounted layer raises "file not found" on its next read. Reloading the mod mounts the layer again (and the next read sees a rebuilt archive). Note that a mounted pak is memory-mapped, so on Windows it cannot be replaced while mounted (`PakFile.write` reports it; close the registration first).
* Limits: the archive is indexed once when mounted (path -> entry), so changes to the file afterwards are not seen until it is remounted; a pak that holds a file where a higher layer holds a directory of the same name loses to the directory.

### The Python view: `heaps.fs`

`heaps.fs` is a `heaps.layers.LayeredFS`: the same resolution as a plain, game-independent Python object. In the game its base is the original `hxd.fs.FileSystem`; in unit tests pass a dict or a `PakFile` as `base` (or none).

```python
from heaps.layers import LayeredFS
fs = LayeredFS({"data.cdb": b"{}"})              # base: dict, PakFile, or any exists/is_dir/read/listdir object
layer = fs.mount_pak("mod.pak", priority=5, name="mod")
fs.read("sfx/hit.wav")                            # bytes, precedence + transforms (transform=False for raw)
fs.exists(p); fs.is_dir(p); fs.entry(p)           # entry: .origin .size .read() .view() .checksum()
fs.list("sfx"); fs.paths("sfx/*.wav")             # merged listings, each name once
fs.source_of("sfx/hit.wav")                       # "replace", a layer name, "game", or None
fs.layers()                                       # [LayerInfo(name, kind, priority, owner, path, entries)], best first
fs.unmount(layer)
```

## Rewriting resources: `heaps.transform`

Replacing a file wholesale is the blunt tool. To *edit* one - append a line to a
language file, tweak a config, patch a database - register a transform:

```python
heaps.transform("lang/*.po", lambda path, data: data + b'\nmsgid "hi"\nmsgstr "hello"\n')
```

`fn(path, data)` gets the bytes the game would read (the original, or a loose
overlay or pak layer file that replaced it) and returns the bytes it should see. Transforms
match by `fnmatch` glob, chain by priority then registration order, and are
removed when their mod unloads. Every access path sees the rewrite (`getBytes`,
`getText`, the entry's `open`/`read` stream, `readBytes`), computed once and
cached; a transform skips resources over its size limit (see
[Large resources](#large-resources-what-is-eager-and-what-is-left-alone) for
`max_size=` and `view=True`). A
transform that raises is logged and skipped.

## CastleDB: `heaps.cdb`

Most Shiro/Motion Twin games keep their data in a [CastleDB](https://castledb.org/)
`.cdb` file - plain JSON. `heaps.cdb` parses it into a small live model and
patches it as the game reads it, through `heaps.transform`:

```python
from heaps import cdb

cdb.add("item", {"id": "MyPotion", "name": "My Potion"}, group="Potions")
cdb.modify("item", "HealthFlask", name="Bigger Flask")
cdb.remove("item", "Junk")
cdb.apply_file(Path(__file__).parent / "balance.json")   # a patch document

@cdb.patch(priority=10)
def rebalance(db: cdb.CastleDB) -> None:       # full access
    for line in db["weapon"]:
        line["strikeChain"][0]["coolDown"] *= 0.5
```

Patches run in **priority** then registration order (a *higher* `priority` runs
*earlier*, so among patches that write the same value the one that runs last -
lowest priority, then latest registered - wins) on top of any loose `data.cdb`
overlay, and are owned by their mod. A patch that raises is rolled back and
skipped, so one broken mod cannot corrupt the data the others see. Patches only
affect reads *after* they are registered - register in `initialize()`. The
helpers `set`, `unset`, `append`, `insert`, `remove_at`, `merge_list`, `edit`,
`remove` and `apply_file` take `priority=`; use `register` for the rest.

A line's key is its CastleDB unique-id column, falling back to a column named
`id`/`item`/`name`. Separators (the group headings CastleDB draws) shift
correctly on insert and remove.

### Patch documents

A *patch document* is a JSON-able dict, so you can hand-write it, ship it as a
file, or generate it. Per sheet, applied in the order `remove`, `modify`, `edit`, `add` (schema sections
come first and last, see [Changing the schema](#changing-the-schema)):

```json
{"item": {"add": [{"id": "MyPotion", "name": "My Potion"}],
          "modify": {"HealthFlask": {"name": "Bigger Flask", "gameplayDesc": {"$remove": true}}},
          "edit": {"MyPotion": [{"op": "merge", "path": "legendAffixes", "key": "affix", "value": [{"affix": "Fire"}]}]},
          "remove": ["Junk"]},
 "weapon": {"edit": {"Rapier": [
     {"op": "set",    "path": "strikeChain[1].power[0]", "value": 40},
     {"op": "unset",  "path": "strikeChain[0].fxId"},
     {"op": "append", "path": "strikeChain", "value": {"power": [30], "props": {}}},
     {"op": "insert", "path": "strikeChain", "at": 1, "value": {"power": [12], "props": {}}},
     {"op": "remove", "path": "strikeChain[2]"}]}}}
```

* `modify` replaces the listed fields whole. The reserved value
  `{"$remove": true}` **removes** the field instead, so the game's default
  applies (an object with exactly that one key can therefore not be stored as a
  value through `modify`; use a `set` edit for that).
* `edit` changes part of a line in place, so two patches touching different
  strikes compose. Operations run in order and the line is restored if one fails.
  Paths are the `Sheet.get/set` paths (below); `at` for `insert` is `0..len`
  (negative counts from the end, like `list.insert`); `remove` takes a path
  ending in `[n]` or `[field=value]`; `unset` takes a path ending in a field.
* The whole document is **all or nothing**: any error (unknown sheet, line, path,
  operation, or a value a column cannot hold) restores every sheet it touched
  and raises `CdbError` naming the culprit.
* `CastleDB.diff(modified)` (and `tools/res.py cdb diff`) emits exactly this:
  scalar changes in `modify`, removed fields as `{"$remove": true}`, and changes
  inside nested objects and lists of objects (`strikeChain`, `props`...) as `edit`
  operations - lists are aligned by content so an inserted strike is one
  `insert`, not a rewrite of every later strike. Column and sheet changes become
  the schema sections below. `A.apply(A.diff(B))` equals `B`, apart from the order
  of sheets and of lines in sheets without an id column.

### Changing the schema

A mod can add, remove, rename and retype columns and add or remove sheets. A new
column is **optional** by default, so a line without a value for it is valid and
code that does not know the column ignores the extra field in the JSON; the
game's own readers keep working.

```python
cdb.add_column("weapon", "rarity", "3", default=1)            # "3" int, "4" float, "2" bool, "1" string
cdb.add_column("weapon@strikeChain", "scale", "4", default=1.0)   # a column of a nested list
cdb.add_column("item", "twin", "6:item")                      # reference to an item line
cdb.add_column("item", "drops", "8", sub={"columns": [{"name": "id", "type": "1"}, {"name": "n", "type": "3"}]})
cdb.rename_column("item", "note", "memo")
cdb.retype_column("item", "kind", "5:Melee,Ranged,Magic")     # enum with an extra name: lossless
cdb.remove_column("item", "legacy")
cdb.add_sheet("quest", [{"name": "id", "type": "0", "opt": False}, {"name": "reward", "type": "6:item"}],
              lines=[{"id": "q1", "reward": "Rapier"}])
cdb.remove_sheet("quest")
```

The same operations exist as `Sheet.add_column`, `remove_column`, `rename_column`,
`retype_column`, `move_column`, `edit_props`, `set_separators` and
`CastleDB.add_sheet`, `remove_sheet` for `@cdb.patch()` functions. In a patch document
they are these sections of a sheet (a sub-sheet is addressed as `sheet@column`):

```json
{"weapon": {"columns": [
     {"op": "add", "name": "rarity", "type": "3", "default": 1},
     {"op": "add", "name": "perks", "type": "8", "sub": {"columns": [{"name": "id", "type": "1"}]}, "at": 2},
     {"op": "rename", "name": "old", "to": "new"},
     {"op": "retype", "name": "kind", "type": "1"},
     {"op": "retype", "name": "level", "type": "3", "convert": {"map": {"low": 1, "high": 3}, "default": 2}},
     {"op": "remove", "name": "legacy"},
     {"op": "move", "name": "rarity", "at": 0}],
     "props": {"displayColumn": "id", "hasGroup": {"$remove": true}},
     "separators": [0, 4]},
 "quest": {"create": {"columns": [{"name": "id", "type": "0", "opt": false}], "props": {}},
           "add": [{"id": "q1"}]},
 "oldSheet": {"drop": true}}
```

* Order: sheets are created, then each sheet's `columns` and `props` apply, then its
  `remove`, `modify`, `edit`, `add` and `separators`, then sheets are dropped. Lines in
  `modify`/`edit`/`add` therefore use the new column names.
* `add` takes `name`, `type` (a CastleDB type string: `"0"` id, `"1"` string, `"2"`
  bool, `"3"` int, `"4"` float, `"5:A,B"` enum, `"6:sheet"` reference, `"8"` list,
  `"10:A,B"` flags, `"17"` properties...), `opt` (default `true`), `default`
  (written into every existing line, or nested item for a sub-sheet column, that has no value;
  enum and flags defaults may be names), `at` (position, default last), `display`,
  `kind`, and for a list or properties column `sub` (`{"columns": [...], "props": {...}}`,
  the columns of its `sheet@column` sub-sheet). An id column (`"0"`) cannot be added to a sheet
  that already has lines.
* A column already present with the same type and `opt` is left as it is, so two mods adding
  the same column compose. A different definition is an error; through `cdb.add_column`,
  `cdb.add_sheet` and `cdb.apply_file` it is a logged warning instead and the first definition
  stays.
* `remove` also deletes the column's values and, for a list or properties column, its
  sub-sheets. It is refused while a reference column elsewhere (`6:sheet`) points at the sheet
  that the removed id column identifies, or at the removed sub-sheets; `"force": true` overrides.
* `rename` rewrites the value in every line, renames the sub-sheets of a list or properties
  column, and updates `displayColumn`/`displayIcon` and references to those sub-sheets.
* `retype` converts existing values. `convert` is `"auto"` (the default) or omitted:
  only conversions that cannot lose a value - int to float, int/float/bool to string, id,
  string and file among each other, reference to string and back (every value must name a
  line), enum to string and back (every value must be a name), enum to enum and flags to
  flags when every value in use keeps its name, float to int when all values are whole. Any other
  change is an error that suggests an explicit rule: `{"map": {old: new}, "default": value}`
  (keys are the old value, or its JSON text for numbers; without `default`, an unmapped value is
  an error) or `"drop"` (discard the values). `opt`, `display` and `kind` can change the same way
  (`{"$remove": true}` drops `display`/`kind`). A list or properties column cannot change type.
  Nothing changes unless every converted value is valid in the new type.
* `props` merges into the sheet's `props` like `modify` (`{"$remove": true}` removes a key);
  `separators` replaces the separator positions (one per `separatorTitles` entry). `create`
  takes `columns` (as `add`, without `default` and `at`) and `props`; the sheet is appended and
  its lines come from `add`. A sheet already present with the same columns and props is left
  as it is. `drop` is `true` or `{"force": true}`: a sheet that another sheet's reference column
  still points at is refused without `force`. Sub-sheets are created and removed with their column.
* An `edit` `set` operation on a column the sheet does not have fails with a message that
  names `add_column`; `"create": true` (and optionally `"type"`) adds the column first, as
  `Sheet.set(..., create=True)` does:
  `{"op": "set", "path": "rarity", "value": 3, "create": true}`.
* Failing validation is atomic like the rest of a document: any error restores every sheet.

Mods that change the same column are reported in the log: two different definitions of one
column warn (first wins); a mod that removes a column another mod wrote values into warns once;
a mod that sets or modifies a column an earlier mod removed fails or warns with the remover's
name. Adding a column with a default, renaming or removing one is not counted as a competing
write to every line.

### Paths and list operations

`Sheet.get(key, path)` / `Sheet.set(key, path, value)` and `cdb.set(sheet, key,
path, value)` edit one value by path without re-supplying the surrounding list;
errors name the failing segment and what exists there.

| Path | Meaning |
|---|---|
| `strikeChain[2].power[0]` | `.` for fields, `[n]` for list items (negative counts from the end) |
| `perks[id=Heavy].level` | the list item whose `id` field equals `Heavy` (error if none or several) |

| Python (`Sheet` method / `cdb` patch helper) | Effect |
|---|---|
| `remove_field(key, path)` / `cdb.unset(...)` | delete a field (`missing_ok=True` to tolerate absence); a line's own key cannot be removed |
| `append(key, path, value)` / `cdb.append(...)` | add at the end of a nested list (an absent list column is created) |
| `insert(key, path, index, value)` / `cdb.insert(...)` | insert before position `index` |
| `remove_at(key, path)` / `cdb.remove_at(...)` | remove the item the path ends in (`[n]` or `[field=value]`) |
| `merge_list(key, path, items, key=None)` / `cdb.merge_list(...)` | keyed merge: update items with a matching key, append the others |
| `edit(key, operations)` / `cdb.edit(...)` | several of the above as one all-or-nothing step |

`modify` still replaces a field whole (including a whole `strikeChain`); use the
operations above to change part of one.

**Keyed merge.** `merge_list` identifies items by a key field: the explicit
`key=`, else the nested sub-sheet's (`weapon@strikeChain`, `item@perks`...)
unique-id column (CastleDB type `0`), else its display column, else a column
named `id`/`item`/`name`/`room`/`animId`; `Sheet.list_key(key, path)` tells you
which. Most Dead Cells sub-sheets declare none (only `level@parallax` has an id
column), so pass `key=` there (`key="affix"` for `item@legendAffixes`) or address
items by index. A matching item is updated field by field (nested objects merge
recursively, lists and scalars are replaced, `{"$remove": true}` removes a
field); a new key is appended; untouched items and the order of existing ones
stay put. Items without the key field raise before anything changes.

### Merging several mods

Every patch sees the data the previous ones left (priority, then registration
order; see above). Overlap is tracked **per path**, not per line: patches that
write *different* paths of a line - strike 0's `power` and strike 2's `coolDown`,
an `append` and an edit, two keyed merges of different keys - merge silently.
When two different mods write the *same* path, or one writes a container the other
wrote inside (`strikeChain[0]` vs `strikeChain[0].power[0]`), the log gets one
warning naming both mods, the line and the path, and the later patch wins.
Structural changes shift indexes: a mod that inserts or removes in front of an
edited strike overlaps those later indexes and warns (use `[field=value]`
addressing or `merge_list` where the list has a key to avoid that). A mod that
deletes or re-adds a whole line is not reported against earlier edits to it.

### Types and custom types

`CastleDB.validate()` returns human-readable `Problem`s: unknown columns,
missing/duplicate ids, dangling `6:sheet` references and wrong value types for
every CastleDB column type: `0` id, `1` string, `2` bool, `3` int, `4` float,
`5:a,b,c` enum (stored as an index), `6:sheet` ref, `7` image, `8` list, `9:Name`
custom, `10:a,b,c` flags (a bit mask; bits beyond the declared flags are
flagged), `11` color, `12` layer, `13` file, `14` tile position (`{file, size, x,
y[, width, height]}`), `15` tile layer, `16` dynamic, `17` properties object, `18`
`{x, y}` vector. A column type code it does not know is passed through unchecked
with a one-time INFO note in the log.

Custom types come from the document's `customTypes`: each has constructors with
typed (optionally optional) arguments, and a value is the constructor name (a
string, for a constructor without arguments) or `["Name", arg1, arg2...]`;
trailing optional arguments may be left out and a legacy constructor index in
place of the name is accepted. `validate()` reports an unknown constructor
(with *did you mean*), a wrong argument count, a missing required argument and
an argument of the wrong type, each at `column[argument number]`. A column whose
custom type is not declared is passed through with a one-time note.

`Sheet.set`, `Sheet.modify` and `CastleDB.coerce(type_str, value)` convert
Python-friendly values to what the file stores and raise `CdbError` with the
precise reason for an invalid one (nothing is changed):

```python
item.set("Sword", "cmd", ("Move", 3, 4, "Run"))   # -> ["Move", 3, 4, 1]; enum argument by name
item.set("Sword", "kind", "Ranged")                # enum by constructor name -> index
item.set("Sword", "flags", ["Fire", "Poison"])    # flags by name -> bit mask
item.get("Sword", "cmd", decode=True)             # ("Move", 3, 4, "Run"); also enum -> name, flags -> list
```

Dead Cells' `data.cdb` declares no `customTypes`.

`validate()` also feeds the runtime: after the patches run, the log gets the
problems they *introduced* (not the ones the original data already had) as
warnings naming the mod that last touched the line. Neither that nor the overlap
warnings block the game. See [dcmod: game data](./dcmod-data.md) for the details.

The model also works offline (`CastleDB.load`, `.save`, `.diff`, `.apply`).
That enables the CastleDB-editor workflow: edit a copy of the game's file in
the editor, then `tools/res.py cdb diff base.cdb edited.cdb -o patch.json` and
ship `patch.json` with `cdb.apply_file`.

## Archives: `heaps.pak`

`heaps.pak.PakFile` reads and writes `.pak` archives. Reads are zero-copy over
`mmap`, so opening a multi-gigabyte `res.pak` is instant:

```python
from heaps.pak import PakFile

with PakFile.open("res.pak") as pak:
    text = pak.read("data.cdb")
    print(list(pak.paths("sfx/*")))

mod = PakFile.from_dir("my_assets")
mod.write("mod.pak")
```

`tools/res.py pak list|unpack|pack|merge|verify` wraps the same code for use
without a game running.

### Size limits and memory

Dead Cells' own pak reader takes the header size, data size, every entry size and every data offset as
*signed int32*. It ignores the kind-byte flag that `heaps.pak` uses for 64-bit offsets
(an entry carrying it makes the game's reader lose sync). So what a pak the **game**
can load may contain is fixed by the format, not by this library:

| Field | Limit |
|---|---|
| Entry size | 2^31 - 1 bytes |
| Total data size | 2^31 - 1 bytes |
| Entry start (`headerSize + offset`) | 2^31 - 1 |

The shipped `res.pak` (2,081,595,338 bytes) has about 62 MiB of headroom left
under that ceiling, so never merge mods into it: keep mod content in separate
paks, each under the limit. `PakFile.write()` is strict by
default and raises `PakError` naming the rule it would break; nothing is
truncated, wrapped or silently saturated. `PakFile.write(wide=True)` (CLI:
`pak pack|merge --wide`) writes 64-bit offsets for entries starting beyond
2^31 - 1 so tools can build and read archives past 2 GiB (a single entry
is still capped at 2^31 - 1 bytes). The reader accepts both widths and reports a negative int32 offset or
size as corruption instead of reinterpreting it.

Memory: reading is a zero-copy `mmap`. `write()` serialises the header
(about 35 bytes per entry), then streams each entry in 1 MiB chunks, so Python
heap use is the header plus one chunk no matter how big the archive is. Entries
added with `add_file()` / `from_dir()` stay on disk until written; entries from
an opened pak are mapped slices and keep their stored checksum when merged. The
pages of a mapped source count towards the process's resident size while they
are copied (`pak merge` of the 2 GB `res.pak` peaks at about 2 GB RSS) but are
clean file cache the kernel can drop, not heap.

## Resource tooling

Pure-Python, game-free helpers for the files you edit when you make art or
palette mods. Each is a library module in `mods/heaps` and a `tools/res.py`
command group; sources can be `res.pak:inner/path` anywhere a file is
expected.

### PNG: `heaps.png`

A standard-library (zlib + struct) PNG codec: `decode` reads greyscale,
grey+alpha, RGB, RGBA and indexed PNGs (any depth, `tRNS` for indexed) into an
RGBA8 `Image`, `encode` writes RGBA8. Interlaced files are refused. Pillow is
never required; `decode(pillow=True)` / `--pillow` uses an already-installed
Pillow (faster on 2048 x 2048 sheets, and the only route for interlaced PNGs).

### Atlases: `heaps.atlas`

`heaps.atlas` reads and writes two index formats and detects which one a file
is by its content (`BATL` signature, otherwise Heaps text): Dead Cells' binary
index and the Heaps text atlas (`hxd.res.Atlas`). Both parse into the same
model, so `info`, `unpack` and `pack` work on either. Each `atlas/<name>.atlas`
in Dead Cells is a small binary index (`BATL`) beside its PNG sheet(s):

```
BATL | sheet: name, tiles..., "" | ... | ""          string = length byte + UTF-8 (255 = u16 length)
tile = name, u16 index, u16 x y w h (trimmed rect in the sheet),
       u16 dx dy (its place in the frame), u16 frame_w frame_h
```

Animations are tiles that share a `name` and differ by `index`. The module
parses and writes it byte-exactly (`Atlas.loads/dumps`), and has a JSON form for hand editing:

```
python3 tools/res.py atlas info    "$GAME/res.pak:atlas/Rat.atlas"
python3 tools/res.py atlas unpack  "$GAME/res.pak:atlas/Rat.atlas" frames/        # frames/atk-0.png ...
python3 tools/res.py atlas pack    frames/ out/Rat.atlas                           # out/Rat.atlas + out/Rat.png
python3 tools/res.py atlas to-json Rat.atlas -o Rat.json   # and from-json
```

`unpack` writes every tile as an *untrimmed* frame (`<name>-<index>.png`,
full `frame_w` x `frame_h`, the trimmed pixels at `(dx, dy)`; a name with `/`
becomes folders; the three duplicate `(name, index)` pairs in the game's own
data get `-<index>+1`). `pack` reverses it: each frame is trimmed to its
non-transparent pixels (that becomes the tile rectangle and `dx, dy`),
shelf-packed on 2^n sheets of at most `--max-size` (default 2048, `--padding 1`)
and split over `<name>0.png`, `<name>1.png` ... when needed. A fully
transparent frame becomes a 0 x 0 tile. Unpack then pack gives
pixel-identical frames, apart from the colour of fully transparent
pixels. Pixels of a tile that overflow its frame are clipped by `unpack`.

#### Text atlases

The text format is a page file name, `key: value` page headers, then one block
per sprite; a blank line ends a page:

```
hero.png
size: 256,256
format: RGBA8888
filter: Nearest,Nearest
repeat: none
run
  rotate: false
  xy: 10, 20
  size: 16, 16
  orig: 32, 32
  offset: 4, 8
  index: 0
```

`xy` and `size` are the trimmed rectangle in the sheet, `orig` is the frame
size, and `offset` is measured from the frame's left and *bottom* edge. `index`
is the frame number; a negative index (`-1`) is frame 0, written back as `-1`.
`atlas unpack` and `atlas pack` produce the same `<name>-<index>.png` frames
as for binary atlases, and `Atlas.dumps(format="binary" | "text")` converts
between the formats (writing text needs each sheet's pixel size,
`sheet_sizes={"hero.png": (256, 256)}`, when the atlas does not already
declare it):

```
python3 tools/res.py atlas info    hero.atlas
python3 tools/res.py atlas unpack  hero.atlas frames/
python3 tools/res.py atlas pack    frames/ out/hero.atlas --format text   # a single frame 0 gets index -1
```

A text atlas that is read and written without edits is reproduced byte for
byte when it uses the usual layout (properties in the order above, one
newline style, one indent). Otherwise it is normalised: missing properties are
written with their defaults, unknown sprite properties move to the end,
negative indexes become `-1`, and mixed line endings become `\r\n` throughout.
Page headers are kept verbatim.

Not supported for text atlases: `rotate: true` tiles (Heaps rejects them
too), sheets whose pixel width differs from the declared `size` (`unpack`
refuses them), and libGDX `bounds` / `offsets` sprite lines.

### Colour swaps: `heaps.colorswap`

Mob variants (`default`, `bossRushHard`, ...) share one sprite sheet. Its
pixels store *indices*; a small `atlas/<name>_<variant>_s.png` (1-256 columns,
1-256 rows) holds the real colours. A sheet pixel `(R, G)`
selects column `floor(R * width / 255)`, row `floor(G * height / 255)`;
transparent pixels are untouched.

```
python3 tools/res.py colorswap decode "$GAME/res.pak:atlas/Imp_default_s.png" -o Imp.json
python3 tools/res.py colorswap encode Imp.json -o Imp_default_s.png
python3 tools/res.py colorswap sheet-decode behemoth_default_s.png behemoth0.png -o real/      # index sheet -> real colours
python3 tools/res.py colorswap sheet-encode real/behemoth0.png -o indexed/ [--palette p.png]  # + generated palette.png
python3 tools/res.py colorswap cdb "$GAME/res.pak:data.cdb" -o swaps.json              # mob.colorSwaps as #rrggbb
```

The palette JSON is `{"width", "height", "rows": [["#rrggbbaa", ...]]}`.
Encoding writes the same pixels back.
`mob.colorSwaps` rows in `data.cdb` (`source`, `target`, `tolerance`) are a
different, runtime mechanism (five mobs use it); `colorswap cdb` dumps them
and `heaps.colorswap.apply_swaps_to_cdb` sets them, or use a
[CDB patch](#castledb-heapscdb).

## Frame events

`heaps.events.frame` fires once per engine frame, and `heaps.events.resources_ready`
once the resource loader exists. The frame hook also ticks
[`modcore.scheduler`](./storage-and-scheduling.md).

## See also

- [Subclassing native HL objects](./subclassing.md) - the subclassing machinery behind `heaps` overlay classes.
- [Mods, hooks and events](./mods-hooks-events.md) - `postfix_hook`, dependency resolution, and load order in general.
