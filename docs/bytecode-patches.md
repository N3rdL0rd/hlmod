---
sidebar_position: 19.7
---

# Bytecode patches

A hook runs Python for every call; a bytecode patch replaces the game's own
function with native code before the game starts. Use one when the problem is
inside the game and a hook would cost more than it saves.

Mods ship patches as `.hlpatch` files in `<mod>/patches/`. At launch, before
the bytecode is JIT-compiled, hlmod applies every enabled mod's patches to a
copy of `hlboot.dat` with [crashlink](https://github.com/N3rdL0rd/crashlink)
and runs the game from the copy. The original file is never touched, and hlmod
keeps reporting the **original** hash for game detection.

## Case study: the Panchaku lag spike (Dead Cells)

**Symptom.** A hitch at the end of the Panchaku combo, worse on slower machines.

**Finding it.** A frame-time probe (a mod hooking `Boot.update` plus the
weapon's `onExecute`) showed the hitch was not disk loading and not damage code:
only strikes 7 and 8 of the ten-strike combo were slow (15-30 ms against about 1 ms),
and all of that time was inside `libs.Delayer.addF`, called 300-450 times in one
strike.

**Cause.** Those strikes schedule six delayed area checks for *every* opponent on
the team (no range limit). `addF` pushed each new task and then re-sorted the
entire pending queue with a closure-compared merge sort, so every one of those
hundreds of adds paid for a full sort.

**Fix.** the `addF` section of `mods/dcmod/patches/delayer.hlpatch` keeps the push and replaces the
sort with a native insertion. The queue is already sorted, so the resulting order
is exactly what the stable sort produced (checked over 878 mixed inserts); those
inserts took 2.6 ms against 143.9 ms, and the combo is smooth in play. A Python
hook doing the same insertion was only about 3x faster, because interpreter
overhead per call approaches the cost it removes.

`addMs` and `addS` carry their own inlined copy of the same push-and-sort, so
dcmod patches all three from one multi-section file, `dcmod.delayer` (sections
`addF`, `addMs`, `addS`; see [several functions](#several-functions-in-one-file)); the
latter two produce the same order as the originals and run about 30x faster
(about 80 ms to 3 ms for 760 mixed inserts). dcmod ships them unconditionally, and all
three apply or none does. The file replaces three single-function patches
(`dcmod.delayer-addf`, `-addms`, `-adds`): their ids still name the sections, see
[migration](#migrating-single-function-files).

## The `.hlpatch` format

```
id:         dcmod.delayer-addf
target:     libs.Delayer.addF                  # a function, by NAME
expect:     sha1:cebcaac8109217ecff12e5727e3fc0df354bb249
requires:   optional                           # optional (default) | required
supersedes: [other.patch.id]                   # optional
note:       what and why                       # optional
---
.regs+ @prim(array) @prim(i32) @type(libs._Delayer.Task)
.ops
    GetThis reg5, 0
    Call2 reg4, @fn(hl.types.ArrayObj.push), reg5, reg6
    ...
    Ret reg8
```

The header is `key: value` lines (a trailing `# comment` is ignored); a `---`
line starts the body, which is hlasm (crashlink's text assembly) from `.regs`
onward. Everything that can be inferred is:

- the `.f@N` and `.type` header lines come from the original function;
- `.regs+ ...` **appends** registers to the original ones (so you only name the
  new ones, not the unnamed function types the compiler made);
- without `.assigns` the original argument names are kept, without `.regs`
  the original registers are kept;
- ops without a `@file:line` debug position get the original function's.

### Names, not indices

Indices (`f@1480`, `t@19660`) change with every build. A patch refers to things
by name, resolved against the bytecode being patched:

| Reference | Resolves to |
|---|---|
| `@fn(libs._Delayer.$Task.__constructor__)` | a bytecode function |
| `@native(std, value_to_string)` | a native (`lib`, `name`) |
| `@type(libs._Delayer.Task)` | a named class/enum/abstract |
| `@prim(i32)` | `void u8 u16 i32 i64 f32 f64 bool bytes dyn array type` |

An unknown name fails loudly with close matches ("did you mean ...?").

### `expect`: refuse to patch what you did not write against

`expect` is a fingerprint of the *original* function: its hlasm with every index
replaced by the name it points at and debug positions removed, so it is stable
across builds for an unchanged function and changes when the game changes it.
If it differs the patch is **not applied** and the message says so. Get the
value, and the function as hlasm to start from, with:

```sh
python3 tools/hlpatch.py fingerprint hlboot.dat libs.Delayer.addF --show
```

## Several functions in one file

A fix that touches several functions (like the Delayer fix) is one file with a
**file-level header** and one **section** per function. A section opens with a
`=== target: pkg.Class.method` line, continues with its own header keys, a `---`
line and its body (which ends at the next `===` line or the end of the file):

```
# comments before the first key belong to the file
id:         dcmod.delayer                 # the patch id of the FILE
note:       why                           # default for every section
requires:   optional                      # default for every section
supersedes: [old.patch.id]                # the whole file supersedes these
priority:   0                             # default for edit sections
atomic:     true                          # default for multi-section files

=== target: libs.Delayer.addF
name:       addF                          # optional alias, see below
aka:        [dcmod.delayer-addf]          # optional former ids that still name this section
expect:     sha1:cebcaac8109217ecff12e5727e3fc0df354bb249
---
.regs+ @prim(array) @type(libs._Delayer.Task)
.ops
    ...

=== target: libs.Delayer.addS
mode:       edit                          # sections can be edit patches
requires:   required                      # overrides the file's value for this section
expect-ops: [sha1:...]
---
match: Int $r, 10
replace operand 1 with 100
```

| Where | Keys |
|---|---|
| file header (before the first `===`) | `id` (required), `note`, `requires`, `supersedes`, `priority`, `atomic` |
| section header | `target` (required), `mode`, `expect`, `expect-ops`, `priority`, `requires`, `note`, `name`, `aka` |

A file with no `===` line is the original single-target form, unchanged (same id,
messages and cache key). A `===` line at the start of a body line is always a new
section, so a section body cannot contain one (hlasm and edit steps never do).
`priority:` at file level is only the default for `mode: edit` sections.

**Identity.** The file id is the patch id. A section is `<id>#<n>` (1-based, in file
order) in reports, and can also be addressed as `<id>#<name>` (its `name:`),
`<id>:<target>`, or by any `aka:` id; the bare `<id>` means every section. These names
work in `supersedes:` (`supersedes: [other.id]` supersedes all sections of that file,
`other.id#2` or `other.id:pkg.Class.method` one of them), in `hlmod.toml`
`disable` and `prefer` values, and in `modcore._patches.applied(...)` (the bare id is
true when every section applied).

**Atomic groups.** `atomic: true` is the default for multi-section files; it means the
file is one fix:

| Situation | `atomic: true` | `atomic: false` |
|---|---|---|
| a section's target is missing, its `expect`/`expect-ops` does not match, a pattern does not match, hlasm is bad | **no section applies**; one entry in the banner/`check` explains every failing section and lists the sections skipped because of it | only that section is skipped, the rest apply (like separate files) |
| a whole-function section conflicts with another patch on the function | the conflict is reported for that section (and for the other patch); the file applies nothing | only that section (and the other patch) is skipped |
| edit sections overlap another patch's regions | same: file rejected | only the overlapping patches |
| `[patches] disable` / `prefer` / `supersedes:` removes one section | that is a deliberate choice: the remaining sections still apply | same |
| `requires: required` (file or a section) and anything above fails | launch refused, naming the whole file's problems | launch refused if a failing section is required |

`requires:` only decides whether a failure stops the launch; inside an atomic file
EVERY section must succeed whatever its own `requires:`. A section that applied but
was rolled back is reported as `skipped`.

**Cache and quarantine.** The patched-bytecode cache key covers the whole text of every
file (so editing any section invalidates it), and the crash-loop quarantine unit is
the file: a quarantine disables the file, all sections, at once.

## Migrating single-function files

To combine existing files: `python3 tools/hlpatch.py merge a.hlpatch b.hlpatch c.hlpatch
--id my.fix -o my.fix.hlpatch`. Each old id becomes the section's `aka:` and the last
component of its target becomes its `name:`, so `[patches]` settings and `supersedes:`
that use the old ids still work (`disable = ["dcmod.delayer-addf"]` now disables
just the `addF` section). `convert-split` goes the other way and gives back the
original ids. Delete the old files after merging, or both define the same function
and conflict.

dcmod's `delayer-addf`/`-addms`/`-adds` became `dcmod.delayer`:

| Old name (still accepted) | New names |
|---|---|
| `dcmod.delayer-addf` | `dcmod.delayer#1`, `dcmod.delayer#addF`, `dcmod.delayer:libs.Delayer.addF` |
| `dcmod.delayer-addms` | `dcmod.delayer#2`, `dcmod.delayer#addMs`, `dcmod.delayer:libs.Delayer.addMs` |
| `dcmod.delayer-adds` | `dcmod.delayer#3`, `dcmod.delayer#addS`, `dcmod.delayer:libs.Delayer.addS` |

`dcmod.delayer` as a whole disables or supersedes all three. The patched function bodies
are byte-identical to what the three old files produced. One difference: the group
is atomic now, so if a game update changes one of the three functions, none of them is
patched (before, the other two stayed patched).

## Op-level patches: `mode: edit`

Replacing a whole function is heavy for a small fix, and brittle: `expect:` pins
the entire original, so a game update that changes any op of the function turns the
patch off. An **edit patch** states only what it changes. Its body is a list of
steps applied in order to the function's existing ops (the same hlasm text
`tools/hlpatch.py dump` prints), and its fingerprint covers only the ops its
steps matched.

```
id:         my_mod.longer-darkness
target:     en.Hero.get_darknessCounterMax
mode:       edit
expect-ops: [sha1:14ae28355fc5e42445871b83c97fc9bbb2301260]   # optional pin, see below
priority:   0                                                 # optional, see "Several edit patches"
---
match: Float $r, 30.0
replace operand 1 with 60.0
```

Everything from the replace format carries over: `id`, `target`, `requires`,
`supersedes`, `note`, `expect:` (a whole-function pin still works), names instead
of indices (`@fn()`, `@type()`, `@prim()`, `@native()`, `@global(pkg.Class)` for a
class's static data), and the failure behaviour. New in edit bodies is `@reg(name)`:
a register by the source name in the function's debug info (`tools/hlpatch.py dump`
lists them; `this` is `reg0` in methods).

### Steps

A step is one unindented line; indented lines under it are its pattern or body.
Blank lines and `# comments` are ignored.

| Step | Effect |
|---|---|
| `match [SEL]: <op>` + an action | find an op and act on it |
| `match [SEL]:` + indented ops + an action | find a *window* of consecutive ops |
| `replace:` + ops | replace the matched ops with these |
| `delete` | remove the matched ops |
| `insert before:` / `insert after:` + ops | add ops before the first / after the last matched op |
| `replace operand [K.]N with VALUE` | change operand N (0-based, in the op's text order) of op K of the window (default 0): an `Int`/`Float`/`String` constant, a global, a register, a function |
| `insert at entry:` + ops | run these ops once when the function starts (a loop back to the first op skips them) |
| `insert before every <op>:` / `insert after every <op>:` + ops | the same for every op matching the pattern, e.g. `insert before every Ret $v:` |
| `retarget call [SEL] @fn(a) -> @fn(b)` | point calls (any op that names function `a`) at `b` |
| `skip call [SEL] @fn(a) [result V]` | drop a call and put a constant in its result register: `0` / `0.0` / `false` / `null` by the register's type, or `V`; a void call is simply removed |
| `reg $name @prim(i32)` | allocate a new register (appended to `.regs`); use it as `$name` |

**Selectors** (`SEL`, default `one`): `one` requires exactly one match and
otherwise errors with how many there were; `first`, `last`, `nth K` (1-based) pick
one; `all` takes every (non-overlapping) match and needs at least one.

**Op patterns** read like hlasm: `Opcode operand, operand`. `_` matches any one
operand; a trailing `*` any remaining operands; `Call*` globs the opcode; a pattern
with no operands (`Ret`) matches any. `$name` *captures* an operand: the first use
binds it, a later use in the same match must be the same operand, and in the ops
you insert `$name` stands for what it captured (`insert before every Ret $v:` can
use `$v`). Constants compare by value, not pool index (`5`, `0x5`).

**Inserted ops** are plain hlasm. Registers you need come from `reg $name TYPE`;
`.label name` inside a body defines a label that is renamed so each insertion gets
its own, and jumps in the body may target those or any existing label of the
function (`Lnn`, as `dump` shows). Inserted ops inherit the debug position of the
op they sit next to.

**Jumps stay consistent.** Jumps are kept as labels while editing, so inserting or
deleting never shifts a target. A jump to an op you insert *before* now runs the
inserted ops first (so code before every `Ret` covers every path); a jump to the op
after an `insert after` skips them; a jump to a deleted or replaced op goes to
what replaces it (or follows it). A jump into the *middle* of a matched window is
refused (match fewer ops). `.assigns` positions follow their ops.

### `expect-ops`: fingerprint only what the patch depends on

`expect-ops: [sha1:..., sha1:...]` holds one hash per step that matches ops
(`match`, `insert ... every`, `retarget call`, `skip call`; `insert at entry` and
`reg` have none), in order. Each hash covers the ops that step matched (names
instead of indices, jump targets as relative offsets, debug positions ignored), so:

- an unrelated change elsewhere in the function does **not** invalidate the patch;
- a change to a matched op does, even where the pattern uses wildcards: the patch is
  skipped with `matched region changed: this step matched ..., hash X but expect-ops #N pins Y`;
- a pattern that no longer matches anything fails with `pattern ... not found` and the
  three closest ops of the function; one that matches too often with
  `matched N times but the selector is one`.

`tools/hlpatch.py check` prints the line to add for every edit patch lacking it.

### Several edit patches on one function

Whole-function patches still conflict with *anything* on the same function. Edit
patches from different mods may share a function, provided their regions do not
overlap. Each patch is first matched alone against the original function; then,
for every pair, the ops each one matched or wrote are compared:

- both **write** (replace / delete / replace operand / retarget / skip) the same op, or one
  writes an op the other matched (a window, or the anchor of an insertion): **conflict**,
  both patches are skipped and the message names the op and both patches;
- two patches that only **insert** at the same op, or only read the same context, do not conflict.
  They apply in `(priority, id)` order (lower `priority` first, default 0): later insertions
  end up closer to the original op.

The surviving patches are applied one after another in that order, each checked by
crashlink before the next, so the result is deterministic and a bad patch never
takes the others down. `supersedes`, `[patches] prefer` and `disable` work as
before.

### Worked examples (Dead Cells)

All three were verified with `tools/hlpatch.py check` against the Steam
`hlboot.dat`; start any of them with `tools/hlpatch.py dump hlboot.dat <function>`.

**1. Change a constant.** `en.Hero.get_darknessCounterMax` computes `12 * 30.0`:

```
 0  Int reg2, 12
 1  ToSFloat reg1, reg2
 2  Float reg3, 30.0
 3  Mul reg1, reg1, reg3
 4  Ret reg1
```

```
id:         examples.longer-darkness
target:     en.Hero.get_darknessCounterMax
mode:       edit
expect-ops: [sha1:14ae28355fc5e42445871b83c97fc9bbb2301260]
---
match: Float $r, 30.0
replace operand 1 with 60.0
```

`check` shows the whole change: `-  Float reg3, 30.0` / `+  Float reg3, 60.0`.

**2. Skip a call.** `Boot.cancelSlowMo` ends with `Call2 reg2, @fn(libs.Delayer.cancelById), reg3, reg4`
(the result register is void). Removing it:

```
id:         examples.no-slowmo-cancel
target:     Boot.cancelSlowMo
mode:       edit
expect-ops: [sha1:d61626652b81472d70958120d358e9da421f29a6]
---
skip call @fn(libs.Delayer.cancelById)
```

With a result: `skip call @fn(tool.Inventory.hasItem) result true` in
`en.Hero.getInfectionTickLimitS` makes that item check always pass (the `bool` result
register gets `Bool reg1, true`).

**3. Insert a call before every return.** `en.Hero.getInfectionTickLimitS` has two
`Ret`s (it returns from inside a branch and at the end):

```
id:         examples.hud-on-return
target:     en.Hero.getInfectionTickLimitS
mode:       edit
expect-ops: [sha1:92e2e3dbae7037e9ca135e0ae65c61ab33ee9908]
---
reg $unused @prim(void)
insert before every Ret:
    Call1 $unused, @fn(en.Hero.refreshInfectionHud), reg0
```

`check` shows the call added in front of both returns (`reg0` is `this`; the new
register `reg12` is appended to `.regs`).

## Conflicts

Two patches that rewrite the same function never get silently merged or ordered
(except edit patches with disjoint regions, above).
Both are skipped with a message naming each mod, unless you resolve it:

- a patch can say `supersedes: [other.id]` (for sections of multi-section files, see
  [the names](#several-functions-in-one-file)), or
- the player/modder decides in `hlmod.toml`:

```toml
[patches]
prefer  = { "libs.Delayer.addF" = "my_mod.delayer" }   # winner for a function
disable = ["some.patch.id"]                            # never apply this one
```

A conflict involving a `requires: required` patch stops the launch.

## Failures are loud

| Situation | Result |
|---|---|
| (multi-section, `atomic`) any section fails | the whole file is skipped; one banner entry names every failing section |
| target function missing / `expect` or `expect-ops` mismatch / pattern not found or ambiguous / name unresolved / bad hlasm / edit regions overlapping another patch | the patch is skipped, a banner lists why (stderr); a `required` patch refuses to launch |
| malformed `.hlpatch` file | reported, ignored; the rest still apply |
| patched bytecode fails validation | the game runs unpatched, loudly |
| anything unexpected in the patcher | the game runs unpatched, with the traceback |
| patched launch keeps failing before mods finish loading | after 2 unconfirmed launches the patch set is **quarantined** and the game runs unpatched, with instructions (`python3 tools/hlpatch.py reset`) |

`HLMOD_NO_PATCHES=1` skips patching for one run.

## Cost and cache

The first launch with a given (game build, patch set, crashlink version) parses
and re-serialises the bytecode (about 16 s for Dead Cells, announced on the
console). The result is cached in `hlmod_cache/bytecode/` (`HLMOD_CACHE_DIR`
moves it), so every later launch just loads the patched copy.

## Tooling

```sh
python3 tools/hlpatch.py check hlboot.dat                 # dry run: resolve + apply, write nothing;
                                                          # edit patches print a unified diff of ops
                                                          # and the expect-ops line to pin them
python3 tools/hlpatch.py apply hlboot.dat -o patched.dat  # a patched copy, for other loaders
python3 tools/hlpatch.py fingerprint hlboot.dat <function> [--show]
python3 tools/hlpatch.py fingerprint hlboot.dat <function> --emit   # a ready-to-paste `=== target:` section
python3 tools/hlpatch.py dump hlboot.dat <function>       # ops with indices, labels and names
python3 tools/hlpatch.py dump hlboot.dat my.hlpatch       # (fingerprint too) every section's target
python3 tools/hlpatch.py merge a.hlpatch b.hlpatch --id my.fix -o my.fix.hlpatch [--no-atomic]
python3 tools/hlpatch.py convert-split my.fix.hlpatch [-o dir]   # back to single-target files
python3 tools/hlpatch.py reset                            # clear the crash-loop guard
```

`check --patch file.hlpatch` adds a patch that is not in any mod directory. For multi-section files
`check` prints one status line per section (`applied  my.fix#1 (name)  target`), each edit
section's diff, and a `file my.fix: atomic, 3 section(s): all ok` summary (or the one failure report).

From a mod, `modcore._patches.report()` says what happened this launch and
`modcore._patches.applied("my.patch.id")` is a quick check.

## Where crashlink comes from

crashlink is a git submodule at `vendor/crashlink` (tracking `main`). Installs
get a copy (without its GUI) in `mods/_vendor/crashlink`; the patcher also honours
`HLMOD_CRASHLINK=<dir containing the crashlink package>`.

## Not (yet) possible

Adding new functions and applying patches
to bytecode already in memory (instead of a patched copy) are natural extensions; see
the [roadmap](./roadmap.md).
