---
sidebar_position: 19.5
---

# dcmod: the Dead Cells base library

`dcmod` sits on top of [`modcore`](./mods-hooks-events.md) and [`heaps`](./heaps.md)
and turns Dead Cells' internals into events and small APIs. A mod is just a
module that listens and calls:

```python
MOD_INFO = {"id": "my_mod", "dependencies": ["dcmod"]}

from dcmod import data, events, lang, saves

data.modify("item", "HorizontalTurret", name="Turret Mk II")   # patches data.cdb
lang.add({"MY_MOD_HELLO": "Hello from my mod"})

@events.hero_ready.listen()
def on_hero(hero):
    stats = saves.data()                     # this mod's data for the current save slot
    stats["runs"] = stats.get("runs", 0) + 1
```

Every `dcmod` hook is registered `safe` and `optional` (see
[Hooks that cannot take the game down](./mods-hooks-events.md)): a bug in a mod
is logged rather than crashing the game, and a game build that lacks a hooked
function disables that one feature with a warning.

## Events (`dcmod.events`)

| Event | Fires |
|---|---|
| `before_init` | `Boot.main`, before `res.pak` is mounted |
| `assets_ready` | `res.pak` mounted, `data.cdb` not parsed yet |
| `game_init(boot)` / `game_ready(boot)` | engine up / `Main` constructed |
| `data_loaded` | the game parsed `data.cdb` (and on reload); `stubs.Data.*` populated |
| `frame` | every engine frame (also ticks `modcore.scheduler`) |
| `run_started(game)` / `run_ended(game)` | a `pr.Game` (run or hub) was built / is about to be disposed |
| `game_update(game)` / `game_post_update(game)` | per gameplay frame |
| `hero_ready(hero)` | the hero is awake in a level, at tile (0, 0): the game moves it to the spawn just before the first frame, so read the spawn position from the first `hero_update` (use this, not `Hero.init`, which runs twice) |
| `hero_update(hero)` / `hero_dispose(hero)` | per frame / before disposal |
| `save_loading` / `save_loaded(user)` / `before_save(user)` / `after_save(user)` | the current slot is read / written |
| `save_copied(from, to)` / `save_deleted(slot)` | slot operations |

## Per-slot mod data (`dcmod.saves`)

The game's save is serialised with `hxbit`, which a mod cannot extend, so mod
state lives beside it: one JSON file per mod per slot
(`hlmod_data/<mod id>/slots/<slot>.json`), kept in step with the game - copy a
slot and your data is copied, delete one and it goes with it. `saves.data()`
returns a [`Store`](./storage-and-scheduling.md) for the current slot;
`saves.current_slot()` tells you which.

## Game data (`dcmod.data`)

[`heaps.cdb`](./heaps.md) pointed at `data.cdb`: `add`, `modify`, `remove`,
`clone`, `patch`, `apply_file`, plus `clone_weapon(source, new_id, item={...},
weapon={...})` to copy an existing weapon's rows. Register patches in
`initialize()`; they apply as the game reads the file.

## Text (`dcmod.lang`)

`lang.add({...}, language=None)` merges strings into every language table
load (exact language, then base language, then the language-less fallback);
`lang.t(key, **params)` translates with the game's own lookup.

## Weapons (`dcmod.weapons`)

`@weapons.register("MyId")` supplies `factory(hero, item) -> Weapon` for an
item id; unregistered ids reach the game's own hard-coded `switch` untouched.
The id also needs `item` and `weapon` rows - `data.clone_weapon` makes them.

## Options menu (`dcmod.menu`)

`menu.button(label, on_click)` and `menu.toggle(label, get, set)` append rows to
the main options page. (The game's slider widget takes more arguments than
hlmod can pass in one call, so there is no `slider` yet.)

## Console commands (`dcmod.console`)

The game's debug console (`Ctrl+Shift+F1`) accepts your own commands:
`@console.command("name", "help")` registers `/name`, its arguments arrive as
strings, and an exception prints to the console instead of reaching the game.
`console.log(text)` prints a line.

## Performance patches

dcmod ships [bytecode patches](./bytecode-patches.md) that always apply (there is
no setting): the `Delayer.addF`/`addMs`/`addS` fix for the Panchaku combo lag
spike. They are applied before the game starts, cached after the first launch
(which takes about 16 s once), and skipped with a loud message if a game update
changes the functions they target.

## Settings

Stored in `hlmod.toml` under `[dcmod]`: `remove_news`, `hide_controller_warning`,
`skip_logos`, `block_score_submission`, `ingame_logs`, `custom_build_text`,
`log_color` and `predictable_stamp`. `predictable_stamp` is **off** by default:
its fixed value belongs to a single game build, and on any other the game
rejects its own `res.pak`.

## What is not here (compared with DCCM)

A dedicated "Mods" section in the options menu, a pause-menu button API, and
`hxbit` serialisation hooks. Each needs more native-side groundwork (custom
`OptionsSection` enum values, closure cloning, `hxbit` schema extension).
