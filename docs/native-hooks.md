---
sidebar_position: 10
---

# Hooking native functions

`hook()`/`register_hook()` also accept the findex of an `@:hlNative` function,
resolved with `hlmod.native_findex(lib, name)`:

```python
from modcore import hook
import hlmod

@hook(hlmod.native_findex("std", "sys_time"))
def frozen_clock(context):
    return 0.0
```

For a mod author this is the same as hooking a Haxe function: same decorator,
same `HookContext`, same `call_next`/`call_original`, and hooks compose by
priority in the same way. Natives are plain C functions rather than compiled
bytecode, so hlmod hooks one by rewriting the start of its machine code.
Because of that it refuses a native it cannot patch safely instead of
guessing. See [Native hooks internals](./contributing/native-hooks-internals.md)
for how that works.

Native hooking is available on x86-64 builds only.

## Errors

Hooking raises instead of patching a native it cannot handle:

- **Unsupported architecture.** `RuntimeError: Native hooking requires an x86-64 build of hlmod`.
- **Native not resolved yet.** The native has not been linked into the running
  module: `RuntimeError: This native has not been resolved yet`.
- **No safe prologue.** `RuntimeError: Cannot safely hook this native: no recognizable
  >=14 byte prologue at its entry point`, followed by the first 8 raw bytes at
  the entry point.
- **Too many RIP-relative references** in the prologue (more than 4): refused the same way.
- **Relocation out of range.** `RuntimeError: Cannot safely hook this native: a relocated
  RIP-relative reference's target is out of 32-bit displacement range`.
- **Call in the prologue, Windows only.** A native whose prologue contains a
  `call` (typically a stack probe) is refused with `RuntimeError: Cannot safely
  hook this native on Windows: its prologue contains a call (e.g. a stack probe)...`.
- **Page not writable.** `RuntimeError: Failed to make the native function's
  memory page writable for hooking`.
- **Out of memory.** `MemoryError`.

When a native is not hookable, hook a bytecode-level call site instead if one
exists. See [Known issues](./known-issues.md#native-hooking-is-x86-64-only-and-it-fails-loudly-on-purpose).

## By-reference parameters

A native (or bytecode) function taking a pointer to a caller variable
(`hl.Ref<T>`) can be hooked: the pointer is lent to the callback as an `HlRef`
for the duration of the call only. See
[By-reference parameters](./mods-hooks-events.md#by-reference-parameters).

## Many arguments

Hooks accept up to 64 parameters: a function with 12 or 24 arguments is hooked
exactly like one with two, the callback receives every argument and `call_next`
forwards them. Calling such a function from Python is also limited to 64
arguments.

## See also

- [Known issues](./known-issues.md) for the x86-64-only limitation.
- [Design philosophy](./design-philosophy.md) for why hooking refuses rather than guesses.
- [Mods, hooks and events](./mods-hooks-events.md) for the `call_next`/`call_original`/priority model both hook paths use.
