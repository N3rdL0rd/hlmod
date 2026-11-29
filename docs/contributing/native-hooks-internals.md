---
sidebar_position: 1
---

# Native hooks internals

Contributor reference for how [native hooks](../native-hooks.md) work.

## Why natives need a different mechanism

Every JIT-compiled bytecode function carries a check injected by hlmod: on
entry it asks the hook registry (`hook_registry.c`) whether the findex has a
Python callback and, if so, jumps into `jit_dispatch_hook`. Installing a hook
later flips a flag the compiled prologue already checks.

A `@:hlNative` function is a raw C pointer resolved once into
`functions_ptrs[findex]`. Every JIT-compiled caller bakes that address in as an
immediate (`op_call_fun`, native branch, `jit.c`), so patching the array later
affects nobody. The only way to intercept it is to redirect the native's own
entry point.

## First hook on a native

`hlmod_register_hook` (`hook_registry.c`) checks whether the findex is in the
native range. If so it calls `hlmod_native_hook_ensure_installed` before
installing the Python callback. The detour is installed once per findex
(`g_installed_native_hooks`); later hooks add entries to the same Python hook
chain (`modcore._hooks._HookChain`) used for bytecode functions.

Installation (`native_hook.c`):

1. **Resolve the target.** `resolve_jmp_chain` follows a 5-byte `jmp rel32`
   incremental-link thunk (MSVC Debug/RelWithDebInfo) so the thunk and direct
   callers are intercepted alike.
2. **Decode a safe prologue.** A conservative length disassembler
   (`safe_prologue_len_ex`/`decode_one`) walks instructions from the entry
   point until at least 14 bytes (`HLMOD_JUMP_SIZE`) of linear, non-branching
   code are covered. It recognizes register push/pop, `mov`/`lea` with common
   addressing modes, `endbr64`, small immediate loads and a few SSE/SSE2
   load/store/zero forms. Anything else, or control flow before 14 bytes,
   aborts. At most `HLMOD_MAX_RELOCATIONS` (4) RIP-relative references are
   tracked.
3. **Build a resume trampoline.** The prologue bytes are copied into fresh
   executable memory followed by a jump back into the native. RIP-relative
   displacements in the copy are recomputed; overflow of 32 bits aborts. The
   trampoline is `HlmodNativeHookCtx.original`, which `call_original` and
   `call_next` end up calling.
4. **Generate the landing stub.** `hl_jit_native_hook_adapter` (`jit.c`, next to
   `hl_jit_python_adapter`) emits a stub for the platform calling convention
   that marshals the call into `jit_dispatch_hook` and, when the chain does not
   short-circuit, calls `hookctx->original` through HL's dynamic-call machinery.
5. **Patch the entry point.** The page is made writable
   (`VirtualProtect`/`mprotect`), a `jmp qword ptr [rip+0]` to the stub is
   written, and the page is restored to executable.

On Windows a `call rel32` inside the copied prologue (for example `__chkstk`)
makes the trampoline a non-leaf frame that SEH needs unwind metadata for.
hlmod can build that only for its own fixed-shape stub, so such natives are
refused.

## Argument limits

The VM-side marshalling arrays (`hl_call_method`/`hl_dyn_call` in `std/fun.c`,
`callback_c2hl` and the wrapper call in `jit.c`) hold 64 arguments. The JIT
emits closure-call and virtual-method-call sequences with near jumps so that
calls with many arguments do not overflow short jumps. `tests/harmony` covers
12- and 24-argument hooks.
