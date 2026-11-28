---
sidebar_position: 21
---

# Roadmap: what is still missing

A working list of what is known to be missing or unproven in `dcmod` and in hlmod's
tooling. "Verified" means exercised in the real game or by a test; "needs a live check"
means it was written against decompiled code and passes its tests, but has not been seen
working in the real game or on the platform in question.

## Recently done

Offline-verified (unit tests, fixtures, real-data harnesses); live checks are tracked below.

| Area | What landed |
|---|---|
| dcmod | Console (typed arguments, aliases, `/help`, Tab, tolerant tokenizer, logger mirror); hero/mob/level/loot/item events incl. `hero_placed`; Mods options pages, pause buttons, settings page with toggles, sliders, selectors and colour rows; localisable menu/console text (`lang.key`, `en` + `fr`); `weapons.define` + `dcmod.assets`; data path edits, validation and overlap warnings; `.po`/`.mo` language files; opt-in game debug commands; accepted-builds table; pause-aware timers |
| Native | Plain values for defaulted `ref<T>` parameters; stack-backed `hl.Ref` arguments in hooks; 64-argument dynamic calls; uncaught-error policy with crash reports and a watchdog; profiler session rewrite; HL worker-thread stack registration fix; `Dynamic` callbacks from Python and calling `nargs == -1` closures |
| Framework | Hooks are safe by default (`safe=False` / `HLMOD_STRICT_HOOKS`); skipped-hook startup report; version-aware dependencies; op-level bytecode patches (`mode: edit`); `heaps` streamed reads, loose-only listings, `heaps.replace`; layered user paks (`heaps.add_pak`, priorities, the `heaps.fs` / `LayeredFS` Python view; `dcmod.assets.add_pak`); `heaps.cdb` field removal, list edits, custom types; pak size rules, atlas and colorswap tooling; readable stub names |
| SDK | `hlmod-sdk find`/`show`, templates, `pack`, `install-mod` (see `docs/hlmod-sdk.md`) |
| Round 2 | Layered user paks (`heaps.add_pak`, `heaps.fs`); paired-weapon cloning and `game <seed>`; radio and keybind rows (`dcmod.keys`); multi-function atomic `.hlpatch` files; the game's own exceptions bypass the uncaught-error policy, per-game watchdog default; Workshop hscript mods run persistently (`dcmod.scripts`, off by default); ASAN/UBSAN/valgrind pass (two real defects and two latent ones fixed: REPL shutdown segfault, profiler and watchdog handoffs) |
| Windows | Review pass: six defects fixed; a MinGW build runs the fixture suites under Wine. Nothing has run on real Windows or MSVC |

## 1. Live checks still owed (do first)

Things that pass their tests but were never seen in the real game:

- **Menus.** How the Mods pages, sliders/selectors/colour rows, the settings page and
  pause-menu buttons look and navigate (keyboard, gamepad), in English and French (font
  coverage of accented characters); `set` ran twice per selector push in a live check (idempotent,
  cause unknown); a language switch while a Mods page is open.
- **Console.** A physical Tab press, command/handler removal on a real mod unload, `/help`
  and Tab listing the game's own debug commands, running the debug commands in a run.
- **Hooks on `ref` parameters.** Hook `Data.loadFrom` and `Tool.Save.delete` directly and
  remove dcmod's workarounds and `allow_refs` uses (now no-ops); plain values boxed for the
  options widgets; the scheduler pause (`Game.ME.paused`).
- **Weapons.** A natural drop in a run, blueprint unlock at the Collector, a custom icon
  atlas, a repacked atlas/palette loaded through `assets.add_dir`, a mod pak near the 2^31 limit.
- **Safety.** `block_score_submission` actually preventing submission; the uncaught-error
  policy and profiler against the real game (the Dead Cells `ErrorHandler` hang was never
  reproduced).
- **`hxbit`.** A save/load round trip of a Python-subclass instance (see
  `reports/hxbit-hooking.md`: expected to reload as the base class, unobserved).
- **Assets.** Replaced images of different dimensions rendering; audible results of replaced
  sounds; `heaps.transform` on a large real music file.

## 2. Platforms

- **Windows.** Compile and run the MSVC leg; `tests/uncaught` and `tests/profiler` on real
  Windows (watchdog, `_exit`, thread suspension); the wide-character path code with a non-ASCII
  user directory; the stderr redirection in `console_proxy.c`; stub file names that differ only by
  case. The new profiler CI step is `continue-on-error`.
- **macOS.** Not supported. See `reports/macos.md` (gitignored, local) for the assessment:
  hardened-runtime/signing vs. code patching, `DYLD_*`, an embedded Python bundle, and the
  x86-64-under-Rosetta route.
- **x86-64 only.** Native hooks use an x86-64 prologue decoder; aarch64 is out of scope for this branch.

## 3. `dcmod` gaps

- **Events.** Hero attack/dash/jump have no single-call hook point (poll `hero_update`).
- **Weapons.** `clone_weapon`/`weapons.define` re-link paired weapons (`linked="clone"`: the
  22 linked weapons are cloned as closed sets with derived partner ids; partners get factories).
  What remains is class code that hard-codes ids (`CrossBowOffHand` ammo refill, snake sword
  swap, `CombinedTickScythe`: `data.CLASS_LITERALS`), which a copy still reaches the originals
  through. `FlyingSword` has a weapon row but no entry in `weapon_classes.json`.
- **Debug commands.** `game <seed>` works (dcmod replaces the game's command; the seed reaches
  `User.newGame` through a hook, `options.debug` stays null). Runs using debug commands can still
  unlock achievements and send run stats; the game has no cheat flag, so a dcmod-side marker
  would be needed.
- **Options widgets.** No free text or number typing (the game has no such options widget).
  `menu.radio` (single-choice rows from `addRadioWidget`; `addRadioLangWidget` is hard-wired
  to the language and not usable) and `menu.keybind` (a mod's own actions, saved per mod in
  `modcore.storage`, read with `dcmod.keys`) exist. The game's keyboard/gamepad rows cannot
  take a mod action (fixed 38-action index into `BindingProfiles`), so the keybind row is a
  simple widget with its own capture: no modifier combinations, one key and one pad button
  per action, pad buttons shown as numbers, and not yet played through in a real game.
- **Saves.** Mod slot data does not follow Steam Cloud (dcmod warns once). A design exists in
  `reports/cloud-sync-design.md` (opt-in `saves.sync(...)`, one bundle per slot written through
  the game's own `File.saveBytes`); it is not implemented.
- **`hscript`.** Done in part: `dcmod.scripts` (setting `run_workshop_scripts`, off by default) runs
  hscript files from `<Workshop mod>/hlmod/*.hx` with the game's stock interpreter and gives them an
  `Hlmod` object (events, timers, per-mod storage, read-only data), see `docs/dcmod-scripts.md`.
  Not done: the game's own level-generation scripts (`Scripts/Struct`) still see no `Hlmod`, scripts cannot
  add data/assets/hooks, no sandbox beyond the closed global scope, and a second level/run and a real
  Workshop item were not exercised live (`reports/hscript-exposure.md` has the background).
- **`hxbit`.** A save/load round trip of a Python-subclass instance (see
  `reports/hxbit-hooking.md`: expected to reload as the base class, unobserved).
- **Assets.** Replaced images of different dimensions rendering; audible results of replaced
  sounds; `heaps.transform` on a large real music file.

## 2. Platforms

- **Windows.** Compile and run the MSVC leg; `tests/uncaught` and `tests/profiler` on real
  Windows (watchdog, `_exit`, thread suspension); the wide-character path code with a non-ASCII
  user directory; the stderr redirection in `console_proxy.c`; stub file names that differ only by
  case. The new profiler CI step is `continue-on-error`.
- **macOS.** Not supported. See `reports/macos.md` (gitignored, local) for the assessment:
  hardened-runtime/signing vs. code patching, `DYLD_*`, an embedded Python bundle, and the
  x86-64-under-Rosetta route.
- **x86-64 only.** Native hooks use an x86-64 prologue decoder; aarch64 is out of scope for this branch.

## 3. `dcmod` gaps

- **Events.** Hero attack/dash/jump have no single-call hook point (poll `hero_update`).
- **Weapons.** `clone_weapon`/`weapons.define` re-link paired weapons (`linked="clone"`: the
  22 linked weapons are cloned as closed sets with derived partner ids; partners get factories).
  What remains is class code that hard-codes ids (`CrossBowOffHand` ammo refill, snake sword
  swap, `CombinedTickScythe`: `data.CLASS_LITERALS`), which a copy still reaches the originals
  through. `FlyingSword` has a weapon row but no entry in `weapon_classes.json`.
- **Debug commands.** `game <seed>` works (dcmod replaces the game's command; the seed reaches
  `User.newGame` through a hook, `options.debug` stays null). Runs using debug commands can still
  unlock achievements and send run stats; the game has no cheat flag, so a dcmod-side marker
  would be needed.
- **Options widgets.** No free text or number typing (the game has no such options widget).
  `menu.radio` (single-choice rows from `addRadioWidget`; `addRadioLangWidget` is hard-wired
  to the language and not usable) and `menu.keybind` (a mod's own actions, saved per mod in
  `modcore.storage`, read with `dcmod.keys`) exist. The game's keyboard/gamepad rows cannot
  take a mod action (fixed 38-action index into `BindingProfiles`), so the keybind row is a
  simple widget with its own capture: no modifier combinations, one key and one pad button
  per action, pad buttons shown as numbers, and not yet played through in a real game.
- **Saves.** Mod slot data does not follow Steam Cloud (dcmod warns once). A design exists in
  `reports/cloud-sync-design.md` (opt-in `saves.sync(...)`, one bundle per slot written through
  the game's own `File.saveBytes`); it is not implemented.
- **`hxbit`.** Not hookable from hlmod yet; `reports/hxbit-hooking.md` recommends serializer
  events (`begin/endSave`, `begin/endLoad`) first. Not implemented.
- **`dcmod.console`.** `addCommand` could now take native callbacks through
  `make_dynamic_callback`; our dispatch hook still covers everything it needs.
- **Cleanup after the `ref` work.** Remove the `Data.loadFrom`/`Save.delete` workarounds once
  verified live.
- **Builds.** Two seeded build hashes are unverified; add more builds via `dcmod/builds.py`.
- **Interplay with the game's own mod layer.** dcmod now hooks `ScriptManager.loadScripts`/`reset` to run
  Workshop `hlmod/*.hx` scripts (see the `hscript` bullet in section 1). `CDBManager` and the game's
  own mod pak loading are only studied (`reports/hscript-exposure.md`, layered paks study in `docs/heaps.md`).

- **DCCM compatibility.** Deferred: porting DCCM mods to hlmod is the supported path. A feasibility
  study (hosting .NET inside `hl`, `reports/dccm-on-hlmod-vm.md`, local only) found it possible on Linux but
  months of work; a cheap first step if wanted is loading a DCCM mod's `res.pak`/`data.cdb` through
  `heaps.add_pak` and the cdb diff tooling.

## 4. Native layer (`hlmod-hl`)

- **More patch kinds.** Adding new functions,
  and applying patches to bytecode already in memory (the first launch re-serialises the whole
  file, about 16 s for Dead Cells; later launches use the cache). The pre-launch report is not in the REPL.
- **Python subclass overrides** still cannot receive stack-backed references.
- **Uncaught-error follow-ups.** Done: the game's own exceptions now always pass through
  `call_original` and hook chains unchanged (only Python-originated errors meet the policy), and
  `game_profiles.c` carries a per-game `uncaught_watchdog` default (Dead Cells: 60 s). Still open:
  a Dead Cells-specific mitigation for `tool.ErrorHandler` (skip or bound its HTTPS upload, which has
  no total deadline and is sent twice per error); the handler's modal `hl.UI.WinLog` on Windows waits
  for a click, so the 60 s watchdog still ends that session (untested on Windows); neither the
  decompilation findings nor the 60 s value has been exercised against a live Dead Cells error.
- **ASAN/UBSAN/valgrind** now run the native suites (`just test-sanitize`, `just test-valgrind`,
  `tests/sanitize/threads.py` for helgrind/drd; see [Building](./building.md#sanitizers)). Not covered:
  ThreadSanitizer (needs the `libtsan` runtime), GC-heap overruns (HashLink maps its own pages, so ASAN
  cannot see them), and the Windows legs.

## 5. Framework (`modcore`, `heaps`, SDK)

- **`heaps`.** `loadBitmap`/`watch` forward to the original entry; transforms are skipped above
  `max_transform_size`; `heaps.replace` files are not listed in directories. Atlas text formats are not
  implemented (the game's atlases are a binary `BATL` index). Five colorswap palette PNGs
  (three `ShopMimic`, two `behemoth`) are not byte-exact (identical pixels).
- **`heaps.cdb`.** `diff` ignores column-structure changes; set ops need the column to exist;
  types 12 and 15 are not inspected; the custom-type storage format is unconfirmed against a real
  file (the real data has no custom types); a mod deleting or re-adding a whole line is not
  reported against earlier edits.
- **Mod versions.** Constraints are not re-checked on runtime `load_mod` calls; the `hlmod` version
  string is `0.0.1a`, so `hlmod>=0.0.1` fails (write `hlmod>=0.0.1a`).
- **Stubs.** Array element types are not in the bytecode (`ArrayObj` stays untyped); editor
  hover with the long `Anon_...` names is unchecked.
- **SDK.** No remote registry or Workshop path, no update checks (explicitly out of scope so far). The install
  registry stores a commit, not an hlmod version, so `install-mod` only checks `hlmod>=...` when given
  `--hlmod-version`. `slugify("3cool")` gives `_3cool`, which the loader skips (names starting with `_`): `new` should
  prefix a letter. `hlmod-sdk find` needs crashlink (installs only have it if the release ships `mods/_vendor`) and its
  index build peaks near 2 GB; `show` takes 45-85 s on large functions.
- **Tests.** No automated live-game smoke test (deliberately skipped: it needs Steam).
