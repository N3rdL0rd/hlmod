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

When a transform rewrites a resource the game's own filesystem provided, the entry handed back is an overlay entry that serves the rewritten bytes and forwards every other `FileEntry` method (`path`, `extension`, `getSign`, `watch`...) to the original entry, since on a real Heaps entry those are abstract and only the concrete class can answer them. `getText()` is not forwarded so it sees the rewritten bytes.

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
removed when their mod unloads. Only `getBytes()` (and `getText()` built on it)
sees the rewrite; a resource the game streams via `readBytes`/`open` does not. A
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
