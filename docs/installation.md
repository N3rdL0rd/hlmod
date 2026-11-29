---
sidebar_position: 2
---

# Installation

There are three ways to get hlmod onto a game: the graphical installer, `hlmod-sdk install` from a terminal, or unzipping a build yourself. This page covers the graphical installer and the manual path. The command line is covered in [hlmod-sdk](./hlmod-sdk.md).

## The GUI installer

Grab it from [nightly.link](https://nightly.link/N3rdL0rd/hlmod/workflows/installer/main) or the GitHub Releases page. This is the installer program itself; it downloads the hlmod runtime separately, so redownload the installer if it looks stale.

Point it at your game's install directory (the folder with the game's main executable in it), pick a version and build type, and click Install. The installer:

1. Resolves the version. "Nightly (latest)" is the newest successful nightly build of `main`; "Custom" asks for a full git commit hash (a short hash does not match). If no successful build exists for the commit, the installer reports "Failed to find successful build!".
2. Downloads the build for your build type and extracts it into a new `hlmod/` subdirectory of the game folder.
3. Applies the tweaks (see [Tweaks](#tweaks)), writes the launch script and seeds `mods/` with the base framework mods (see [What ends up on disk](#what-ends-up-on-disk)).
4. Records the install, with the hlmod version the installed runtime reports, in a small per-user registry so `hlmod-sdk new` and `hlmod-sdk list` can find it later. If recording fails, the install still succeeds.

Cancel stops the download or extraction promptly. A half-extracted `hlmod/` directory stays on disk and is not cleaned up.

### Version and build type

The version dropdown is either "Nightly (latest, will be unstable)" or "Custom", where you type a full commit hash. There is no build browser.

The build type dropdown is populated from whichever OS you're running the installer on:

| OS | Build types |
| --- | --- |
| Linux | GCC (Release), GCC (Debug), Clang (Release), Clang (Debug) |
| Windows | MSVC (Release), MSVC (Release w/ debug info), MinGW (Release) |

Release is what you want unless you need debug symbols or a debug-mode HashLink VM. See [Known issues](./known-issues.md) for MinGW limits.

## Tweaks

By default the installer auto-detects a small set of adjustments from your game directory. Once you change anything in the "Advanced Tweaks..." dialog, auto-detect is off: hlmod applies exactly the tweaks you ticked and nothing else.

- **Use the game's existing `steam.hdll`**: detected when a `steam.hdll` exists in the game folder (Linux only). Copies the game's `steam.hdll` and `libsteam_api.so` into `hlmod/`, overwriting the bundled copies, so Steam features keep using the Steamworks build the game shipped with.
- **Use the game's existing `sdl.hdll`**: detected when `sdl.hdll` is present, on either OS. Copies it into `hlmod/`. Useful if the game's SDL has patches the bundled one lacks.
- **Use the game's existing `openal.hdll`**: detected on Windows only. Copies `OpenAL32.dll` and `openal.hdll` from the game directory into `hlmod/`, if present.
- **Install the Dead Cells mod (dcmod)**: detected when a `deadcells` or `deadcells.exe` executable is in the game directory. Copies the bundled `dcmod` into the game's `mods/dcmod`.
- **Skip installing base framework mods**: never auto-detected. Normally `hlobj.py`, `hlobj.pyi`, `hlvalues.py` and the `modcore/` package are copied into `mods/`. With this tweak on, none of that happens; use it if you vendor your own copies. `hlmod.pyi` is always installed.

## What ends up on disk

The installer writes the new `hlmod/` directory and the framework-managed files in your `mods/` directory (created if missing). Other files in `mods/`, your own mods or anyone else's, are left alone, including across upgrades.

On Linux, a `run_hlmod.sh` launcher is written next to the game executable:

```sh
#!/bin/sh

DIR=$(cd "$(dirname "$0")" && pwd)
HLMOD_DIR="$DIR/hlmod"
PY_LIB="$HLMOD_DIR/python3.13"

export PYTHONHOME="$HLMOD_DIR"
export PYTHONPATH="$PY_LIB:$PY_LIB/lib-dynload"
export LD_LIBRARY_PATH="/usr/lib/x86_64-linux-gnu:/usr/lib64:/usr/lib:/lib:$HLMOD_DIR"
exec "$HLMOD_DIR/hl.bin" "$@"
```

On Windows it is `run_hlmod.bat`. Run the launcher instead of `hl`/`hl.exe` directly: it points the embedded Python at the bundled interpreter.

## Installing mods

hlmod itself and the mods that run on it are installed separately. Once hlmod is in a game directory and registered (the GUI and
`hlmod-sdk install` register it), a packed mod (`<id>-<version>.hlmod.zip`, made with `hlmod-sdk pack`) is
installed with `hlmod-sdk install-mod <archive>`, which checks the archive's hashes and the mod's dependencies against
what is already in `mods/` and only writes `mods/<id>`; `hlmod-sdk list-mods` and `hlmod-sdk remove-mod <id>` manage them
afterwards. Installing by hand is just unzipping into `mods/` and works too, with none of those checks. See
[hlmod-sdk](./hlmod-sdk.md#hlmod-sdk-install-mod-list-mods-remove-mod).

## Installing by hand (no GUI)

Unzip a `hlmod-hl-nightly-python3.13-<BuildType>.zip` build (from the [Releases](https://github.com/N3rdL0rd/hlmod/releases) page or a nightly workflow run) into a `hlmod/` subdirectory of your game, then run `hl`/`hl.exe` with the game's root as the working directory.

This path does none of what the tweaks automate: no existing-hdll swapping, no dcmod copy, no launch script, no `mods/` seeding and no registry entry. `hlmod-sdk list` does not know the install; `hlmod-sdk new` can still target the path directly.

## The CLI equivalent

`hlmod-sdk install <path>` does the same as the GUI, with the same tweak flags (`-t`/`--tweak`) and build-type selection, and writes to the same registry. Use it for anything scripted. See [hlmod-sdk](./hlmod-sdk.md).
