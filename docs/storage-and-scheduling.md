---
sidebar_position: 15.5
---

# Storage, scheduling and logging

Three small `modcore` pieces that nearly every mod ends up needing. All three
are generic (no game knowledge) and all three are *owned by the mod that uses
them*: unload or hot-reload the mod and its stores are flushed, its timers
cancelled.

## `modcore.storage`: state a mod produces

[`modcore.config`](./configuration.md) is for settings a *user* edits by hand.
`storage` is for state a *mod* writes - unlocks, counters, caches - that should
survive a restart.

```python
from modcore import storage

store = storage.open_store()                  # hlmod_data/<mod id>/store.json
store["kills"] = store.get("kills", 0) + 1
store["seen"].append("boss")                  # nested edits are saved too

storage.data_dir()                            # hlmod_data/<mod id>/, created for you
```

A `Store` is a `MutableMapping` of JSON-serialisable values. It writes
atomically (temp file + rename), flushes when its mod unloads or the process
shuts down, and compares the serialised text with what is on disk, so there is
no dirty flag to forget. A corrupt file is moved to `<name>.corrupt` rather
than overwritten. `Store(path)` opens any path; `store.save()` flushes now.
Everything lives under `hlmod_data/` next to `hlmod.toml`
(`storage.set_data_root()` moves it).

## `modcore.scheduler`: later, and again, and once ready

```python
from modcore import scheduler

scheduler.after(2.5, announce)                   # once, in 2.5 s
scheduler.every(30, autosave)                    # repeating; never bursts to catch up
scheduler.after(10, flash, frames=True)          # in 10 ticks
scheduler.next_tick(fix_hero)
scheduler.until(lambda: world_ready(), start, timeout=60)
```

Each returns a `Registration`; `.close()` cancels. Callbacks that raise are
logged with the owning mod's id and never stop the others. Callbacks scheduled
from inside a callback wait for the next tick.

The scheduler has no clock: time is the sum of the `dt` passed to
`scheduler.tick(dt)`, once per frame. [`heaps`](./heaps.md) ticks it from the
engine's frame loop, so any Heaps game gets working timers for free. A game
that pauses registers `scheduler.pause_when(predicate)`: while the predicate is
truthy, the seconds clock stands still, so `after`/`every` delays and `until`
timeouts wait for the game to resume. Frame-counted entries (`frames=True`),
`next_tick` and polled `until` conditions keep running, since the game is
still ticking. `dcmod` registers one for Dead Cells' own pause state. You can
also give a feature its own `scheduler.Scheduler()` for a separately advancing clock.

## `modcore.get_logger()`

```python
log = modcore.get_logger()       # "hlmod.<your mod id>"
log.info("loaded")               # [hlmod.my_mod] INFO: loaded
```

A normal `logging.Logger`; the first call installs a stdout handler on the
`hlmod` logger unless the host configured logging itself.
