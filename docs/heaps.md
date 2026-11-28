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

Serves one file for one game path on every access path above, with no directory layout needed and no size limit. It wins over a loose file in an overlay directory, first registration first; the registration is removed when the mod unloads. `dcmod.assets.replace` is this call.

## Ordering and precedence

`add_overlay_dir` can be called any time - before the resource loader exists yet, from a mod's own `initialize()`, or later - since the directory is just queued until whichever `hxd.Res.init*()` the game calls actually runs. Multiple mods can each register their own overlay directory; the first one registered that contains a given path wins, so load order (see [Mods, hooks and events](./mods-hooks-events.md#discovery-and-load-order)) doubles as override priority the same way it does everywhere else in hlmod.

## Rewriting resources: `heaps.transform`

Replacing a file wholesale is the blunt tool. To *edit* one - append a line to a
language file, tweak a config, patch a database - register a transform:

```python
heaps.transform("lang/*.po", lambda path, data: data + b'\nmsgid "hi"\nmsgstr "hello"\n')
```

`fn(path, data)` gets the bytes the game would read (the original, or a loose
overlay file that replaced it) and returns the bytes it should see. Transforms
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

Patches run in priority then registration order on top of any loose `data.cdb`
overlay, and are owned by their mod. A patch that raises is rolled back and
skipped, so one broken mod cannot corrupt the data the others see. Patches only
affect reads *after* they are registered - register in `initialize()`.

A line's key is its CastleDB unique-id column, falling back to a column named
`id`/`item`/`name`. Separators (the group headings CastleDB draws) shift
correctly on insert and remove.

A *patch document* is a JSON-able dict, so you can hand-write it, ship it as a
file, or generate it:

```json
{"item": {"add": [{"id": "MyPotion", "name": "My Potion"}],
          "modify": {"HealthFlask": {"name": "Bigger Flask"}},
          "remove": ["Junk"]}}
```

`Sheet.get(key, path)` / `Sheet.set(key, path, value)` and `cdb.set(sheet, key,
path, value)` edit one value by path (`"strikeChain[2].power[0]"`: `.` for
fields, `[n]` for list items) without re-supplying the surrounding list; errors
name the failing segment and what exists there.

`CastleDB.validate()` returns human-readable `Problem`s (unknown columns,
missing/duplicate ids, dangling `6:sheet` references, wrong value types).
After the patches run, the runtime logs the problems they *introduced* (not the
ones the original data already had) as warnings naming the mod that last
touched the line, and warns when two mods change the same line. Neither blocks
the game. See [dcmod: game data](./dcmod-data.md) for the details.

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

## Frame events

`heaps.events.frame` fires once per engine frame (from `hxd.Timer.update`, or
`hxd.App.mainLoop` if the game has no `Timer`), and `heaps.events.resources_ready`
once the resource loader exists. The frame hook also ticks
[`modcore.scheduler`](./storage-and-scheduling.md).

## See also

- [Subclassing native HL objects](./subclassing.md) - the `create_subclass`/`implements=` machinery `heaps` builds its overlay classes on top of.
- [Mods, hooks and events](./mods-hooks-events.md) - `postfix_hook`, dependency resolution, and load order in general.
