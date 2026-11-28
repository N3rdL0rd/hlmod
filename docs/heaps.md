---
sidebar_position: 19
---

# Heaps resource overlay

`mods/heaps` is a small, fully generic package for one specific problem: letting a mod add or override game assets - textures, sounds, data files, whatever - without depending on Dead Cells, or any other particular Heaps game's asset layout. It ships as part of hlmod itself (not `modcore`, since not every Hashlink game uses [Heaps](https://heaps.io/)), and a mod opts into it with an ordinary dependency:

```python
MOD_INFO = {"id": "my_mod", "dependencies": ["heaps"]}

import heaps
from pathlib import Path

def initialize():
    heaps.add_overlay_dir(Path(__file__).parent / "res")
```

Any file placed under that directory now wins over the game's own copy at the same relative path, the moment the game's resource loader asks for it - no `.pak` unpacking, no CastleDB awareness, nothing game-specific at all.

## Why this doesn't touch the pak format

Every Heaps game picks exactly one of three ways to stand up its resource loader at compile time - `hxd.Res.initEmbed()`, `.initLocal()`, or `.initPak()` - and each one hands `hxd.res.Loader` a different concrete `hxd.fs.FileSystem` implementation: an embedded-resource reader, a loose-directory reader, or a `.pak` archive reader. A generic overlay that tried to understand `.pak`'s binary layout, or CastleDB's table format, or any other Heaps-ecosystem file format, would only ever cover *some* games, and would need updating every time a new asset format showed up.

`mods/heaps` sidesteps all of it by hooking one level higher: the `hxd.fs.FileSystem` *interface* boundary itself. `heaps` installs a synthesized `FileSystem` in front of the real one at the first call into `hxd.res.Loader` (not when the game assigns its loader: Dead Cells, for one, casts `loader.fs` back to its concrete pak class right after assigning it, which an overlay in the way would break) - constructed once, the first time it's needed, via [`create_subclass`'s `interfaces=`](./subclassing.md) - that checks each registered overlay directory before falling through to whatever the original `FileSystem` was going to do anyway. The override object it returns for a hit, similarly, is a from-scratch subclass of the game's own `hxd.fs.FileEntry`, so it satisfies every caller expecting a real `FileEntry` without hlmod needing to know anything about `.pak` internals, embedded-resource indexing, or CastleDB. This is the same "wrap the interface, not the format" idea a bespoke `.pak` reader would eventually have to converge on anyway - just applied one layer up, where it works identically against every Heaps game regardless of which of the three loader backends it happens to compile in.

## Finding the loader without a stub import

`hxd.Res` is a Haxe class with no instance side - every member is `static`. HashLink compiles a class shaped like that down to a single hidden global instance of a companion type named `pack.$Type` (the `$` marks the *last* path segment, so it's `hxd.$Res`, not `$hxd.Res`), and its static fields - `loader` among them - are just ordinary object fields on that one global. `mods/heaps` resolves `hxd.$Res` by name, reads its `loader` field off of `hlmod.get_global(...)`, and only then walks down into `Loader.fs` to find the `FileSystem` it needs to wrap. None of this requires a generated Python stub for `hxd.Res` or `hxd.res.Loader` to exist - `hlmod.inspect_native` supplies everything `heaps` needs (field indices, method findexes, interface member signatures) to build call-through wrapper classes for types it's never seen a stub for, entirely at runtime.

## Wrapped entries

When a loose file, a `heaps.replace` file or a transform changes a resource, the entry handed back is an overlay entry. It serves the final bytes on **every** way a game can read an entry, all from one cached copy:

| `FileEntry` member | Overlay entry |
|---|---|
| `getBytes()`, `getText()` | the final bytes |
| `open()`, `skip(n)`, `readByte()`, `read(out, pos, len)`, `close()` (the entry *is* the stream cursor; `hxd.fs.FileInput` and `Image.getSize` use it) | a cursor over the final bytes; reading past the end raises |
| `readBytes(out, outPos, pos, len)`, `size` (newer Heaps only; absent from Dead Cells') | random access over the final bytes, clipped at the end like Heaps' own entries |
| `getSign()` | computed from the final bytes (first four bytes, little-endian), because a rewritten file's real signature is not the original's |
| `load(cb)` | calls `cb` (the data is already in memory) |
| `name`, `path`, `directory`, `extension`, `isAvailable`, `isDirectory` | answered by the entry itself (a loose-only file has no entry to ask) |
| `iterator()` on a directory | the original's children plus loose-only files and subdirectories, each name once; children the overlay changes are overlay entries, the rest are the game's own |
| `watch`, `loadBitmap` | forwarded to the wrapped original entry (a loose-only file ignores them) |

`FileSystem.exists` is true for loose files and directories, `getRoot()` and (where the interface has it) `dir(path)` list them, and a directory that exists *only* as loose files can be `get` and iterated. A resource nothing touches is not wrapped at all: `get` hands the game's own entry through, so untouched resources behave and perform exactly as without `heaps`. `getText()` is not forwarded, so it sees the rewrite.

## What Dead Cells actually reads

Dead Cells' Heaps is older than current Heaps and was heavily trimmed by DCE, which shapes what the overlay has to cover. Found by decompiling `hlboot.dat` (Steam build `59350cad475a`) and following every caller of each `hxd.fs.FileEntry` method:

* `Loader.fs` is a *virtual* with only `get` and `exists`: there is no `dir`/`getRoot` on the loader's side, and `Loader` has no `dir` method at all.
* `FileEntry` has the stateful stream (`open`/`skip`/`readByte`/`read`/`close`), `load`, `loadBitmap`, `watch`, `iterator`, `getSign`, `getBytes`, `getText` and the property getters; **no `readBytes`, no `size`**. A `.pak` entry's `open()` just loads the whole file into memory, so "streaming" in this game is whole-file reads with a different API: nothing is read in chunks from disk.
* The only user of the stream API is `hxd.fs.FileInput`, created in one place, `hxd.res.Image.getSize` (image header probe). Before this overlay existed a loose-file image read nothing there and died with `Unsupported texture format`.

| Resource class / game code | Reads through |
|---|---|
| `hxd.res.Image` (`getSize`/`getFormat`) | `new FileInput(entry)` → `open`, `readByte`, `read`, `skip`, `close`; `extension`, `path` |
| `hxd.res.Image` (`getPixels`, `toTexture`, `loadTexture`) | `getBytes`; `isAvailable` then `load` only when unavailable; `loadBitmap` only when `Image.DEFAULT_ASYNC`; `path` |
| `hxd.res.Sound` (`getData`) and `hxd.snd.Manager` | `getBytes` (the whole file, then `OggData`/`Mp3Data`/`WavData` decode from memory; `sfx/**/*.wav` are Ogg); `path` for names. Music is not streamed from the entry either (`Audio.playMusic` reads `path` only) |
| `hxd.res.Atlas` (`getContents`) | `path`, `getSign` (binary atlas check), `getBytes`; sub-images via `Loader.currentInstance.load(...)` |
| `hxd.res.BitmapFont` (`toFont`) | `getBytes`, `path` |
| `hxd.res.Any` | `toText` → `getBytes`; `toImage`/`toSound`/`to` read `path` |
| `hxd.res.Resource` | `watch` (a direct call to the base `FileEntry.watch`), `toString` reads `path` |
| `hxd.res.TiledMap` / `tiled.TmxXmlParser.parseRes` | `getBytes` |
| `hxd.res.Model`, `hxd.fmt.*` loaders | not in this build (only the `hxd.fmt.pak` reader is) |
| `Assets.init` / sound preload | `Res.load(dir).entry.iterator()`, then per child `isDirectory`, `name`, `path`; each file is re-read with `Res.load(path)…getData()` so it goes through `get` |
| `Assets.getAnimationTracks`, `Cdb.getCdbHashAtRuntime`, `cdb.MultifileLoadSave.readFile` (so `Data.loadFrom`/`cdb.Parser.parseFrom`), `Lang` (`lang/main.<id>.mo`), `cine.KeyframesCinematic`, `hxsl.CacheFile.fileBytes` (shader cache) | `getBytes` |
| spine skeleton handles, boss sprite descriptors (`DookuBeastSpr`, `TickArm`…) | `getText` |
| `level.LevelAudio.getSfxChannelGroup` | `directory` |
| `tool.File` | not resources: saves, through `hxd.File`/Steam Cloud |

So in this game every read ends at `getBytes`, the `FileInput` header probe, `getSign`, or a path/name property: all covered. The rest of the member table above matters for other Heaps games, and keeps loose-only directories listable.

One observable side effect of any overlay in front of `Loader.fs`: `Std.is(Res.loader.fs, hxd.fmt.pak.FileSystem)` is false. `Assets.preloadShaders` tests exactly that to set `hxsl.CacheFile.USE_RESOURCE`. Checked live: with the overlay installed `USE_RESOURCE` is still `true` and `FILENAME` is `shaders.cache`, so `preloadShaders` runs before the overlay's first use and the shader cache keeps reading through `getBytes`.

## Large resources: what is eager and what is left alone

Everything the overlay serves for a changed resource comes from bytes it holds in memory (or, for a big loose file, reads from disk in ranges):

```python
heaps.configure(max_transform_size=32 * 2**20, cache_size=128 * 2**20)   # the defaults
```

* **Transforms are eager, up to `max_transform_size`.** The whole original is read, rewritten and cached. A resource over the limit (a long music Ogg that a broad `sfx/*` or `*` pattern happens to match) is **not** transformed: the game gets the untouched original and `heaps` logs once, `Not applying resource transforms to <path>: <n> bytes is over the <limit> byte limit`. When the game's Heaps has `FileEntry.size` the check happens before anything is read.
* **Loose files and `heaps.replace` files are always served**, whatever their size. A transform that matches one over the limit is skipped with the same log line.
* **The cache is bounded** (`cache_size`, least-recently-used, never smaller than `max_transform_size`). A loose file bigger than the cache is not held at all: `getBytes` reads it, while `open`/`read`/`readBytes`/`getSign` read ranges straight from disk.
* Untouched resources are never read by the overlay.

The cache is cleared when a transform is added or removed (and when `heaps.cdb` patches change); call `heaps.invalidate_cache()` if your transform's output depends on something else that changed. A loose file edited on disk is noticed by its modification time the next time the game loads it.

## Replacing one resource: `heaps.replace`

```python
heaps.replace("sfx/weapon/hit.wav", Path(__file__).parent / "my_hit.ogg")
```

Serves one file for one game path on every access path above, with no directory layout needed and no size limit. It wins over every layer (loose directories and paks), first registration first; the registration is removed when the mod unloads. `dcmod.assets.replace` is this call.

## Ordering and precedence

`add_overlay_dir` and `add_pak` can be called any time - before the resource loader exists yet, from a mod's own `initialize()`, or later - since the layer is just queued until whichever `hxd.Res.init*()` the game calls actually runs.

One deterministic order decides which file the game gets for a path (it is implemented once, in `heaps.layers.LayeredFS.resolve`, and used by both the game overlay and the Python view):

| Rank | Source | Tie-break |
|---|---|---|
| 1 | `heaps.replace(path, file)` | first registered wins |
| 2 | layers: `.pak` archives (`add_pak`) and loose directories (`add_overlay_dir`), ordered by `priority` | higher `priority` wins; equal priority: first registered wins (so load order, see [Mods, hooks and events](./mods-hooks-events.md#discovery-and-load-order), is the default order) |
| 3 | the game's own resources (`res.pak`, `res1.pak`, ...) | - |

A loose directory's default priority is `0`, the same as a pak's. `transform`s and `heaps.cdb` patches are not layers: they rewrite whatever the table above picked. If the best layer holds a *directory* at a path, directories from all layers merge in listings; if it holds a file, that file wins.

## Layered paks: `heaps.add_pak`

Heaps games layer `.pak` files (Dead Cells' own mods work that way, see [below](#how-dead-cells-layers-paks)). `heaps` does the same entirely on the Python side, without ever touching `res.pak`:

```python
reg = heaps.add_pak(Path(__file__).parent / "assets.pak", priority=10, name="mymod-assets")
# build one with heaps.pak.PakFile.from_dir("assets").write("assets.pak"), or tools/res.py
```

* Every file in the archive appears in the game's resource tree: a path the game has is replaced, a new path becomes loadable, `getBytes`/`getText`, the `open`/`read` stream, `getSign`, `readBytes`/`size`, `exists`, directory `iterator` and `Loader.dir` all work, directories merge in listings (each name once), `heaps.transform` applies like to any resource, and `max_transform_size` / `cache_size` apply (see [Large resources](#large-resources-what-is-eager-and-what-is-left-alone)).
* The archive is opened at once with `PakFile.open` (zero-copy `mmap`) and read lazily: gigabytes are fine, there is no 2 GiB limit (that limit is the *game's* pak reader). Entries that no transform touches are served straight from the map (copied once, into the game's buffer) and never held in the cache. A missing file raises `FileNotFoundError`, an invalid one `heaps.pak.PakError`, both at registration.
* A path in two layers with different content logs **one** warning naming both layers (and their mods); a lower copy with the same size and Adler-32 as the winner is silent. Layers are named `<mod id>:<file>` unless you pass `name=`.
* **`data.cdb`**: a pak that contains `data.cdb` replaces the game's file wholesale (that is how pak layering works) and logs a warning recommending `heaps.cdb` / `dcmod.data` patches, which merge across mods. Those patches still apply on top of a layered `data.cdb`: they are transforms.
* **Unmount**: closing the `Registration`, or unloading the owning mod (also a hot reload), removes the layer, drops every cached resource and closes the `mmap`. The game then sees the layers below again. Resources the game already *loaded* (decoded images, sounds) stay loaded - hlmod cannot recall them - and an entry object the game still holds for an unmounted layer raises "file not found" on its next read. Reloading the mod mounts the layer again (and the next read sees a rebuilt archive). Note that a mounted pak is memory-mapped, so on Windows it cannot be replaced while mounted (`PakFile.write` reports it; close the registration first).
* Limits: the archive is indexed once when mounted (path -> entry), so changes to the file afterwards are not seen until it is remounted; `replace()` paths are not listed in directories; a pak that holds a file where a higher layer holds a directory of the same name loses to the directory.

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

## How Dead Cells layers paks

Read from `hlboot.dat` (not hooked; shown for comparison). `Boot.initRes` makes one `hxd.fmt.pak.FileSystem`, calls `loadPak("res.pak")` and then `res1.pak`, `res2.pak`, ... while they exist, and hands it to `hxd.res.Loader`; `ModManager` keeps it as `originalPak`.

* `loadPak` -> `addPak(input)`: reads the header; a pak whose stamp hash is not the build's `PAK_STAMP_HASH` is silently ignored. Each entry goes through `addRec(path)`: if the path exists the entry is *overwritten in place* (`file`/`pak` swapped, so later paks win), else added. Append-only in this sense: later pak, higher precedence; no priorities.
* Workshop mods: `ModManager.activateMod` calls `loadModPak("<install dir>/res.pak")` -> `loadModPak`, which first runs `canLoadModPak` and throws "some files collide with another mod already activated" if one of the pak's files is already overridden by another mod pak, then `addPak(..., modPak = true)` (no stamp check; overwritten entries get `overridden = true`, new paths do not). `canLoadModPak` looks entries up in `dict` by the bare file *name* while `dict` is keyed by full path, so as decompiled it can only detect collisions on top-level files.
* Unload (`unloadModPak` -> `removePak`): an overridden entry is restored to `originalFile`/`originalPak` (the entry as first created, so *base pak*, not "the layer below" when several overrode it); an entry the mod added is deleted; directories stay; the file handle opened by `loadModPak` is never closed and `removePak` re-opens the pak by path rather than reusing it. Mods' scripts are loaded separately (`ScriptManager.loadScripts`), and the game patches `data.cdb` itself through `tool.mod.CDBManager`.

hlmod differs on purpose: explicit priorities instead of "last loaded wins", collisions warn instead of refusing the whole pak, unmounting restores the layer below, and the archive stays memory-mapped instead of an open file input.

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
cached; resources over `max_transform_size` are left alone (see
[Large resources](#large-resources-what-is-eager-and-what-is-left-alone)). A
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
file, or generate it. Per sheet, applied in the order `remove`, `modify`, `edit`, `add`:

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
  `insert`, not a rewrite of every later strike. `A.apply(A.diff(B))` equals `B`
  (tested on synthetic data and on the real `data.cdb`). Column-structure
  changes are not representable and are ignored.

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

The real Dead Cells `data.cdb` (Steam build) has 162 sheets and **no
`customTypes`** at all; its 1235 columns use `4` float (436), `2` bool (139),
`3` int (111), `1` string (88), `11` color (76), `6` ref (80), `17` properties (60),
`8` list (52), `16` dynamic (39), `0` id (35), `5` enum (33), `14` tile position
(23, values `{file, size, x, y}`), `13` file (25), `18` vector (24, `{x, y}`), `10`
flags (14); types 7, 9, 12 and 15 are not used. The custom-type logic is
therefore covered by synthetic tests only.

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

Dead Cells' own reader (`hxd.fmt.pak.Reader`, read out of `hlboot.dat`)
takes the header size, data size, every entry size and every data offset as
*signed int32*, adds `headerSize + offset` in a Haxe `Int` and seeks with it.
It ignores the kind-byte flag that DCCM and `heaps.pak` use for 64-bit offsets
(an entry carrying it makes its reader lose sync). So what a pak the **game**
can load may contain is fixed by the format, not by this library:

| Field | Limit |
|---|---|
| Entry size | 2^31 - 1 bytes |
| Total data size | 2^31 - 1 bytes |
| Entry start (`headerSize + offset`) | 2^31 - 1 |

The shipped `res.pak` (2,081,595,338 bytes) has about 62 MiB of headroom left
under that ceiling, so never merge mods into it: keep mod content in separate
paks (`loadModPak`), each under the limit. `PakFile.write()` is strict by
default and raises `PakError` naming the rule it would break; nothing is
truncated, wrapped or silently saturated. `PakFile.write(wide=True)` (CLI:
`pak pack|merge --wide`) writes 64-bit offsets for entries starting beyond
2^31 - 1 so tools can build and read archives past 2 GiB (a single entry
is still capped at 2^31 - 1 bytes, and the int32 *data size* header field,
which neither the game nor the reader uses, then holds the total modulo
2^32). The reader accepts both widths and reports a negative int32 offset or
size as corruption instead of reinterpreting it.

Memory: the reader is a zero-copy `mmap`. `write()` serialises the header
(about 35 bytes per entry, ~250 KB for `res.pak`), then streams each entry
in 1 MiB chunks, so Python heap use is the header plus one chunk no matter
how big the archive is (`tests/framework/test_pak_large.py` asserts under
16 MiB traced heap for a 2.5 GB synthetic pack and merge, on sparse files). Entries added with `add_file()` /
`from_dir()` stay on disk until written; entries from an opened pak are
mapped slices and keep their stored checksum when merged. The pages of a
mapped source count towards the process's resident size while they are
copied (`pak merge` of the 2 GB `res.pak` peaks at about 2 GB RSS) but are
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
The tests exercise the standard-library path only.

### Atlases: `heaps.atlas`

Dead Cells does not use libGDX/Heaps *text* atlases. Each `atlas/<name>.atlas`
is a small binary index (`BATL`) beside its PNG sheet(s):

```
BATL | sheet: name, tiles..., "" | ... | ""          string = length byte + UTF-8 (255 = u16 length)
tile = name, u16 index, u16 x y w h (trimmed rect in the sheet),
       u16 dx dy (its place in the frame), u16 frame_w frame_h
```

Animations are tiles that share a `name` and differ by `index`. The module
parses and writes it (`Atlas.loads/dumps`, byte-exact on all 292 shipped
atlases and their ~600,000 tiles), and has a JSON form for hand editing:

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
transparent frame becomes a 0 x 0 tile. Round trip: unpack then pack composes to
frames that are pixel-identical, apart from the colour of fully transparent
pixels (tests: synthetic data, and `Rat`/`Imp` from the real `res.pak`). Two
limits: pixels of a tile that overflow its frame (23 tiles of 596,507 in the
game's data) are clipped by `unpack`, and nothing here has been loaded by the
game, only checked against the shipped files.

### Colour swaps: `heaps.colorswap`

Mob variants (`default`, `bossRushHard`, ...) share one sprite sheet. Its
pixels store *indices*; a small `atlas/<name>_<variant>_s.png` (1-256 columns,
1-256 rows, 285 in the game) holds the real colours. A sheet pixel `(R, G)`
selects column `floor(R * width / 255)`, row `floor(G * height / 255)`;
transparent pixels are untouched. The game's sheets store cell centres,
`round((cell + 0.5) / size * 255)` (ties down), blue 0, alpha 255. DCCM's
`ColorswapHelper` uses `* 256`; both address the same cells.

```
python3 tools/res.py colorswap decode "$GAME/res.pak:atlas/Imp_default_s.png" -o Imp.json
python3 tools/res.py colorswap encode Imp.json -o Imp_default_s.png
python3 tools/res.py colorswap sheet-decode behemoth_default_s.png behemoth0.png -o real/      # index sheet -> real colours
python3 tools/res.py colorswap sheet-encode real/behemoth0.png -o indexed/ [--palette p.png]  # + generated palette.png
python3 tools/res.py colorswap cdb "$GAME/res.pak:data.cdb" -o swaps.json              # mob.colorSwaps as #rrggbb
```

The palette JSON is `{"width", "height", "rows": [["#rrggbbaa", ...]]}`.
Encoding writes the same pixels back, and the same *bytes* as the game's file
for 280 of its 285 palettes: the other five differ in a few deflate bytes
(another deflate encoder wrote them); the game does not care.
`mob.colorSwaps` rows in `data.cdb` (`source`, `target`, `tolerance`) are a
different, runtime mechanism (five mobs use it); `colorswap cdb` dumps them
and `heaps.colorswap.apply_swaps_to_cdb` sets them, or use a
[CDB patch](#castledb-heapscdb).

## Frame events

`heaps.events.frame` fires once per engine frame (from `hxd.Timer.update`, or
`hxd.App.mainLoop` if the game has no `Timer`), and `heaps.events.resources_ready`
once the resource loader exists. The frame hook also ticks
[`modcore.scheduler`](./storage-and-scheduling.md).

## See also

- [Subclassing native HL objects](./subclassing.md) - the `create_subclass`/`implements=` machinery `heaps` builds its overlay classes on top of.
- [Mods, hooks and events](./mods-hooks-events.md) - `postfix_hook`, dependency resolution, and load order in general.
