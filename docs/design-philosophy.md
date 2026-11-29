---
sidebar_position: 29
---

# Design philosophy

A few principles shape hlmod.

## Modify the JIT as little as possible

Hashlink's JIT generates machine code per architecture, and every extra byte of generated code can misalign a stack frame or clobber a live register. hlmod keeps the generated assembly short and calls out to C. When a bytecode function is hooked, the JIT injects a small check and a call into C; dispatch, argument marshalling and the Python call all happen in ordinary C, where a mistake produces a segfault with a stack trace instead of silent VM corruption.

The native-hook engine (see [Hooking native functions](./native-hooks.md)) overwrites a function's machine code with a jump. It only patches a prologue it can prove is at least 12 bytes of linear, non-branching instructions, and otherwise refuses with a clear `RuntimeError`. Failing at the point of the mistake is cheaper to debug than a crash far away from it.

## Nobody should have to memorize HL internals to write a mod

Where a builtin Python type behaves close enough to the HL equivalent, hlmod uses it instead of a bespoke wrapper. `HlArray` acts like a Python sequence because indexing and iteration are what people already know.

Generated proxy classes can be subclassed, have methods overridden, and otherwise behave like normal Python classes. See [Python subclasses and native values](./subclassing.md).

## Low-level on the C side, Pythonic on top

The native module (imported as `hlmod`) is a thin set of direct bindings: `register_hook`, `findex_for_name`, `native_findex`, `gc_major` and so on. `modcore` wraps them in what a mod author wants to write. `hlmod.register_hook` returns a raw handle you manage yourself; `modcore.hook` is a decorator that infers the target from a generated method reference, composes with other hooks on the same function, and is cleaned up when the owning mod unloads.

A new capability goes in C, next to the VM internals it depends on. A nicer way to call something that exists goes in `modcore`.

## Use the exception types Python programmers expect

There is no `HlmodError` base class. A missing type name raises `KeyError`, a missing function name raises `NameError`, an unresolvable `HFUN` type index raises `LookupError`, an out-of-bounds field or virtual-slot index raises `IndexError`, and a bad argument raises `TypeError`. `except KeyError` and `except TypeError` around hlmod calls behave as they do around any other Python API.
