---
sidebar_position: 5
---

# Developing outside the mods directory

A mod's own source does not have to live inside the game's `mods/` directory. For a real project you can keep the mod in its own git repository and editor root. Two environment variables support this: `HLMOD_EXTRA_MODS` adds directories the loader also searches, and `HLMOD_MODS_DIR` relocates the primary directory.

## What each directory supplies

- The **primary directory** (`./mods` by default, or wherever `HLMOD_MODS_DIR` points) supplies `hlobj.py`, `hlvalues.py`, `modcore/` and the `stubs/` directory hlmod regenerates from the loaded bytecode on every launch (unless the binary was built with `NO_STUBGEN`, in which case the existing `stubs/` is used as-is).
- **Extra directories**, from `HLMOD_EXTRA_MODS`, supply mod source only. They are scanned for mods like the primary directory, but no framework files or stubs are generated into them.

An extra directory should hold only your mod's `.py` file (or a package with an `__init__.py` and a `MOD_INFO`, see [Mods, hooks, and events](./mods-hooks-events.md)). A mod there still does `from modcore import hook` or `from stubs.pr import Game` as if it lived in `mods/`; those imports resolve through the primary directory. Copying `modcore/` into an extra directory has no effect.

## `HLMOD_EXTRA_MODS`

```sh
HLMOD_EXTRA_MODS=/path/to/my_mod_project hl game.hl
```

The value is `os.pathsep`-separated, so `:` on Linux/macOS and `;` on Windows, and takes as many directories as you like:

```sh
HLMOD_EXTRA_MODS=/path/to/mod_a:/path/to/mod_b hl game.hl
```

The loader searches the primary directory first, then each extra directory in the order given, and within a directory entries are visited alphabetically. Anything named `stubs`, or starting with `_`, is skipped. Mods with no dependency relationship load in the order they were found; declare a `MOD_INFO["dependencies"]` entry if you need to load after something specific.

Mod IDs are global across directories. If a mod declares the same `MOD_INFO["id"]` as one found earlier, the loader raises `ValueError: Duplicate mod ID '<id>': <first mod name> and <second mod name>` and refuses to start. There is no shadowing.

## `HLMOD_MODS_DIR`

```sh
HLMOD_MODS_DIR=/path/to/install/mods hl game.hl
```

The given directory becomes the primary directory for that launch, in place of `./mods`. Stubs are generated there, and `hlobj.py`, `hlvalues.py` and `modcore/` are expected to already be there. Use it when the install is not at `./mods`.

`HLMOD_MODS_DIR` and `HLMOD_EXTRA_MODS` compose normally: relocate the primary directory with one, layer extra source directories on top with the other.

## A concrete layout

Before, everything sits together under the game's `mods/`:

```
dead_cells_install/
└── mods/
    ├── hlobj.py
    ├── hlvalues.py
    ├── modcore/
    ├── stubs/             # regenerated on every launch
    └── super_mod.py       # your mod, mixed in with the framework files
```

After, with `super_mod` pulled into its own repository and launched via `HLMOD_EXTRA_MODS=/home/you/projects/super_mod hl game.hl`:

```
dead_cells_install/
└── mods/
    ├── hlobj.py
    ├── hlvalues.py
    ├── modcore/
    └── stubs/              # still generated here, and only here

~/projects/super_mod/       # its own repo, its own editor root
└── super_mod.py
```

`super_mod.py` does not change. Point Pyright's `extraPaths` at `dead_cells_install/mods` (see [Editor support](./editor-support.md)) for autocomplete and type checking.

## `tools/dev.py`

`tools/dev.py` takes the same two knobs directly instead of making you export the environment variables by hand:

```sh
python3 tools/dev.py game.hl --mods /path/to/install/mods --extra-mods /path/to/my_mod_project
```

`--mods` defaults to `./mods` and sets the primary directory, like `HLMOD_MODS_DIR`. `--extra-mods` is repeatable and is merged with any `HLMOD_EXTRA_MODS` in the environment. The watcher tracks primary and extra directories alike. See [Dev loop](./dev-loop.md).

## Shipping the project: `hlmod-sdk pack`

When the project is ready to hand to someone else, package it instead of telling them which files to copy:

```sh
hlmod-sdk new super_mod --template weapon      # a project that is already laid out for packing
hlmod-sdk pack ~/projects/super_mod            # -> super_mod-0.1.0.hlmod.zip
hlmod-sdk install-mod super_mod-0.1.0.hlmod.zip --install deadcells
```

`pack` validates `MOD_INFO` (id matches the module name, version, dependency specifiers), the layout (no `__pycache__`,
`.pyc` or editor files, no symlinks) and any `patches/*.hlpatch`, then writes a plain zip with a generated
`hlmod-mod.json` manifest (id, version, dependencies, file hashes). A mod is either `<id>.py` or an `<id>/` package;
a package may carry `patches/` and `assets/` (and, with `--pak`, a `res.pak` built from `assets/`), a single file
cannot. `install-mod` puts it into the install's `mods/` directory only after checking the hashes and resolving
dependencies the way the loader will. It never writes outside `mods/<id>` and `mods/<id>.py`, and records what it
installed so `hlmod-sdk list-mods` and `hlmod-sdk remove-mod <id>` can undo it. Everything is in
[hlmod-sdk](./hlmod-sdk.md); there is no online registry, the archive is the unit of distribution.

An installed copy and an `HLMOD_EXTRA_MODS` copy of the same mod are two definitions of one id (see below): use one or the
other while developing.

## Gotchas

- A mod ID collision across directories is a hard startup failure (`ValueError`).
- Only one `stubs/` directory exists per launch, generated into the primary directory.
