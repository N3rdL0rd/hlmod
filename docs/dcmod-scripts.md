---
sidebar_position: 19.65
---

# dcmod: hscript mods (Workshop scripts)

Dead Cells' own mod layer (Steam Workshop mods) can only run a few level-generation
scripts. With the `run_workshop_scripts` setting on, dcmod also runs **hlmod scripts**:
plain [hscript](https://haxe.org/manual/target-hscript.html) files shipped inside a
Workshop mod, that live for the whole session and react to every [dcmod event](./dcmod-events.md)
(hero hit, mob killed, level entered, loot, saves, every frame...). No Python, no hlmod
knowledge: one object, `Hlmod`.

> **Warning: this runs third-party code.** The setting is **off** by default. When it is on, every
> enabled Workshop mod that ships an `hlmod/` folder runs code on every game event for the
> whole session, not only while a level is generated, and gets the live game objects
> (`Hero`, `Mob`, `Level`...) as arguments. hlmod does **not** sandbox it (see
> [Security](#security)). Only enable it if you trust every Workshop mod you are subscribed to.
> dcmod logs one warning at startup, and one more the first time each mod subscribes, naming it.

## Settings

Stored under `[dcmod]` in `hlmod.toml`. The first one is on the dcmod options page (with the
warning above, English and French); all three are read **at startup** (turning the first one
off while the game runs stops all scripts at the next event; turning it on needs a restart).

| Setting | Default | Meaning |
|---|---|---|
| `run_workshop_scripts` | `false` | Master switch. Off: no hook is installed, no `Hlmod` exists, nothing is read from mod folders. |
| `workshop_script_mods` | `""` | Optional allow-list: Workshop mod ids (the folder names under the Workshop content directory), comma separated. Empty = every enabled mod. |
| `workshop_script_dirs` | `""` | Local mod directories to run without the Workshop (see [Testing locally](#testing-locally)), separated by `:` (`;` on Windows). Also read from the environment variable `HLMOD_WORKSHOP_DIRS`. |

## A Workshop mod that carries hlmod scripts

```
<mod directory>/
  settings.json          the game's own manifest (name, ...): the game lists nothing without it
  res.pak                required by the game's list (see below)
  hlmod/
    main.hx              every *.hx here runs, in alphabetical order
    extras.hx            (optional) a second file: its own scope, same owner
  Scripts/Struct/*.hx    (optional) the game's own level scripts, untouched by hlmod
```

dcmod reads only `hlmod/`, a folder the game never opens, so a mod can ship vanilla level
scripts too, and several mods with hlmod scripts can be active together (the game itself allows
only one mod with a `Scripts/` folder; `hlmod/` is not that folder). The game lists a mod only
if it has `settings.json` plus either `res.pak` or a `Scripts/` folder, so a script-only mod
ships a `res.pak` (the game merges it over its own; a pak with one placeholder file is enough:
`tools/res.py pak pack`; [not verified with a real Workshop item]) and not a `Scripts/` folder.

Only **active** Workshop mods run: the game activates the subscribed mods listed in the save
(`ModManager.activateMod` -> `ScriptManager.loadScripts`, which dcmod hooks), and the owner
id is the mod's folder name (its Workshop id).

## When scripts run

```
 game start ........ dcmod loads, hooks set (only if run_workshop_scripts = true)
 game_ready ........ Boot finished; local directories start next frame          <-- local scripts run here
 save loaded ....... the game activates its Workshop mods one by one:
                     ScriptManager.loadScripts(<mod>/Scripts/) -> dcmod starts <mod>/hlmod/*.hx
                     on the next frame (after the game reloaded its data)       <-- Workshop scripts run here
 title screen, runs, levels, deaths, new runs ........ listeners stay registered, nothing re-runs
 mod list changed / save reloaded with other mods ... the game deactivates everything
                     (ScriptManager.reset) -> Workshop scripts are dropped, and run again
                     when the game activates the mods again
 setting off / dcmod unloaded ........ every listener, timer and script is released
```

Each script file runs **once** per activation, on the main thread, before any level of that
session is generated. Listeners then persist across levels and runs: write your registrations
at the top level and do not expect them to be re-run each level. Running the same owner again
(a reactivation, `dcmod.scripts.start_owner`) **replaces** that owner's previous listeners and
timers, so nothing ever multiplies. Local directories are not touched by the game's
deactivation. Subscriptions do not survive a game restart (the scripts run again at the next start).

Scripts that start after a lifecycle event already fired still get it: see
[Sticky events](#sticky-events).

## The `Hlmod` object

Everything a script can use besides hscript itself (`null`, `true`, `false`, `trace`, arrays,
strings, closures, `try`/`catch`, `for`, `Math`). Event arguments are exactly what dcmod
publishes (see [dcmod events](./dcmod-events.md)): the game's own objects, so a script can
read fields and call methods of `hero`, `mob`, `level`, ...

| Member | Meaning |
|---|---|
| `Hlmod.on(event, fn)` | Call `fn(args...)` on every `event`. Returns a handle (Int). An unknown name throws. |
| `Hlmod.once(event, fn)` | Same, removed before its first call. |
| `Hlmod.off(handle)` | Remove a listener. `true` if it existed (your own handles only). |
| `Hlmod.events` | Array of every event name. |
| `Hlmod.has(name)` | Whether `name` is an event. |
| `Hlmod.fired(name)` | `true` if a [sticky](#sticky-events) event has fired (and, for `run_started`, the run is alive). Always `false` for other events. |
| `Hlmod.version` | API version string (`"1.0"`). Check it before using newer members. |
| `Hlmod.log(msg)` | Write to the hlmod log (and the in-game console if mirrored), tagged with the mod id. |
| `Hlmod.after(seconds, fn)` | Call `fn()` once later. Returns a handle. |
| `Hlmod.every(seconds, fn)` | Call `fn()` repeatedly (seconds > 0). Returns a handle. |
| `Hlmod.cancel(handle)` | Cancel a timer. Timers use `modcore.scheduler`: they stand still while the game is paused. |
| `Hlmod.config.get(key, default)` / `.set(key, value)` / `.remove(key)` / `.has(key)` | A persistent key/value store of the mod (`hlmod_data/script-<id>/config.json`). Values: null, Bool, Int, Float, String. |
| `Hlmod.save.get/set/remove/has` | The same, per save slot (`hlmod_data/script-<id>/slots/<slot>.json`, kept in step with slot copy/delete). |
| `Hlmod.game()` | The live `pr.Game`, or `null` (title screen). |
| `Hlmod.hero()` | The live hero, or `null` outside a run. |
| `Hlmod.data(sheet, id)` | A **copy** of a CDB row (`Hlmod.data("item", "Rapier").name`), `null` if the id does not exist; throws for an unknown sheet. Nested lists become arrays, nested records objects, enums strings. Changing the copy changes nothing. |
| `Math` | `PI`, `floor`, `ceil`, `round`, `abs`, `min`, `max`, `sqrt`, `pow`, `sin`, `cos`, `tan`, `atan2`, `random`. |

`Type`, `Reflect`, `Std`, `Sys`, file, process and network APIs and hlmod's Python objects are
**not** available.

### Events

All the events of `dcmod.events`, as listed in [dcmod](./dcmod.md) and [dcmod events](./dcmod-events.md)
(`Hlmod.events` has the authoritative list of the running build): lifecycle (`before_init` ...
`console_ready`), `frame`, runs (`run_started`, `run_ended`, `game_update`, `game_post_update`), hero
(`hero_ready`, `hero_update`, `hero_dispose`, `hero_placed`, `hero_damaged`, `hero_healed`,
`hero_died`), mobs, items and loot, levels (`level_entered`, `level_left`) and saves. A script's
listener receives the arguments positionally: `Hlmod.on("hero_damaged", function(hero, amount, source) {...})`.
Listeners for per-frame events (`frame`, `hero_update`, `game_update`) cost a call into hscript each frame:
keep them short.

### Sticky events

Scripts start after the game is up, so lifecycle events have usually fired already. These
are **sticky**: the last arguments are remembered and a script that subscribes later
is called with the same arguments, once, right after its top level finished (so the script
can define the variables the listener needs first), and in the middle of the session
immediately. No extra argument marks a replay; use `Hlmod.fired(name)` if you need to know.

Sticky: `before_init`, `assets_ready`, `game_init`, `game_ready`, `data_loaded`, `console_ready`,
`save_loaded`, and `run_started` while its run is alive (forgotten at `run_ended`). Gameplay
and per-frame events (`hero_*`, `mob_*`, `level_*`, `frame`...) are never replayed: a script that
starts mid-run learns about the current state with `Hlmod.game()` / `Hlmod.hero()`.

### Errors

* A script that throws at its top level is logged (`hlmod script main.hx of '<id>' failed`) and
  the other files and mods carry on; listeners it registered before the error stay.
* A listener or timer that throws is logged with the mod id and event name and never affects
  the game or other scripts. After **5 consecutive failures** it is dropped with a warning
  (a success resets the count).
* A wrong call (`Hlmod.on("nope", f)`, `Hlmod.every(0, f)`, a non-scalar `config.set`) throws into
  the script like any hscript error.

## Example

`<mod directory>/hlmod/main.hx`:

```haxe
// Count what happens, and greet the player on each new level.
var kills = 0;
var seen = Hlmod.config.get("hits_taken", 0);

Hlmod.on("hero_damaged", function(hero, amount, source) {
	seen += 1;
	Hlmod.config.set("hits_taken", seen);
	if (hero.life < 20) Hlmod.log("careful: " + hero.life + " life left after taking " + amount);
});

Hlmod.on("mob_killed", function(mob, killer) {
	if (killer != null) kills++;
});

Hlmod.on("level_entered", function(level, levelId) {
	Hlmod.log("entered " + levelId + ", " + kills + " kills so far, hero is " + (Hlmod.hero() == null ? "not placed yet" : "here"));
});

// A sticky event: runs once right after this file loaded, even though the game is long up.
Hlmod.on("game_ready", function(boot) { Hlmod.log("hlmod scripts started"); });

// A timer: every 10 seconds of unpaused game time, only while a run exists.
Hlmod.every(10, function() {
	var hero = Hlmod.hero();
	if (hero != null) Hlmod.log("life " + hero.life + "/" + hero.maxLife);
});
```

## Testing locally

No Workshop needed: put the folder anywhere (for example `/tmp/mymod/hlmod/main.hx`, no
`settings.json`/`res.pak` needed) and point dcmod at it:

```
HLMOD_WORKSHOP_DIRS=/tmp/mymod ...        # or workshop_script_dirs = "/tmp/mymod" under [dcmod]
```

with `run_workshop_scripts = true` in `hlmod.toml`. The scripts run at `game_ready` (next frame),
owner id `local-<folder name>`. Edit-and-restart is the loop; from the REPL,
`dcmod.scripts.start_owner("local-mymod", "/tmp/mymod", "local")` re-runs a folder and replaces its
listeners. To exercise the Workshop path without Steam, call
`ScriptManager.get_instance().loadScripts("<mod dir>/Scripts/")` (the game's own function; the hook
starts `<mod dir>/hlmod/*.hx` as owner `<mod dir name>`) and `ScriptManager.get_instance().reset()` to deactivate.

## Security

hlmod runs the stock hscript interpreter that is in the game and gives it a fixed, small global
scope, but **hscript is not a sandbox, and neither is this**:

* The interpreter has no `Type`, `Reflect`, `Sys`, `File`, class names, `import` or `new` for
  game classes, and `Hlmod` offers no file, process or network function: the usual escape routes
  are closed *by name*.
* Event arguments and `Hlmod.game()` / `Hlmod.hero()` are **live** game objects, and hscript reads
  and writes any field and calls any method of an object it holds (HashLink reflection; only the
  game's own interpreter blocks `p_*` names, ours does not). A script can therefore change a run
  (`hero.life = 9999`), the game's state, saves it can reach, and anything else reachable from those
  objects. hlmod has not audited that object graph for a path to a class object or to native I/O
  (for example through fields that hold classes), so assume a hostile script might find one.
* A script runs on the game's main thread with no time limit: an endless loop freezes the game.
* The setting exists because of all this. It is the equivalent of installing a Python mod from the
  Workshop's author: only run scripts of authors you trust, and use `workshop_script_mods` to name them.

For mod authors: scripts are not hidden or obfuscated by the game; players can read your `hlmod/`
folder, and your `Hlmod.config` / `Hlmod.save` data is plain JSON under `hlmod_data/`.

## Limits

* Scripts see only dcmod's events (no new hooks) and cannot define new weapons, data or assets:
  those still need a Python mod or the Workshop's `res.pak`.
* hscript is an interpreter over reflection: fine for events, slow for per-frame work on many
  entities. Members the game compiler removed or inlined do not exist at run time (a call fails
  with `Invalid function null`); that set differs between game builds.
* The game's own level scripts (`Scripts/Struct`) are unchanged and still run only during level
  generation; they do not see `Hlmod`.
* Only strings, numbers, booleans and null can be stored with `Hlmod.config` / `Hlmod.save`.
