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

- Typed arguments from annotations (`def give(item: str, count: int = 1)`),
  with conversion errors reported as usage lines instead of a raw `TypeError`.
- List commands in the game's own `/help` (hook it and append), so players can
  find them.
- Aliases (the game's own commands have them, e.g. `/cells|cell|c`) and
  argument completion.
- A tolerant tokenizer: `/say don't` currently fails to parse and falls through
  to "unknown command".
- Confirm how `handleCommand` treats the leading `/` on other builds.
- One consistent registration shape (`command(name, help)` as a decorator
  versus `command(name, help, function)` returning a `Registration`).
- Route `modcore.get_logger()` output to the in-game console behind a setting.

## 3. Rest of `dcmod`

- **Options menu.** No slider: the game's slider widget takes 12 arguments and
  hlmod can pass at most 9 (see "Native layer"). No dedicated "Mods" section
  and no pause-menu button API (DCCM has both; they need custom
  `OptionsSection` enum values and closure cloning). Labels are not localised.
- **Events.** Hero damage, death, kill and pickup events; mob events; level
  enter/exit; `fixedUpdate` for the hero. Only `postUpdate` is exposed.
- **Weapons.** A helper to build a weapon from an existing class by id alone
  (no Python subclass); a path for custom art, animations and sounds (assets
  via `heaps` overlay or a built `.pak`); unlock/blueprint and drop-table
  integration so a new weapon can appear in a normal run, not only by console.
- **Data.** Column and reference validation (`clone_weapon` copies rows without
  checking the `weapon`/`item` sheets agree); detecting two mods changing the
  same line; `modify` replaces nested lists whole, so editing one strike in a
  chain means re-supplying the chain (a path-based edit would be better).
- **Saves.** Mod slot data lives outside Steam Cloud, so it does not follow the
  game's cloud save across machines. Decide a policy (sync, warn, or
  document). Add schema versioning and migrations to `Store`.
- **Lang.** Accept `.mo`/`.po` files, not just dicts.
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
