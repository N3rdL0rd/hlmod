---
sidebar_position: 6
---

# hlmod-sdk

[`sdk/`](https://github.com/N3rdL0rd/hlmod/tree/main/sdk) is a small, globally-installable CLI that does everything the graphical
installer does - download a build, install it into a game directory, remember where you put it - plus one thing the GUI
doesn't: scaffolding a starter mod project against any install it knows about. It exists mostly so you never have to open
a file browser to make a mod. `hlmod-sdk install`, then `hlmod-sdk new`, and you have a project with working editor
intellisense before you've written a line of Python. `hlmod-sdk find` looks up the function, class or string
to hook in the game's bytecode; `hlmod-sdk pack` and `hlmod-sdk install-mod` turn a project into a checked,
distributable archive and install one into a game.

The interesting bit isn't the CLI itself, it's that it *isn't* a reimplementation of the [graphical installer](./installation.md).
`installer/main.py` (the Qt GUI) imports `install()` straight out of `hlmod_sdk.installer` and runs it on a background
thread; the CLI in `hlmod_sdk/cli.py` calls the exact same function. One install routine, two front ends, and both of
them record what they did into the same [registry file](#the-install-registry) - which is the whole reason `hlmod-sdk new`
can find an install you made with the GUI three weeks ago without you typing the path back in.

## Installing the CLI itself

```sh
# straight from a checkout of this repo...
uv tool install ./sdk
pipx install ./sdk

# or from PyPI! <-- ignore this, I'm too lazy to publish on PyPi
# uv tool install hlmod-sdk
# pipx install hlmod-sdk
```

It's a normal Python package (`requires-python = ">=3.10"`, one dependency: `requests`) that installs a `hlmod-sdk`
console script (`hlmod_sdk.cli:main`). `uv tool install` and `pipx install` both put that script on your `PATH` in an
isolated environment, which is the entire point - you shouldn't need a virtualenv lying around just to install a modding
framework.

## `hlmod-sdk install`

```sh
hlmod-sdk install <directory> [--type TYPE] [--version VERSION] [--tweak TWEAK] [--no-auto-detect]
```

`directory` is the only required argument - the game folder to install into, created with `os.makedirs` if it doesn't
already exist. Everything else has a default that's right for a plain vanilla install.

**`--type`** picks which nightly build variant to download. The valid choices depend on *the platform running
`hlmod-sdk`*, not the target game - the CLI only offers build types for your own OS, so cross-installing a Windows
build from a Linux machine isn't currently possible through this command. Default is the first entry below for your OS:

| `--type` | nightly artifact | platform |
|---|---|---|
| `gcc-release` (default on Linux) | `Linux-gcc-Release` | Linux |
| `gcc-debug` | `Linux-gcc-Debug` | Linux |
| `clang-release` | `Linux-clang-Release` | Linux |
| `clang-debug` | `Linux-clang-Debug` | Linux |
| `msvc-release` (default on Windows) | `Windows-msvc-Release` | Windows |
| `msvc-relwithdebinfo` | `Windows-msvc-RelWithDebInfo` | Windows |
| `mingw-release` | `Windows-mingw-Release` | Windows |

An unrecognized `--type` fails fast with `error: unknown build type 'foo'; choose from: ...` rather than trying to
download something that doesn't exist.

**`--version`** is `latest` by default, which asks GitHub for the current HEAD commit of `main` and then finds the
newest successful `Nightly Build` workflow run for that commit's SHA. You can pass any commit SHA that has a
corresponding nightly build if you need to pin to something specific (bisecting a regression, matching a build a
friend is using, etc.) - `hlmod-sdk install ~/games/foo --version a1b2c3d`.

**`--tweak`** (repeatable) applies one of a handful of install-time adjustments, each with a short CLI alias:

| alias | effect |
|---|---|
| `steam` | Use the game's existing `steam.hdll` (and `libsteam_api.so` on Linux) instead of hlmod's bundled build |
| `sdl` | Use the game's existing `sdl.hdll` instead of hlmod's bundled build |
| `openal` | Use the game's existing `openal.hdll` (and `OpenAL32.dll` on Windows) instead of hlmod's bundled build |
| `dcmod` | Install the Dead Cells mod (`dcmod`) alongside the base framework |
| `no-base-mods` | Skip installing `hlobj`, `hlvalues`, and `modcore` - just the raw `hlmod` native module and its `.pyi` stub |

:::warning
`--tweak` only takes effect together with `--no-auto-detect`. By default the installer *auto-detects* tweaks by
inspecting the target directory - `steam.hdll` present means "use existing steam", a `deadcells`/`deadcells.exe`
binary means "install dcmod", and so on - and that auto-detected set silently **replaces** whatever you passed with
`--tweak`, it doesn't merge with it. If you want manual control, say so explicitly:

```sh
hlmod-sdk install /path/to/game --no-auto-detect --tweak dcmod --tweak steam
```
:::

Auto-detection (`detect_tweaks`) checks: `steam.hdll` present *and* running on a POSIX host → use-existing-steam;
`sdl.hdll` present → use-existing-sdl; `openal.hdll` present *and* running on Windows → use-existing-openal; a
`deadcells`/`deadcells.exe` binary present → install dcmod. It never auto-selects `no-base-mods` - skipping the
framework mods is something you have to ask for on purpose.

Under the hood, a successful `install()` call does, in order: resolve the version to a commit SHA and workflow run
ID, download `hlmod-hl-nightly-python3.13-<artifact>.zip` from `nightly.link`, extract it into `<directory>/hlmod`,
resolve tweaks (auto or manual), then copy the framework-managed pieces into place - a `run_hlmod.sh` (Linux) or
`run_hlmod.bat` (Windows) launcher script that sets `PYTHONHOME`/`PYTHONPATH` (and `LD_LIBRARY_PATH` on Linux) to
point at the bundled embedded Python before exec-ing `hl.bin`/`hl.exe`, plus `hlobj.py`/`hlobj.pyi`/`hlvalues.py`
and the `modcore` package into `mods/` (unless `no-base-mods`), plus `hlmod.pyi` unconditionally, since `import hlmod`
needs its stub even with the framework skipped. It only ever touches those specific paths - any other mods already
sitting in `mods/`, yours or someone else's, are left alone across reinstalls and updates. The very last step records
the install in the registry; that step is best-effort (an `OSError` there is swallowed rather than failing an
otherwise-successful install).

## `hlmod-sdk list`

```sh
hlmod-sdk list
```

No arguments. Prints every registered install, most recently installed first, one entry per index:

```
1. /home/user/games/deadcells
   build: Linux-gcc-Release  version: a1b2c3d  installed: 2026-09-10T18:04:22+00:00
2. /home/user/games/some-other-hl-game
   build: Windows-msvc-Release  version: 7f3e9aa  installed: 2026-08-02T09:11:47+00:00
```

If nothing is registered yet it prints a hint to run `hlmod-sdk install` first and exits with status 1.

## `hlmod-sdk new`

```sh
hlmod-sdk new <name> [--install SELECTOR] [--dir PATH] [--template NAME]
```

`name` becomes the mod's id after slugification: anything that isn't `[a-zA-Z0-9_]` becomes an underscore, leading
and trailing underscores are stripped, and a leading digit gets an underscore prefixed (`3cool` → `_3cool`) since it
wouldn't be a valid Python module name otherwise. A name that slugifies to nothing raises an error.

`--install SELECTOR` picks which registered install to target. The selector can be a 1-based index matching
`hlmod-sdk list`'s output, an exact install path, or a unique case-insensitive substring of one - `--install 2`,
`--install /home/user/games/deadcells`, and `--install deadcells` are all valid ways to pick the same entry, as long
as the substring only matches one install. If you omit `--install` entirely: with exactly one install registered it's
used automatically; with zero, you get told to run `install` first; with more than one, you get an error listing
every candidate so you can pick.

`--dir PATH` sets the output directory; it defaults to `./<name>` under the current working directory. The directory
must not already exist - `hlmod-sdk new` refuses to write into (or silently merge with) an existing folder.

`--template NAME` picks what to generate (default `basic`); see [Templates](#templates).

```sh
hlmod-sdk new my_mod
hlmod-sdk new my_mod --install 2
hlmod-sdk new my_mod --install deadcells --dir ~/projects/my_mod
hlmod-sdk new my_sword --template weapon
```

## Templates

Each template is a directory of files under `sdk/hlmod_sdk/templates/<name>/` (shipped in the wheel). `{mod_id}`,
`{mod_title}`, `{MOD_ID}` and a few other tokens are substituted in file contents and file names; nothing else is
touched, so the Python in a template is real Python. Every template renders to a `README.md` with the **exact run command
for the target install**, a `pyrightconfig.json`, and a mod whose `MOD_INFO` has a `version` and the right
`dependencies`:

| `--template` | layout | `dependencies` | what it shows |
|---|---|---|---|
| `basic` (default) | `<id>.py` | none | `MOD_INFO` and `initialize()` |
| `weapon` | `<id>/__init__.py`, `<id>/assets/` | `dcmod>=0.2`, `heaps>=0.3` | a Dead Cells weapon: a `DashSword` subclass, `dcmod.weapons.define`, a `/give<id>` console command, and a `heaps.add_overlay_dir` assets directory (modelled on [the custom-weapon tutorial](./tutorial-custom-weapon.md)) |
| `data` | `<id>.py` | `dcmod>=0.2`, `heaps>=0.3` | a data-only mod: `data.modify` and a `heaps.cdb` path edit (`strikeChain[0].power[0]`) on `data.cdb`, and a text added with `lang.add` in two languages and shown with `lang.key` (see [data](./dcmod-data.md)) |
| `menu` | `<id>.py` | `dcmod>=0.2` | an `Options > Mods` page with a toggle, a slider and a choice, bound to a `Settings` object stored with `modcore.config` (see [the menu](./dcmod-menu.md)) |
| `patch` | `<id>/__init__.py`, `<id>/patches/example.hlpatch` | none | a [bytecode patch](./bytecode-patches.md) with an `expect:` fingerprint (checked against the real Dead Cells bytecode) and a commented edit-mode version. Patches are only found in a package directory, hence the layout |
| `hook` | `<id>.py` | `dcmod>=0.2` | `@hook`, `@postfix_hook` and an `events.hero_damaged` subscriber, with `safe` and `optional` explained in comments and the README (see [hooks](./mods-hooks-events.md#hooks-that-cannot-take-the-game-down-safe-and-optional)) |

The Dead Cells templates name `hlboot.dat` in their run command; `basic` leaves `<game>.hl`. The weapon and hook
templates type-check cleanly with pyright against a real install's generated stubs
(`sdk/tests/test_templates.py` runs pyright on every rendered template when it is installed and a mods directory with
Dead Cells stubs is available: `HLMOD_STUB_MODS=/path/to/mods`, default `/tmp/dcrun/mods`).

A template project is not a copy of the game's `mods/` folder: keep it in its own directory and load it with
`HLMOD_EXTRA_MODS`, which is exactly what the generated README's command does:

```sh
cd "/home/user/games/deadcells" && HLMOD_EXTRA_MODS="/home/user/projects/my_sword" ./run_hlmod.sh hlboot.dat
```

(on Windows installs the README gives `cd /d "..." && set "HLMOD_EXTRA_MODS=..." && run_hlmod.bat hlboot.dat`).
Keeping the project separate means `git status` in your mod repo never has to think about the rest of the game's files, and
reinstalling or updating hlmod never touches your project.

`pyrightconfig.json` points a type checker at the target install's `mods/` directory so `from stubs...`,
`from modcore import ...`, and `import hlmod` all resolve without copying anything or running a generator step; it
includes `<id>.py` (or the `<id>` package). See [Editor support](./editor-support.md):

```json
{
  "include": ["my_mod.py"],
  "extraPaths": ["/home/user/games/deadcells/mods"],
  "pythonVersion": "3.12",
  "typeCheckingMode": "standard"
}
```

:::note
A name that slugifies to a leading digit (`3cool` → `_3cool`) is a valid Python module name, but the mod loader
skips names starting with `_`, so `hlmod-sdk pack` refuses it. Start mod ids with a letter.
:::

## `hlmod-sdk pack`

```sh
hlmod-sdk pack [DIR] [-o out.zip] [--mod NAME] [--pak] [--strip] [--build SHA256] [--install SELECTOR] [--install-after]
```

Packages the mod project in `DIR` (default `.`) as `<id>-<version>.hlmod.zip` (in the current directory unless `-o`
says otherwise). `DIR` is a project directory holding `<id>.py` or `<id>/__init__.py` (or the package directory itself).
Nothing is imported: `MOD_INFO` is read with the same literal parser the runtime uses
(`hlmod-hl/python/mod_sorter.py`, loaded by path; a built wheel carries a copy), so a mod that needs the game still
packs anywhere.

**Validation** runs first and reports *every* problem at once, then exits 1 without writing anything:

* `MOD_INFO` is a literal dictionary; `id` is a valid slug (letters, digits, `_`, starting with a letter; not `hlmod` or
  `stubs`) and equals the module file / package directory name; `version` is present and parses with the
  [version grammar](./mods-hooks-events.md); every `dependencies` entry parses (`dcmod>=0.2,<1`, `?optional`,
  `hlmod>=0.0.1a`), none depends on the mod itself or lists an id twice; `name`, `description`, `license` are strings and
  `authors` a string or list.
* every `.py` file compiles (syntax only; nothing is executed).
* no `__pycache__`, `.pyc`, `.git`, `.idea`, `.vscode`, `*.swp`, `*~`, `.DS_Store`... in the package, and no symbolic links.
  `--strip` leaves junk out instead of failing (handy after running the game against the project, which creates `__pycache__`).
* every `patches/*.hlpatch` parses with `modcore._patches.format.parse` (header keys, `expect:` format, edit-mode steps,
  non-empty body), patch ids are unique, and no `.hlpatch` sits outside `<id>/patches/` where it would never load. The
  parser comes from a hlmod checkout or from `--install`'s `mods/modcore/_patches`; with neither, packing continues with
  a warning that patches were not validated.
* `--build` digests (and an optional `MOD_INFO["builds"]` list) are lowercase hex sha256.

**`--pak`** additionally builds `<id>/res.pak` from `<id>/assets/` with the pure-Python `heaps.pak` writer (`tools/res.py pak
pack`), in strict mode, so an archive the game could not load (any entry or the total over 2 GiB - 1) is a packing
error. The loose `assets/` files stay in the archive too; the pak is for mods that mount it themselves.

**`--install-after`** runs `install-mod` on the result.

Single-file mods cannot ship `patches/` or `assets/` (they have nowhere to live in `mods/`): move the mod into a package
directory. Packing the same files twice gives byte-identical archives (fixed timestamps, sorted entries).

### Archive layout and manifest

A plain zip whose paths mirror the `mods/` directory it installs into:

```
hlmod-mod.json            manifest
<id>.py                   single-file mod, or
<id>/__init__.py          package mod
<id>/patches/*.hlpatch
<id>/assets/...
<id>/res.pak              only with --pak
```

`hlmod-mod.json` (schema version 1) is generated, never hand-written:

```json
{
  "schema_version": 1,
  "id": "my_sword",
  "name": "My Sword",
  "version": "0.1.0",
  "description": "A custom Dead Cells weapon.",
  "authors": [],
  "license": "",
  "dependencies": ["dcmod>=0.2", "heaps>=0.3"],
  "hlmod": "",
  "builds": [],
  "kind": "package",
  "files": {
    "my_sword/__init__.py": {"sha256": "…", "size": 1433}
  },
  "pack_tool": {"name": "hlmod-sdk", "version": "0.2.0"}
}
```

`hlmod` is the combined constraint of a `hlmod>=...` entry in `dependencies` (empty when the mod states none);
`builds` lists the game bytecode sha256 digests the mod is known to work with (empty = unrestricted; informational,
shown to humans, not enforced by the loader); `files` hashes every shipped file.

## `hlmod-sdk install-mod`, `list-mods`, `remove-mod`

```sh
hlmod-sdk install-mod <archive|dir> [--install SELECTOR] [--force] [--hlmod-version V]
hlmod-sdk list-mods [--install SELECTOR]
hlmod-sdk remove-mod <id> [--install SELECTOR] [--force]
```

`--install` selects the target as for `new` (omit it with one registered install). `SOURCE` is a `.hlmod.zip`, an
unpacked archive directory (one with `hlmod-mod.json`), or a mod project (validated and packed in memory). There is
**no remote registry or Workshop**: archives are files you hand around.

`install-mod` only ever writes `mods/<id>` or `mods/<id>.py` and the ledger `mods/.hlmod-installed.json`. In order:

1. **Safe staging.** The archive is extracted into a temporary directory inside `mods/` (so the final step is a
   same-filesystem rename). Absolute paths, `..`, backslashes, drive letters, symbolic links, encrypted or duplicate
   members, members the manifest does not list, and files outside `<id>/` or `<id>.py` are all refused; sizes are
   enforced while streaming (a lying header cannot write more than the manifest allows) and a 4 GiB total is refused.
2. **Manifest check.** The manifest is validated (id, version and dependency grammar, file entries) and every file's
   sha256 must match.
3. **Overwrite policy.** An installed mod with the same id is replaced only if it is the same version we installed, or
   with `--force`. A mod you placed by hand (not in the ledger) or one whose id is defined in a differently named
   file is never silently overwritten (the latter never, even with `--force`: remove or rename it yourself).
4. **Requirements.** The new mod is dropped into the set of installed mods and the runtime's own resolver
   (`mod_sorter.resolve`) runs on the result, so you get the loader's exact verdicts. If the new mod, or any installed
   mod, would be skipped because of it, nothing is installed and the error is the loader's report:

   ```
   error: cannot install 'needy' 1.0.0; with it installed:
   1 mod(s) skipped because their requirements are not met:
     mod 'needy' 1.0.0 (needy):
       - needs absent>=1 which is not installed
       - needs dcmod>=0.5 but dcmod 0.2.0 is installed; update dcmod
   ```

   That covers missing dependencies, version conflicts, cycles and an upgrade that breaks a dependent
   (`needs lib<2 but lib 2.0.0 is installed`). Optional dependencies only produce a note. The SDK does not know an
   install's hlmod version (the registry records a commit): pass `--hlmod-version 0.0.1a` to check an `hlmod>=...`
   requirement, otherwise it prints a note that the constraint was not checked.
5. **Atomic swap.** An existing version is moved aside, the staged mod is renamed into place and the ledger is written
   (atomically, via a temporary file); any failure rolls the old files back. A failed install leaves no partial files
   and no temporary directories.

`list-mods` prints every mod in `mods/`, marking which ones hlmod-sdk installed (from the ledger). `remove-mod` removes only
mods recorded in the ledger (it will not touch `dcmod`, `modcore` or anything you put there by hand), refuses while an
installed mod requires it unless `--force`, and never follows a ledger path that is not exactly `<id>` or `<id>.py`.

The ledger, `mods/.hlmod-installed.json` (schema version 1):

```json
{
  "schema_version": 1,
  "mods": {
    "my_sword": {
      "version": "0.1.0", "path": "my_sword", "kind": "package",
      "installed_at": "2026-09-10T18:04:22+00:00", "source": "my_sword-0.1.0.hlmod.zip",
      "dependencies": ["dcmod>=0.2", "heaps>=0.3"],
      "files": {"my_sword/__init__.py": "<sha256>"}, "manifest_sha256": "<sha256>"
    }
  }
}
```

A corrupt ledger is reported and left alone, never overwritten.

## `hlmod-sdk find` and `hlmod-sdk show`

The first step of every mod is "which function, class or string do I hook, and what is its exact name?". `find`
answers that from the game's bytecode, without decompiling anything by hand:

```sh
hlmod-sdk find <query> [--game INSTALL|DIR] [--bytecode FILE] [--kind function|type|string|field|all]
                       [--limit N] [--regex | --exact] [--json] [--show]
hlmod-sdk show <hook-string | f@123 | 123> [--game ...] [--timeout SECONDS]
```

`--game` takes a registered install (index, path or substring, see `hlmod-sdk list`) or any game directory, and
defaults to the only registered install. The bytecode searched is the *original* `hlboot.dat` (or the single `*.hl`/`*.dat`
in the directory); `--bytecode` names a file directly. The patched copy under `hlmod_cache/bytecode/` is refused: names in
it differ from what the game ships.

**Matching.** The default is a case-insensitive substring match. `*`/`?` turn the query into a glob (`Hero.*update`),
`--regex` takes a regular expression, `--exact` wants the whole name or its trailing dotted segments (`Hero.update`
matches `en.Hero.update`, not `en.SuperHero.update`). Hits are ranked: exact name, then a whole trailing segment
(`update` for `en.Hero.update`), a whole inner segment (`Hero`), a segment prefix (`updateAll`), a camelCase word boundary
(`preUpdate`), and finally a plain substring. Within a tier the same-case match wins, then, for functions, the class
nearest the root of its hierarchy and the most-called function, so for a short name like `update` the classes that declare a
method rank above their deep overrides. `Class.member` also finds members the class *inherits* without overriding and
says which ancestor declares them, which is the name you have to hook. With no match you get a "did you mean" list.
`--limit` caps hits per kind (default 10).

**What a hit tells you**

- *functions*: the exact hook string, as `@hook("...")` and `hlmod.findex_for_name` resolve it (`pkg.Class.method`;
  statics live on the companion, `pkg.$Class.method`; constructors are `pkg.$Class.__constructor__`), the findex, the
  signature with parameter names from the debug info (`(this: en.Hero, v: Int) -> Void`), source file and line, whether it
  is static, whether it has by-reference parameters (such a hook needs `allow_refs=True`) or shares its name with
  another function (then it prints a findex hook), the stub import (`from stubs.en import Hero`), a paste-ready hook
  callback, a Python call, and caller/callee counts. Functions the compiler never gave a name (closures) have no hook string;
  `show f@123` still works on them. Natives list `hlmod.native_findex("lib", "name")`.
- *types*: kind (class, static companion, struct, enum, abstract, virtual), super chain, own field/method/static counts,
  allocation sites, companion type, enum constructors, stub import and `type_index`.
- *strings*: the string and every function that uses it. A string literal is usually not loaded in place: the compiler
  puts it in a constant-table global and functions read that global, so a plain "who loads string #N" finds nothing.
  The index follows constant global to its readers and labels the use `const g@8984` (or `load` for a direct load, `dynget`/`dynset` for
  dynamic field names).
- *fields*: every class that declares a field of that name, with its type and how often it is read and written.

**The index.** Parsing a 17 MB bytecode with crashlink takes seconds and about 2 GB of RAM, so the first query for a given
`hlboot.dat` builds a compact SQLite index once (progress lines go to stderr) and every later query reads only that
file. It lives at `~/.cache/hlmod-sdk/<sha256 of the bytecode>.db` (`$XDG_CACHE_HOME`, `%LOCALAPPDATA%\hlmod-sdk\cache` on
Windows, `$HLMOD_SDK_CACHE` overrides), is keyed by the hash of the file and is rebuilt (and the stale one deleted)
automatically when the game updates. `--rebuild-index` forces it.

crashlink is only needed for building the index and for `show`. It is found in this order: `$HLMOD_CRASHLINK` (the
directory that contains the `crashlink` package), `<install>/mods/_vendor` of the selected or any registered install,
the repository's `vendor/crashlink`, an installed `crashlink` package. If none exists, `find` prints these options and
keeps working for already indexed bytecode.

On the Dead Cells install (first call, cold cache: 10.4 s to build, about 2 GB peak; later calls: 0.2 s):

```text
$ hlmod-sdk find Delayer.addF --kind function
function  libs.Delayer.addF  f@1480
    (this: libs.Delayer, id: String, cb: () -> Void, frames: Float) -> Void
    libs/Delayer.hx:99 | instance method | hookable
    hook   @hook("libs.Delayer.addF")
           def on_addF(context, this, id, cb, frames): return context.call_next(this, id, cb, frames)
    stub   from stubs.libs import Delayer
    call   delayer.addF(id, cb, frames)
    calls  16 callers, 5 callees
```

`en.Hero.update` does not exist in this game (`Entity` splits it into `preUpdate`, `postUpdate` and `fixedUpdate`), so asking
for it shows what the zero-hit help is for:

```text
$ hlmod-sdk find en.Hero.update --exact
No matches for 'en.Hero.update'. Did you mean: en.Hero.preUpdate, Power.update, en.Hero.postUpdate, en.Hero.fixedUpdate, Boot.update?
$ hlmod-sdk find Hero.preUpdate --kind function --limit 1
function  en.Hero.preUpdate  f@2137
    (this: en.Hero) -> Void
    en/Hero.hx:4385 | instance method | hookable
    hook   @hook("en.Hero.preUpdate")
           def on_preUpdate(context, this): return context.call_next(this)
    stub   from stubs.en import Hero
    call   hero.preUpdate()
    calls  1 callers, 56 callees
```

A string, and where it is used through the constant table (the weapon id `NunchuckPan`, class `tool.weap.NunchuckPan`):

```text
$ hlmod-sdk find NunchuckPan --kind string --limit 1
string  'NunchuckPan'  s@26182, constant global g@8984
    used by 3 functions
    en.mob.NunchuckPitcher.dropLoot (f@15051)  [const g@8984 x5]
    tool.$Weapon.create (f@4902)  [load]
    level.struct.PrisonStart.canGenerateThisLoreRoom (f@32137)  [const g@8984]
$ hlmod-sdk find NunchuckPan --kind type --limit 1
type  tool.weap.NunchuckPan  t@21706  [class]
    extends tool.Weapon
    3 fields, 8 methods, 1 statics, 1 allocation sites
    static companion tool.weap.$NunchuckPan t@3929
    stub   from stubs.tool.weap import NunchuckPan
```

A field, with the classes that own it:

```text
$ hlmod-sdk find dx --exact --kind field
field  dx  in 18 classes, 1014 reads, 2133 writes
    Entity (t@171) slot 30: Float  reads 673, writes 466
    libs.heaps.HParticle (t@372) slot 3: Float  reads 158, writes 865
    h2d.Tile (t@196) slot 5: Int  reads 68, writes 701
    ...
```

`--json` prints the same information as one JSON document (every hit carries all the fields above, unabridged). `show`
takes a hook string (or a unique suffix such as `Delayer.addF`, `f@1480`, or `1480`), prints the hit, the callers and
callees, and the decompiled pseudo-Haxe; `find --show` does the same for the best function or class hit:

```text
$ hlmod-sdk show libs.Delayer.addF
...
callers: 16  (tool.weap.NunchuckPan.onExecute (f@35579) x9, pr.Level.attachSpecialEquipments (f@2400) x4, ...)
callees: 5  (hl.types.ArrayObj.push (f@52), libs.Delayer.cmp (f@1477), ...)

--- pseudo-Haxe for libs.Delayer.addF (crashlink decompiler; output can be incomplete) ---
class libs.Delayer {
    public function addF(id: String, cb: (Void -> Void), frames: Float): Void {
        var var11: ((Dynamic, Dynamic) -> Int);
        this.delays.push(new libs.Delayer.Task(id, this.now + frames, cb));
        ...
        haxe.ds.ArraySort.sort(var9, var11);
    }
}
```

Decompiling re-parses the bytecode and crashlink builds its inlining caches the first time, which takes tens of seconds
on a game this size (about 40 s here); the run stops with a message after `--timeout` seconds (default 120). The decompiler
is documented as incomplete: when it fails, `show` says so and the opcodes are still available from crashlink itself.

## The install registry

Every successful install - CLI or GUI - is recorded in one per-user JSON file, keyed by the install's resolved
absolute path, at the platform-conventional config location:

- Linux (and anything else): `$XDG_CONFIG_HOME/hlmod/installs.json`, falling back to `~/.config/hlmod/installs.json`
- macOS: `~/Library/Application Support/hlmod/installs.json`
- Windows: `%APPDATA%\hlmod\installs.json`, falling back to `~/AppData/Roaming/hlmod/installs.json`

The shape (schema version 1) is about as plain as JSON gets:

```json
{
  "schema_version": 1,
  "installs": {
    "/home/user/games/deadcells": {
      "mods_dir": "/home/user/games/deadcells/mods",
      "version": "a1b2c3d4e5f6...",
      "build_type": "Linux-gcc-Release",
      "installed_at": "2026-09-10T18:04:22+00:00"
    }
  }
}
```

Writes are atomic (`installs.json.tmp` written first, then `os.replace`d over the real file), and a missing or
corrupt registry file is treated the same as an empty one rather than raising - `hlmod-sdk list` on a fresh machine
just tells you nothing's registered instead of crashing.

The reason this file matters more than its size suggests: `hlmod_sdk.installer.install()` is the *only* function
that writes to it, and both the GUI installer and `hlmod-sdk install` call that same function. Install a game through
the GUI, and it shows up in `hlmod-sdk list` and is selectable by `hlmod-sdk new --install ...` immediately - no
separate "import" step, no keeping two lists in sync, because there was only ever one list.

## See also

- [External mods](./external-mods.md) - developing a mod outside the game's `mods/` directory, and shipping it.
- [Installation](./installation.md) - the graphical and manual installation paths that `hlmod-sdk install` automates over.
- [Editor support](./editor-support.md) - what the generated `pyrightconfig.json` actually gets you once proxy
  `.pyi` stubs exist for a mod's target types.
