---
sidebar_position: 21
---

# Roadmap

## Not supported

- macOS.
- Native hooks on anything other than x86-64.
- Steam Cloud sync of mod save data. dcmod warns once that mod slot data stays local.
- The game's own mod layer is Workshop-only. dcmod runs Workshop hscript mods only when `run_workshop_scripts` is on (see [dcmod scripts](./dcmod-scripts.md)).
- Free-text or number typing in the game's options UI. The game has no such widget.
- Hero attack, dash and jump events. They have no single hook point; poll `hero_update` instead.
- Keybind rows accept one key and one pad button per action, no modifier combinations, and show pad buttons as numbers. The game's own keyboard and gamepad rows cannot take a mod action.
- Cloning weapons whose class code hard-codes partner ids (crossbow off-hand ammo refill, snake sword swap, combined tick scythe): a copy still reaches the original weapons.
- `game <seed>` is replaced by dcmod's own command.
- Runs that use debug commands are not flagged as cheat runs and can still unlock achievements and send run stats.

## Planned

- Steam Cloud sync of mod save data, opt-in through `saves.sync`.
- Serializer events for `hxbit`.
- Patching bytecode in memory, to avoid the delay on first launch.
- Patches that add new functions.
- `heaps.cdb` diff of column changes.
- A remote registry or Workshop path for hlmod mods, and update checks.
- DCCM mod compatibility, as a possible future project. Porting DCCM mods to hlmod is the supported path for now.

## Known limitations

- Python subclass overrides cannot receive stack-backed references.
- `heaps` skips transforms above `max_transform_size`, and files added with `heaps.replace` do not appear in directory listings. Atlas text formats are not supported.
- `heaps.cdb` diffs ignore column-structure changes, and set operations need the column to exist.
- Dependency constraints are not re-checked on runtime `load_mod` calls.
- The hlmod version string is `0.0.1a`, so write `hlmod>=0.0.1a`; `hlmod>=0.0.1` fails.
- `install-mod` checks `hlmod>=...` only when given `--hlmod-version`.
- Mod names starting with `_` are skipped by the loader, so `hlmod-sdk new` with a name such as `3cool` produces a mod that does not load.
- `hlmod-sdk find` needs crashlink, which an install only has if the release ships `mods/_vendor`. Building its index peaks near 2 GB of memory, and `show` can take over a minute on large functions.
- The first launch re-serialises the bytecode, about 16 s for Dead Cells. Later launches use the cache.
