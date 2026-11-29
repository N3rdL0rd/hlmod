---
sidebar_position: 15
---

# Global configuration

`modcore.config` stores mod settings in one `hlmod.toml` file, one table per
mod:

```python
from modcore import config

settings = config.section(defaults={"volume": 5, "show_hud": True})
settings["volume"] = 8   # marks the file dirty
```

TOML suits a file users hand-edit in a text editor. Python's stdlib only reads
TOML (`tomllib`, since 3.11), so hlmod ships its own small writer.

## Where the file lives

The path is `Path("hlmod.toml")`: relative to the process's current working
directory, which normally is where the game was launched from. There is no
per-mod file; every mod's settings live in the same file, one table each.

`config.set_path(path)` overrides it:

```python
config.set_path("config/hlmod.toml")
```

Call it before the first `section()` or any other load. A later call discards
whatever has already been read into memory, including unsaved changes. Call it
once, early, from whatever bootstraps the framework.

## Sections: one table per mod

`config.section(name=None, *, defaults=None)` gets (creating if necessary) one
mod's top-level table and returns a `Section` wrapping it. `name` defaults to
the id of the mod currently loading, so the usual call from a mod's
`initialize()` is `config.section(defaults={...})`. Calling it with no name
outside `initialize()` raises `RuntimeError` asking for an explicit name.

Every key in `defaults` that is missing from the file is filled in without
touching a key the user already changed: a fresh install gets a complete file
after its first save, and an existing install only gains new keys. Calling
`section()` for a mod always creates its table, so even a mod that sets no key
gets an empty `[its_mod_id]` written to `hlmod.toml` on shutdown.

## The `Section` API

`Section` behaves like a dict for everyday use:

```python
settings["volume"]              # __getitem__
settings["volume"] = 8          # __setitem__, marks dirty
del settings["show_hud"]        # __delitem__, marks dirty
"volume" in settings            # __contains__
for key in settings: ...        # __iter__ (over keys)
len(settings)                   # __len__
settings.get("volume", 5)       # .get, with default
settings.setdefault("fov", 90)  # marks dirty only if the key was missing
settings.as_dict()              # a plain dict *copy* of the table
settings.save()                 # equivalent to config.save()
```

It is not a `MutableMapping`: `.keys()`, `.values()`, `.items()`, `.update()`,
`.pop()`, `.clear()` and the like are not available. Use `settings.as_dict()`
for a real dict; it is a snapshot, so changing it does not change the config.
Mutations mark the file dirty; reads do not. `settings.name` holds the mod id the
section was created for.

## Saving: autosave and manual save

Writes are not made on every assignment. `config.save()` writes the whole
document to `hlmod.toml` only if something changed since the last save, so
calling it when nothing is dirty is a no-op.

`modcore.config` saves automatically on the `shutting_down` event (see
[Mods, hooks, and events](./mods-hooks-events.md)), which is emitted once before
any mod's own shutdown callback runs and before mods are unloaded. To persist a
setting immediately, for example right before an operation that might crash the
process, call `config.save()` or `section.save()`.

## Supported value types

The writer serializes `bool`, `int`, `float`, `str`, `list` (and `tuple`, as a
TOML array) and `dict` (as a nested table). Anything else raises:

```
TypeError: Value of type 'set' is not TOML-serializable: {1, 2, 3}
```

- **Keys** are written bare when every character is alphanumeric, underscore or
  hyphen, and as quoted strings otherwise.
- **Strings** are always written as one quoted TOML string.
- **Floats**: `nan`, `inf` and `-inf` are written as such.
- **Nested tables** are written as a `[section.subsection]` header per level. A
  list of dicts is written as one inline array of inline tables (`[{...}, {...}]`),
  not as repeated `[[section]]` blocks.

## The `[hlmod]` table

The framework itself reads a few settings from a table named `hlmod`. Each has
an environment variable that wins over the file, and an invalid value is logged and
ignored (the next source, then the default, applies) rather than stopping the game.

```toml
[hlmod]
on_uncaught_error = "propagate"   # or "exit", "continue"
uncaught_watchdog = 10            # seconds; 0 turns the watchdog off (default depends on the game, see below)
crash_dir = "."                   # where hlmod_crash_<timestamp>.txt goes
```

| key | environment | default | meaning |
|---|---|---|---|
| `on_uncaught_error` | `HLMOD_ON_UNCAUGHT` | `propagate` | What happens to a Python error nothing catches. |
| `uncaught_watchdog` | `HLMOD_UNCAUGHT_WATCHDOG` | `10`, or the game profile's value (Dead Cells: `60`) | Seconds the game's error handler may take before the process is terminated (`propagate` only; `0` = off). |
| `crash_dir` | `HLMOD_CRASH_DIR` | working directory | Directory for crash reports. |

They are read once, before mods load. The modes and the watchdog are described
in [Known issues](./known-issues.md#uncaught-python-errors-inside-the-game).
`hlmod.uncaught_policy()` returns the active `(mode, seconds, crash_dir)`.

The watchdog default comes from the game profile when hlmod recognises the
bytecode, else it is 10 s; `hlmod.toml` and the environment variable always win. The startup log
says which one is in force (`Uncaught-error policy: ... watchdog 60 s (profile Dead Cells)`) and so
does every crash report. `hlmod.game_profile()` returns the recognised profile. For modified or
test bytecode whose hash is unknown, `HLMOD_GAME_PROFILE=<profile name>` (e.g. `Dead Cells`) selects the
profile's defaults; it changes nothing else.

## Gotchas

- **`set_path` resets state.** Calling it after any `section()`/`save()` activity
  discards in-memory state, including anything unsaved, and does not move an
  existing file. Set it once, before anything else touches config.
- **`section()` needs a name outside of `initialize()`.** Config access from a
  REPL session, a test, or a background thread needs an explicit `name=`.
- **Unsupported value types fail at save time, not at assignment.**
  `settings["thing"] = some_object` succeeds; the `TypeError` appears later,
  inside `config.save()` or the shutdown autosave. Stick to bool/int/float/str/list/dict.
