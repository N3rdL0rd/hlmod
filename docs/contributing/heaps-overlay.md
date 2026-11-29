---
sidebar_position: 3
---

# Heaps overlay internals

Contributor notes for `mods/heaps`. Mod authors only need the [Heaps resource overlay](../heaps.md) page.

## Hook point

Every Heaps game stands up its resource loader with one of `hxd.Res.initEmbed()`, `.initLocal()` or `.initPak()`, and each hands `hxd.res.Loader` a different `hxd.fs.FileSystem` implementation (embedded, loose directory, `.pak`). `heaps` therefore hooks the `hxd.fs.FileSystem` interface instead of any one format: at the first call into `hxd.res.Loader` it installs a synthesized `FileSystem` (built once with [`create_subclass`'s `interfaces=`](../subclassing.md)) in front of the real one. It checks the registered layers, then falls through to the original. The install happens at the first loader call, not when the game assigns its loader, because Dead Cells casts `loader.fs` back to its concrete pak class right after assigning it.

The loader is found without generated stubs: `hxd.Res` has only static members, which HashLink keeps as fields of one global of type `hxd.$Res`. `heaps` reads `loader` from that global and walks down to `Loader.fs`. `hlmod.inspect_native` supplies field indices, method findexes and interface member signatures.

Because a wrapper sits in front of `Loader.fs`, `Std.is(Res.loader.fs, hxd.fmt.pak.FileSystem)` is false. Dead Cells' `Assets.preloadShaders` tests that, but runs before the overlay's first use.

## Wrapped entries

When a loose file, a `heaps.replace` file or a transform changes a resource, the game gets an overlay entry, a subclass of the game's own `hxd.fs.FileEntry`. It serves the final bytes through every way a game can read an entry, from one cached copy:

| `FileEntry` member | Overlay entry |
|---|---|
| `getBytes()`, `getText()` | the final bytes |
| `open()`, `skip(n)`, `readByte()`, `read(out, pos, len)`, `close()` | a cursor over the final bytes; reading past the end raises |
| `readBytes(out, outPos, pos, len)`, `size` (newer Heaps only) | random access over the final bytes |
| `getSign()` | computed from the final bytes (first four bytes, little-endian) |
| `load(cb)` | calls `cb` |
| `name`, `path`, `directory`, `extension`, `isAvailable`, `isDirectory` | answered by the entry itself |
| `iterator()` on a directory | the original's children plus layer files, `heaps.replace` paths and their subdirectories, each name once |
| `watch`, `loadBitmap` | forwarded to the wrapped original entry |

A resource nothing touches is not wrapped: `get` hands the game's own entry through.

Dead Cells' Heaps is older than current Heaps: `Loader.fs` exposes only `get` and `exists`, and `FileEntry` has no `readBytes` or `size`. Its resource classes read through `getBytes`, the `hxd.fs.FileInput` stream (used only by `hxd.res.Image.getSize` for the image header), `getSign`, and the path, name and directory properties.
