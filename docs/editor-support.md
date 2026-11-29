---
sidebar_position: 14
---

# Editor support

Generated proxies ship with `.pyi` interfaces, so a type checker infers
`BridgeBase(1)` as `BridgeBase`, checks constructor and method arguments, field
types, overrides, hook signatures and event payloads in Pyright or Pylance. No
game process or manual stub-generation step is needed.

## Generating the SDK

`hl --generate-stubs game.hl` writes the whole Python SDK - `hlobj.py`,
`hlvalues.py`, `modcore/`, and the per-class `stubs/` tree - without running
the game. The normal `hl game.hl` startup does the same before the game boots.
Proxies under `mods/stubs/` are generated for one specific bytecode file and are
not portable between applications, even two builds of the same game.

Generation is cached. If the bytecode, the Haxe doc comments and
`typing_overlays.json` are unchanged and every generated file is still present,
you get `[hlmod] Python proxy signature matches; skipping generation.` and
nothing is rewritten. Otherwise the stubs regenerate. Only files hlmod
generated are ever deleted, never anything else in `mods/`.

## Pointing your editor at it

Pyright (and therefore Pylance) needs `extraPaths` in `pyrightconfig.json` to
find `stubs`, `modcore`, `hlobj` and `hlmod`. If you scaffolded your mod with
`hlmod-sdk new` (see [hlmod-sdk](./hlmod-sdk.md)), this is already done: the
config points `extraPaths` at the install's `mods/` directory, so you do not
need to copy anything into the game's `mods/`:

```json
{
  "include": ["my_mod.py"],
  "extraPaths": ["/path/to/game/mods"],
  "pythonVersion": "3.12",
  "typeCheckingMode": "standard"
}
```

If you write a mod directly inside the install's `mods/` folder, use a relative
path instead: `"extraPaths": ["mods"]`. Once `extraPaths` resolves,
`from stubs import BridgeBase`, `from modcore import hook, register_hook,
Event, HookContext` and `import hlmod` resolve with full type information.

## What a `.pyi` contains

Every generated class has a `.py` module that forwards calls into the native VM
and a `.pyi` companion that type checkers read. The `.pyi` keeps only
declarations. Things you may notice in a generated interface:

- **Parameters are positional-only.** HL calls are positional and generated
  parameter names are often synthesized (`arg0`, `arg1`, ...), so every
  parameter in a `.pyi` signature is positional-only. You can name your hook
  handler's parameters whatever you want.
- **Dynamically-reassignable fields become `Callable`-typed attributes**, not
  methods. A field that holds a function value (like `changeable` in
  [Python subclasses](./subclassing.md)) is exposed as an annotated attribute of
  type `Callable[[...], ...]`, since you can read and reassign it.
- **Types with no native constructor reject every call.** At runtime `__init__`
  raises `TypeError`; in the `.pyi` the parameter is typed `Never`, so the call
  is a type error at edit time.
- **Static companions show up as `STATIC: ClassVar[...]`.** Haxe static
  fields and static methods live on a paired native type; the generator
  models that pairing by exposing a `STATIC` class variable typed as the
  companion class, plus copies of purely-static members with
  `@staticmethod`, so both `BridgeBase.twice(2)` and `BridgeBase.STATIC.twice(2)`
  type-check.
- **Nothing is guaranteed non-null unless the bytecode says so.** Bytes,
  arrays, refs, objects, virtuals, enums, dynamic objects, structs and
  `Callable`-typed fields and returns get a trailing `| None`. Haxe's `Null<T>`
  is unwrapped the same way, producing `T | None`.
- **Types are written with their real names.** A parameter that takes an
  `InventItem` is annotated `InventItem | None`, not an opaque alias. Only when
  two referenced classes would share a name (`pr.Level` and `Level`) or a class
  name equals a member of the class being declared, the dependency is spelled
  with its package prefix (`pr_Level`).
- **Anonymous structures are named after their fields.** An HL virtual such as
  `{ x: Int, y: Int }` has no Haxe class name, so it becomes a class
  `stubs.hl.virtuals.Anon_x_y_<hash>`: the first (at most four) field names,
  plus a six-hex-digit hash of the field names and types. The name depends only
  on the structure, never on HL type indexes, so it stays the same across
  builds of the same game as long as the shape is unchanged. The class lists
  every field and its docstring shows the whole shape (`Anonymous structure {
  x: int, y: int }`). Two structurally identical but distinct HL types share a
  stem; the second gets an `_<index>` suffix.
- **Optional primitives are typed by what the callee accepts.** A by-reference
  `hl.Ref<T>` parameter is `HlRef[T] | None`. A parameter declared with a default
  (`x:Int = 5`) is `int | HlRef[int] | None`, so plain Python values are
  advertised only where they are accepted. `Dynamic` parameters (callbacks
  included) stay `Any`.
- **Array element types are not recoverable.** HL arrays carry no static
  element type, so `Array<T>` is `ArrayObj`/`ArrayDyn` and `hl.NativeArray<T>`
  is `HlArray[Any]`; use a [typing overlay](#typing_overlaysjson) to narrow one.
- **Haxe doc comments become docstrings.** If a `haxe_docs.json` file is present
  (in the working directory, in `mods/`, or under `std_doc/`), field and method
  doc comments appear as docstrings with a trailing `file:line` pointer to the
  native source, so hovering a generated method shows the Haxe documentation.

## `typing_overlays.json`

Bytecode metadata is not always precise enough to infer a useful type. Native
arrays are the main case: the element type is not recorded, so every native
array defaults to `HlArray[Any]`. `typing_overlays.json` is a small JSON patch
file that supplies the missing types. It only affects the `.pyi`, never the
runtime behaviour:

```json
{
  "version": 1,
  "imports": {"NativeArray": "hlobj.HlArray"},
  "types": {
    "pr.Game": {"fields": {"players": "NativeArray[int] | None"}}
  }
}
```

The schema has exactly three top-level keys; anything else is rejected:

- **`version`**: must be `1` if the file is non-empty, or absent for an empty overlay.
- **`imports`**: a map of alias to a dotted source name, expanded into
  `from <module> import <name> as <alias>` at the top of the affected `.pyi`
  files. The source must be a generated class (`pr.Game`), one of `hlobj`'s
  public wrapper types (`HlArray`, `HlBytes`, `HlObject`, `HlVirtual`,
  `HlEnum`, `HlDynObject`, `HlRef`, `HlCallable`), `hlmod.HlPtr`, or anything
  from `typing.__all__`; otherwise generation fails with "Unknown overlay
  import". The alias must be a legal, non-dunder, non-keyword identifier that
  does not collide with a generated class name or a builtin.
- **`types`**: a map keyed by the native type name as it appears in the bytecode
  (`"pr.Game"`), pointing at a patch object with `fields` and/or `methods` keys.
  - `fields` maps an existing field name to a replacement annotation string. A
    name that is not a field raises `Unknown overlay field: pr.Game.playres`
    (or similar) and generation fails.
  - `methods` maps a method name, or `"new"` for the constructor, to
    `{"args": [...], "returns": "..."}`. The number of `args` must match the
    native signature's arity (not counting `self`), and a `"new"` overlay's
    `returns` must be `"None"`. A wrong arity or a method that does not exist
    is an error.

Annotation strings may use only names, subscripts, tuples, lists, `|` unions
and the constants `None` and `...`. Bare names must be `Any`, `Callable`,
`Never`, a common builtin (`int`, `str`, `float`, `bool`, `bytes`, `list`,
`dict`, `tuple`, `set`, `frozenset`, `object`, `type`), an `hlobj`/`hlmod`
wrapper type, or an alias declared under `imports`; otherwise generation fails
with "Unknown overlay annotation name". The overlay is data: nothing in it is
imported or executed.

A bad overlay (unknown version, malformed shape, nonexistent field or method,
arity mismatch, forbidden annotation) makes `hl --generate-stubs` or `hl game.hl`
fail with a `ValueError` naming the offending key. See
[Design philosophy](./design-philosophy.md).

`HLMOD_TYPING_OVERLAY` overrides the overlay path (default
`mods/typing_overlays.json`, next to `mods/stubs/`).

## See also

- [Building](./building.md) for how `mods/stubs/` fits into the rest of a
  packaged mod, and the `HLMOD_MODS_DIR` override.
- [hlmod-sdk](./hlmod-sdk.md) for the CLI that scaffolds a working
  `pyrightconfig.json` for you.
- [Mods, hooks, and events](./mods-hooks-events.md) and
  [Hooking native functions](./native-hooks.md) for what the hook and event
  signatures checked here actually do at runtime.
