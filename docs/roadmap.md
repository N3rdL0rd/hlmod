---
sidebar_position: 21
---

# Roadmap: what is still missing

A working list of known shortfalls in `dcmod` and in hlmod's tooling, ordered by
how much they cost a mod author. "Verified" means exercised in the real game or
by a test; anything not so marked was written against decompiled code and has
not been seen working.

## 1. Verify what is written (do first)

- **Remaining `dcmod` live checks.** Seen working in the real game: startup
  events, `data` patching, `lang`, per-slot data (including slot copy/delete
  following the game), the scheduler, the options-menu rows (button and
  toggle callbacks), the console hook, score blocking, `run_started`/`run_ended`,
  `hero_ready`/`hero_update`/`hero_dispose`, `save_loading`/`save_loaded`,
  `before_save`/`after_save`, `save_copied`/`save_deleted`, the tutorial weapon,
  and `weapons.register` + `clone_weapon` for a second id (the factory ran).
  Cloned 10-strike weapon combo and `skip_logos` were confirmed by hand. Found
  and documented: `hero_ready` fires before the game places the hero (tile 0,0;
  the spawn is only set before the first `hero_update`). A `hero_placed`-style
  event could remove that footgun.
- **An automated live-game smoke test.** Today this means starting Steam and
  running a throwaway mod by hand. A scripted run (isolated cwd, cloud writes
  blocked, REPL attached, exit after N frames) that asserts the event order
  would catch version drift. It needs Steam, so it can only be a local or
  self-hosted job.
- **Unit tests for the pure-Python parts of `dcmod`** with the native layer
  faked: `lang.resolve`, `saves.copy_slot`/`delete_slot`, `console.dispatch`,
  `menu` registration, `weapons.register` collisions. Currently none exist.
- **Windows.** The pak writer replaces files with `os.replace` while the source
  may still be memory-mapped, which fails on Windows; `PakFile.close()` and the
  atomic writes have only run on Linux.
- **Game version drift.** `predictable_stamp` is build-specific (now off by
  default), and hook names were resolved against one Steam build. Add a
  version table (several accepted bytecode hashes, since `assert_code_sha`
  takes one) and a startup report listing every `optional` hook that was
  skipped.

## 2. `dcmod.console`

Done (typed arguments, aliases, `/help`, completion, tolerant tokenizer,
logger mirroring). Not verified: a physical Tab press, and command/handler
removal on a real mod unload.

## 3. Rest of `dcmod`

- **Options menu.** No slider (the widget takes 12 arguments; hlmod can pass 9).
  Labels are not localised; non-bool settings have no widget. Not seen on screen
  yet: the Mods row alignment, page toggles and pause buttons.
- **Events.** Done: hero/mob/level/loot/item events (see `docs/dcmod-events.md`).
  Missing: hero attack/dash/jump (no single-call hook point found) and `level_left`
  through a real exit door (unseen live).
- **Weapons.** `weapons.define`, drop pools and `dcmod.assets` are done. Unproven:
  a natural drop in a real run, blueprint unlock at the Collector, a custom icon
  atlas rendering, and any build other than the Steam one (the id table is keyed
  by hlboot hash; regenerate with `tools/gen_weapon_classes.py`).
- **Data.** Path edits, validation and overlap warnings are done. `clone_weapon`
  on real data has only been checked in unit tests.
- **Saves.** Mod slot data does not follow Steam Cloud; dcmod now warns once per
  session. Syncing and schema versioning for `Store` remain open.
- **Lang.** `.po`/`.mo` files are supported; `.po` sources of the game itself are
  not in the pak.
- **Run-time score safety.** `block_score_submission` hooks `canSaveScore`;
  verify it actually prevents submission rather than just resolving.
- **Interplay with the game's own mod layer** (`tool.mod.ModManager`,
  `CDBManager`): not studied beyond the reload hook.

## 4. Native layer (`hlmod-hl`, C)

These are the limits that forced workarounds above. Each is a C change.

- **Auto-box plain values for `ref<T>` parameters.** Today a nullable-primitive
  parameter (`Null<Bool>`, `?x:Int`) accepts only `None` or a hand-built
  `HlRef`; `dcmod.menu` boxes manually. Accepting a Python `bool`/`int`/`float`
  would remove a whole class of friction.
- **Receive stack-backed references in hooks.** A hook on a function with a
  `ref` parameter cannot receive it (the call raises from inside the game), so
  `register_hook` now refuses such targets. Copying the value in would make
  `Data.loadFrom` and `Save.delete` hookable directly.
- **Lift the 9-argument limit on dynamic calls**, which blocks
  `addSliderWidget` and any large native signature.
- **Create closures for `Dynamic`-typed callbacks from Python**, needed for the
  game's own `addCommand(name, help, args, callback: Dynamic)`.
- **Uncaught Python errors inside the game.** An exception that escapes a
  callback reaches the game's error handler, which on Dead Cells can hang
  rather than exit. A deliberate policy (log and continue, or write a crash
  report and exit) is needed. `safe=True` covers hooks only.
- **More bytecode patch kinds.** [Bytecode patches](./bytecode-patches.md) replace
  whole functions. Add op-level kinds (insert/replace a few ops, match an
  instruction pattern), new-function patches, and a path that patches bytecode
  already in memory (the first launch currently re-serialises the whole file, about
  16 s for Dead Cells). Add the pre-launch step's report to the REPL (`patches`).
- **Profiler stability.** Starting then stopping `hlmod.profile_start`/`profile_end`
  from the in-game console crashed the process (a segfault inside the profiler
  call); needs a repro and a fix.
- **x86-64-only native hooks** and macOS remain as in
  [Known issues](./known-issues.md).

## 5. Framework (`modcore`, `heaps`)

- **`safe` as the default for decorating hooks?** It is opt-in today. Worth
  deciding whether prefix/postfix hooks should default to it.
- **`heaps.transform`** only sees `getBytes`/`getText`; resources streamed
  through `readBytes`/`open` bypass it. The overlay also cannot add a resource
  that exists only as a loose file for directory listings.
- **`heaps.cdb`:** schema-aware validation and dangling-reference checks, a
  field-removal operation in patch documents, sub-sheet merge semantics, and
  custom types.
- **`heaps.pak`:** entries over 2 GB are only partly supported; no atlas or
  colorswap tooling (DCCM has both).
- **`modcore.scheduler`:** a pause-aware default clock for games that pause.
- **Stubs and discoverability.** Many parameters are typed as opaque
  (`_T83 | None`). Generating readable names for these, plus a search command
  (`hlmod-sdk find <name>` over functions, types and strings) and generated
  docs for the game's classes, would replace today's "decompile it with
  crashlink" step.
- **`hlmod-sdk`:** fold `tools/res.py` in; `new` templates for a weapon mod and
  a data-only mod; packaging a mod with its assets and dependencies.
- **Distribution:** a registry or Workshop path, mod version constraints
  between dependencies, and update checks.
