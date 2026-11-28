"""Loose resource files for your mod: icons, sounds, effect atlases.

The game reads everything through `hxd.Res` (a virtual file system over
`res.pak`). hlmod puts an overlay in front of it, so a file lying in a
directory you registered *replaces the game's file at the same path* and a
file at a new path becomes loadable:

    from dcmod import assets

    assets.add_dir("assets")        # relative to your mod's own folder

    # assets/sfx/weapon/weapon_pan_hit1.wav       replaces that game sound
    # assets/mymod_icons.png                       a new atlas: item icon
    #                                              {"file": "mymod_icons.png", "x": 0, "y": 0, "size": 24}

`assets.replace("sfx/weapon/weapon_pan_hit1.wav", "my_hit.wav")` swaps one
existing resource for a file of any name or place, without the directory
layout. Paths are the game's resource paths (see them with
`python3 tools/res.py pak list <game>/res.pak 'sfx/weapon/*'`).

What a custom weapon usually needs, and where it goes
    icon          a tile in an atlas image, named by the `item` row's `icon`
                  field (`file`, `x`, `y`, `size`; the game's own are 24 px
                  tiles in `cardIcons.png`). Ship your own atlas file, point
                  `weapons.define(icon=("mymod_icons.png", 0, 0))` at it.
    sounds        `sfx/...wav` paths named in the weapon's `strikeChain`
                  (`sfxCharge`, `sfxRelease`, `sfxHit`): ship the files and set
                  the paths in `weapons.define(weapon={...})`, or replace
                  the original files.
    effects       `fxId` names an effect in the game's atlases; reuse a
                  game effect, or replace the atlas.

A whole set of assets can also ship as one archive: `assets.add_pak("assets.pak")`
mounts a `.pak` (made with `heaps.pak.PakFile.from_dir`) as a layer, with the same
"replaces the game's file at that path" rule and no 2 GiB limit.

Not covered: building new animation/atlas data from scratch (the `.atlas`
and `anims/` formats, the hero's per-weapon attack animations, `backFrames`
rows): reuse existing animation ids. See `docs/dcmod-weapons.md`.
"""
from __future__ import annotations

import inspect
from pathlib import Path

import heaps
from modcore import Registration

__all__ = ["add_dir", "add_pak", "replace"]


def _caller_dir(depth: int = 2) -> Path | None:
    filename = inspect.stack()[depth].filename
    return Path(filename).resolve().parent if filename and not filename.startswith("<") else None


def add_dir(path: str | Path) -> Registration:
    """Make the loose files under `path` visible to the game's resource
    loader. A relative `path` is relative to the file calling this (your mod's
    folder). The directory must exist. Among layers (this directory, other
    mods' directories and `add_pak` archives) the higher `heaps` priority
    wins; directories all have the default priority 0, so the first-registered
    one wins a tie. Unloading the mod removes the directory."""
    directory = Path(path)
    if not directory.is_absolute():
        base = _caller_dir()
        if base is not None:
            directory = base / directory
    directory = directory.resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"assets directory {directory} does not exist")
    return heaps.add_overlay_dir(directory)


def add_pak(path: str | Path, *, priority: int = 0, name: str | None = None) -> Registration:
    """Mount the `.pak` archive at `path` over the game's resources, like a
    pak the game itself layers: its files replace the game's at the same
    paths, new paths become loadable, and listings merge. A relative `path`
    is relative to the file calling this (your mod's folder). The archive
    must exist and be a valid pak (build one with `heaps.pak` or
    `python3 tools/res.py pak ...`); it stays memory-mapped, read lazily,
    until the mod unloads. Higher `priority` wins over lower and over loose
    `add_dir` files (default 0; ties go to the first mounted); `replace`
    beats every layer. A `data.cdb` inside the pak replaces the game's whole
    data file and logs a warning: prefer `dcmod.data` / `heaps.cdb`
    patches, which still apply on top. See `docs/heaps.md`, "Layered paks"."""
    archive = Path(path)
    if not archive.is_absolute():
        base = _caller_dir()
        if base is not None:
            archive = base / archive
    return heaps.add_pak(archive.resolve(), priority=priority, name=name)


def replace(resource: str, file: str | Path) -> Registration:
    """Serve `file` whenever the game reads the resource `resource` (a game
    path like `sfx/weapon/weapon_pan_hit1.wav`), whatever its size and
    however the game reads it (whole, streamed, ranges). The file is read
    from disk on each load, so you can edit it while the game runs. A path
    the game does not have becomes readable too, but only `add_dir` files
    show up in directory listings."""
    source = Path(file)
    if not source.is_absolute():
        base = _caller_dir()
        if base is not None:
            source = base / source
    return heaps.replace(resource, source)
