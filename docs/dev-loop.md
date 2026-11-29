---
sidebar_position: 4
---

# Dev loop

Mods are plain Python with no compile step. `tools/dev.py` restarts `hl` when you edit a mod:

```sh
just dev game.hl      # or: python3 tools/dev.py game.hl --hl path/to/hl
```

It launches `hl game.hl`, watches your mod sources and a couple of config files, and restarts the process when one changes. It is a local iteration tool only, not a packaging tool.

## What gets watched

It polls file modification times and sizes every `--poll` seconds (default `0.5`). A file that appears or disappears also counts as a change. The watch set is:

- Every `*.py` file under the primary mods directory (`--mods`, default `mods/`), recursively.
- Every `*.py` file under each `--extra-mods` directory, recursively (see [Developing outside the mods directory](./external-mods.md)).
- `<mods>/hlmod.toml` and `<mods>/typing_overlays.json` in the primary mods directory only. Config files in an `--extra-mods` directory are not watched.

The generated `stubs/` tree at the top of a mods directory and any `__pycache__` directory are not watched, since hlmod writes them itself (see [Editor support](./editor-support.md)).

## Restarting `hl`

On a change, `dev.py` sends `SIGTERM` to the running process and waits up to 5 seconds, then kills it. It starts `hl <bytecode>` again with the bytecode's own directory (or `--cwd`) as the working directory and `PYTHONDONTWRITEBYTECODE=1` set, so a restart never loads a stale `.pyc`.

If `hl` exits on its own, `dev.py` prints `hl exited with status N; waiting for a change to restart.` and keeps polling. Saving a watched file starts it again. Ctrl-C stops the loop and any running `hl`.

## Flags

| Flag | Default | Meaning |
| --- | --- | --- |
| `bytecode` (positional) | - | Compiled `.hl` bytecode to run. |
| `--hl` | `hlmod-hl/build/bin/hl` | Path to the `hl` executable. |
| `--mods` | `mods` | Primary mods directory to watch and load from. |
| `--extra-mods` | *(none)* | Additional directory to watch and load mods from; repeatable. Passed through to `hl` via `HLMOD_EXTRA_MODS`, merged with anything already set in the environment. |
| `--cwd` | bytecode's own directory | Working directory for the `hl` process. |
| `--poll` | `0.5` | Filesystem poll interval, in seconds. |

`--extra-mods` points the dev loop at a mod project outside the game's `mods/` directory (see [Developing outside the mods directory](./external-mods.md)). Anything already in `HLMOD_EXTRA_MODS` is combined with the `--extra-mods` values; the combined list is watched and forwarded to `hl`.

## Example invocations

The one-liner from the top, with an explicit `hl` path:

```sh
python3 tools/dev.py game.hl --hl hlmod-hl/build/bin/hl
```

Working on a mod that lives outside the game install, watching and loading
it alongside the game's own `mods/` directory:

```sh
python3 tools/dev.py game.hl --extra-mods ~/projects/my-mod
```

Pointing at an entirely out-of-tree install (no in-repo `mods/` at all) and
your project directory, per [Developing outside the mods directory](./external-mods.md):

```sh
python3 tools/dev.py game.hl --mods /path/to/install/mods --extra-mods ~/projects/my-mod
```

Widening the poll interval, e.g. because `--mods` points at something large
enough that a 0.5-second sweep is noticeable:

```sh
python3 tools/dev.py game.hl --poll 2.0
```

## Gotchas

- Only `.py` files (plus the two config files in the primary mods directory) trigger a restart. Editing a data file, an asset or `hlmod-hl`'s C source does not.
- A crashed `hl` is restarted only after the next file change, even if the crash was transient.
