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

Not covered: building new animation/atlas data from scratch (the `.atlas`
and `anims/` formats, the hero's per-weapon attack animations, `backFrames`
rows): reuse existing animation ids. See `docs/dcmod-weapons.md`.
"""
from __future__ import annotations

import glob
import inspect
from pathlib import Path

import heaps
from modcore import Registration

__all__ = ["add_dir", "replace"]


def _caller_dir(depth: int = 2) -> Path | None:
    filename = inspect.stack()[depth].filename
    return Path(filename).resolve().parent if filename and not filename.startswith("<") else None


def add_dir(path: str | Path) -> Registration:
    """Make the loose files under `path` visible to the game's resource
    loader. A relative `path` is relative to the file calling this (your mod's
    folder). The directory must exist. First-registered directory wins when
    two hold the same resource. Unloading the mod removes the directory."""
    directory = Path(path)
    if not directory.is_absolute():
        base = _caller_dir()
        if base is not None:
            directory = base / directory
    directory = directory.resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"assets directory {directory} does not exist")
    added = directory not in [Path(p).resolve() for p in heaps._overlay_dirs]
    heaps.add_overlay_dir(directory)

    def remove() -> None:
        if added:
            heaps._overlay_dirs[:] = [p for p in heaps._overlay_dirs if Path(p).resolve() != directory]

    return Registration(remove)


def replace(resource: str, file: str | Path) -> Registration:
    """Serve `file` whenever the game reads the existing resource `resource`
    (a game path like `sfx/weapon/weapon_pan_hit1.wav`). The file is read
    each time, so you can edit it while the game runs. Only replaces
    resources that exist; to add new ones use `add_dir`."""
    source = Path(file)
    if not source.is_absolute():
        base = _caller_dir()
        if base is not None:
            source = base / source
    if not source.is_file():
        raise FileNotFoundError(f"{source} does not exist")
    return heaps.transform(glob.escape(resource), lambda _path, _data: source.read_bytes())
