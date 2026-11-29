---
sidebar_position: 20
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

The full list (hero, mob, level, loot and item events) is in [dcmod events](./dcmod-events.md); the core ones are below.
Workshop hscript mods can listen to all of them with `run_workshop_scripts` on: see [dcmod hscript mods](./dcmod-scripts.md).

| Event | Fires |
|---|---|
| `before_init` | at startup, before the game's resources are mounted |
| `assets_ready` | resources mounted, game data not parsed yet |
| `game_init(boot)` / `game_ready(boot)` | the engine is up / the main game object exists |
| `data_loaded` | the game parsed its data (also on reload); `stubs.Data.*` is populated |
| `frame` | every engine frame (also ticks `modcore.scheduler`) |
| `run_started(game)` / `run_ended(game)` | a run (or the hub) started / is about to end |
| `game_update(game)` / `game_post_update(game)` | per gameplay frame |
| `hero_ready(hero)` | the hero is awake in a level, at tile (0, 0): the game moves it to the spawn just before the first frame, so read the spawn position from the first `hero_update` (use this, not `Hero.init`, which runs twice per hero) |
| `hero_update(hero)` / `hero_dispose(hero)` | per frame / before disposal |
| `save_loading` / `save_loaded(user)` / `before_save(user)` / `after_save(user)` | the current slot is read / written |
| `save_copied(from, to)` / `save_deleted(slot)` | slot operations |
| `serialize_begin_save(serializer)` / `serialize_end_save(serializer, data, position)` / `serialize_begin_load(serializer, data, position)` / `serialize_end_load(serializer)` | every hxbit stream the game writes or reads; see [dcmod: gameplay events](./dcmod-events.md#serialisation) |

## Per-slot mod data (`dcmod.saves`)

The game's save is serialised with `hxbit`, which a mod cannot extend, so mod
state lives beside it: one JSON file per mod per slot
(`hlmod_data/<mod id>/slots/<slot>.json`), kept in step with the game - copy a
slot and your data is copied, delete one and it goes with it. `saves.data()`
returns a [`Store`](./storage-and-scheduling.md) for the current slot;
`saves.current_slot()` tells you which. [`dcmod.persist`](./dcmod-persist.md) builds on it to
keep Python-only attributes of weapon and item subclasses across save and load.

## Game data (`dcmod.data`)

[`heaps.cdb`](./heaps.md) pointed at `data.cdb`: `add`, `modify`, `remove`,
`clone`, `patch`, `apply_file`, plus `clone_weapon(source, new_id, item={...},
weapon={...}, linked="clone")` to copy an existing weapon's rows (and, by default, those of
its off-hand half or evolved form, re-linked: see [`clone_weapon`](./dcmod-data.md#clone_weapon)). Register patches in
`initialize()`; they apply as the game reads the file.

## Text (`dcmod.lang`)

`lang.add({...}, language=None)` merges strings into every language table
load (exact language, then base language, then the language-less fallback);
`lang.t(key, **params)` translates with the game's own lookup (`::name::`
placeholders). `lang.key(...)` makes a text the menu and console APIs translate
for you:

### Localising your mod

```python
from dcmod import lang, menu

lang.add({"MY_RESET": "Remise à zéro"}, language="fr")        # or lang.add_file("fr.po", "fr")
menu.button(lang.key("MY_RESET", default="Reset stats"), reset_stats,
            description=lang.key("MY_RESET_DOC", default="Zeroes {what}", what="the counters"))
```

- Anywhere dcmod's menu or console APIs take text (`menu.page/add_page/button/toggle/pause_button`,
  `page.toggle/button/label/separator`, `description=`, `console.command(help=...)`,
  `console.log`), pass either a plain `str` (shown as is) or
  `lang.key(key, default=None, **params)`. `params` fill `{name}` (and the game's
  `::name::`) in the text. `str(lang.key(...))` resolves it explicitly.
- It is resolved when the widget is built, in the language the game uses at that
  moment (`lang.current()`, the game's `Lang.LANG`). Options pages and pause
  menus are built every time they open, so a menu opened after a language
  change shows the new language. A page that stays on screen across a language
  change is only redrawn if the game rebuilds it.
- Lookup order: mod tables for the current language (exact, base, language-less),
  the game's own table, mod tables for `en`, your `default`, the key itself. It never raises.
- `settings_page(..., key_prefix="MY_SETTING_")` looks up `MY_SETTING_<NAME>` (label) and
  `MY_SETTING_<NAME>_DOC` (description) per setting, with the usual English text as the default.
- dcmod's own pages and console messages use the same tables (English and French ship with dcmod).
  Console argument errors translate their
  wording; the offending values and your own function/option names stay as typed.

## Weapons (`dcmod.weapons`)

`@weapons.register("MyId")` supplies `factory(hero, item) -> Weapon` for an
item id; unregistered ids are left to the game.
The id also needs `item` and `weapon` rows - `data.clone_weapon` makes them.
`weapons.define(...)` does all of it in one call, including loot pools and assets
(see [dcmod weapons](./dcmod-weapons.md)); `dcmod.assets` adds loose resource files.

More: [data and language](./dcmod-data.md) (path edits, validation, `.po`/`.mo`, Steam Cloud).

## Options menu (`dcmod.menu`) and key bindings (`dcmod.keys`)

Toggles, buttons, sliders, selectors, single-choice lists, colour rows, rebindable keys
for a mod's own actions, mod pages under Options > Mods, pause-menu buttons and
dcmod's own settings page: see [dcmod menu](./dcmod-menu.md).

## Console commands (`dcmod.console`)

`@console.command("name", "help", aliases=...)` registers `/name` with typed
arguments, usage errors, `/help` listing and Tab completion; see
[dcmod console](./dcmod-console.md).

## Performance patches

dcmod ships [bytecode patches](./bytecode-patches.md) that always apply (there is
no setting): the `Delayer.addF`/`addMs`/`addS` fix for the Panchaku combo lag
spike, one multi-section patch file, `dcmod.delayer` (all three functions apply together or not at all;
the ids `dcmod.delayer-addf`/`-addms`/`-adds` also name its sections in `hlmod.toml`
`[patches]`). They are applied before the game starts, cached after the first launch
(which takes about 16 s once), and skipped with a loud message if a game update
changes the functions they target.

## Settings

Stored in `hlmod.toml` under `[dcmod]`: `remove_news`, `hide_controller_warning`,
`skip_logos`, `block_score_submission`, `game_debug_commands` (off; the game's own
[debug commands](./dcmod-console.md#the-games-own-debug-commands), forces score blocking), `ingame_logs`, `custom_build_text`,
`log_color` (a colour row on the dcmod options page), `run_workshop_scripts` (off; lets Steam Workshop mods run hscript on every
event, third-party code: [dcmod hscript mods](./dcmod-scripts.md), with `workshop_script_mods` and `workshop_script_dirs`) and `predictable_stamp`. `predictable_stamp` is **off** by default:
its fixed value belongs to a single game build, and on any other the game
rejects its own `res.pak`; dcmod ignores it on other builds. See
[accepted game builds](./dcmod-builds.md).

## What is not here (compared with DCCM)

`hxbit` serialisation hooks and Steam Cloud sync for mod slot data are not available.
