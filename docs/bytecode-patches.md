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

**Fix.** `mods/dcmod/patches/delayer-addf.hlpatch` keeps the push and replaces the
sort with a native insertion. The queue is already sorted, so the resulting order
is exactly what the stable sort produced (checked over 878 mixed inserts); those
inserts took 2.6 ms against 143.9 ms, and the combo is smooth in play. A Python
hook doing the same insertion was only about 3x faster, because interpreter
overhead per call approaches the cost it removes.

`addMs` and `addS` carry their own inlined copy of the same push-and-sort, so
dcmod patches all three (`delayer-addf`, `delayer-addms`, `delayer-adds`); the
latter two produce the same order as the originals and run about 30x faster
(about 80 ms to 3 ms for 760 mixed inserts). dcmod ships them unconditionally.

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

## Conflicts

Two patches that rewrite the same function never get silently merged or ordered.
Both are skipped with a message naming each mod, unless you resolve it:

- a patch can say `supersedes: [other.id]`, or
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
| target function missing / `expect` mismatch / name unresolved / bad hlasm | the patch is skipped, a banner lists why (stderr); a `required` patch refuses to launch |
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
python3 tools/hlpatch.py check hlboot.dat                 # dry run: resolve + apply, write nothing
python3 tools/hlpatch.py apply hlboot.dat -o patched.dat  # a patched copy, for other loaders
python3 tools/hlpatch.py fingerprint hlboot.dat <function> [--show]
python3 tools/hlpatch.py reset                            # clear the crash-loop guard
```

From a mod, `modcore._patches.report()` says what happened this launch and
`modcore._patches.applied("my.patch.id")` is a quick check.

## Where crashlink comes from

crashlink is a git submodule at `vendor/crashlink` (tracking `main`). Installs
get a copy (without its GUI) in `mods/_vendor/crashlink`; the patcher also honours
`HLMOD_CRASHLINK=<dir containing the crashlink package>`.

## Not (yet) possible

Patches replace whole functions. Inserting or rewriting a few ops inside a
function, matching instruction patterns, adding new functions, and applying
patches to bytecode already in memory (instead of a patched copy) are natural
extensions; see the [roadmap](./roadmap.md).
