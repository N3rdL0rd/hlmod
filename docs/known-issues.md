---
sidebar_position: 17
---

# Known issues

Here's what's actually broken, actually limited, or actually just Like That.

## DirectX support sucks

Games ship the Haxe bindings of the `directx.hdll` they were compiled against, and that library's ABI has drifted a lot over the years. hlmod sorta tries to absorb the two ways that drift breaks a game:

- `dx.Event` has gained fields (`mouseXRel`/`mouseYRel`, `scanCode`, `dropFile`). Rather than blitting its own struct into the game's object - which shifts every later field and writes past the end of the allocation for older classes - `win_get_next_event` resolves the real field offsets from the object's own runtime type and writes only the fields that class actually has. Evoland 2, whose `dx.Event` stops at `value`, used to read a stale `wheelDelta` as its `keyCode` and die on the first keypress after a scroll with `Invalid array index -1`.
- When a primitive's C signature changed upstream (`win_clip_cursor` gained an `enable` flag, `create_depth_stencil_view` a `readOnly` flag), bytecode declaring the older arity can no longer bind and the VM aborts with `Invalid signature for function`. `directx.hdll` therefore exports the historical signatures alongside the current one as `hlp_<name>__v1`, `hlp_<name>__v2`, ..., and the module loader binds the first variant matching the bytecode, logging `bound legacy ABI variant vN`. If nothing matches it still aborts rather than guessing.

What's left is the graphics path itself: anything leaning on older DirectX bindings can still crash or segfault, and that's inherited from the bindings rather than something hlmod can paper over without rewriting a backend nobody asked us to touch. If the game ships an OpenGL executable (eg. Dead Cells), prefer it.

## Native hooking is x86-64 only

Hooking a `@:hlNative` function requires hlmod's own length disassembler to find and overwrite a safe instruction sequence at the function's entry point (see [Hooking native functions](./native-hooks.md) for the full mechanism). That disassembler only understands x86-64, and even on x86-64 it will refuse rather than guess: if it can't confidently account for at least 12 bytes of linear, non-branching instructions - because the compiler emitted something the decoder doesn't recognize, or a branch shows up too early - hooking raises `RuntimeError: Native hooking requires an x86-64 build of hlmod` or a decoder-specific message, instead of silently patching the wrong bytes. On aarch64 builds it's unconditionally unavailable for the same reason.

This is a deliberate fail-closed limit, not a bug report waiting to happen. The alternative - patching blind and hoping - produces corrupted machine code that crashes some unrelated number of instructions later, which is a miserable thing to debug. If you hit this, the native in question simply isn't a hookable one right now; bytecode-level hooking (which has no such restriction) is usually available as a fallback if there's a Haxe-level call site you can intercept instead.

## Reloading doesn't touch already-running native instances

`reload_mod` swaps out a mod's Python module state, but any native HL object that's already alive keeps the class and closures it was constructed with. This is intentional - rewriting the vtable of a live object out from under the VM is exactly the kind of thing the [design philosophy](./design-philosophy.md) says not to do - but it does mean a hot-reloaded change to, say, a subclass's `__init__` won't retroactively apply to objects that already exist. New instances pick up the change immediately.

## Windows and MinGW builds are second-class citizens

The only fully supported build targets are Linux (glibc) and Windows (MSVC). MinGW/MSYS2/Cygwin builds are provided in nightlies mostly because someone asked, not because they're exercised as thoroughly - see [Building](./building.md) for the gory compiler-flag details. macOS isn't supported at all yet; there's a `Brewfile` for the dependencies HashLink itself needs, but nobody's finished wiring up the framework or the CI leg to go with it.

## dcmod is verified on one Dead Cells build

dcmod's weapon id table, `predictable_stamp` value and hook names were verified against the Steam `steam-35` build only. Any other build still loads (dcmod logs one warning naming the features that may not work), but `weapons.define(base="<id>")` fails until the build's table is generated. See [dcmod: accepted game builds](./dcmod-builds.md).

## Dynamic calls take at most 64 arguments

Python-to-Haxe calls (`hlmod.call`, closures, methods, constructors) and Python callbacks used to stop at nine arguments (the VM's `hl_dyn_call` marshalled them in fixed arrays); the limit is now 64, counting a bound receiver, and hooks already supported 64. A call over the limit raises `ValueError` naming the function and the limit. `Struct` arguments remain unsupported in dynamic calls.

## Stack-backed references only live for the hooked call

A hook receives a `hl.Ref<T>` parameter as an `HlRef` over the caller's stack slot (see [By-reference parameters](./mods-hooks-events.md#by-reference-parameters)). It is invalidated when the call ends and cannot be kept: store `.value`, not the reference. A replaced plain value passed to `call_next` is a temporary, so the original's writes to it do not reach the caller. Python subclass overrides of Haxe methods, `hlmod.call` results and field reads still cannot return a stack-backed reference (only heap `HlRef`s can escape).

## Uncaught Python errors inside the game

A Python callback that raises, with nothing in Python to catch it, is turned
into a HashLink exception (`Python callback: Traceback ...`) thrown into the
game. That covers a hook with `safe=False` (or a mod under `HLMOD_STRICT_HOOKS`),
a Python subclass override, a `make_callback`/`make_dynamic_callback` closure or Python callable that
Haxe calls, and any other Python code Haxe invokes directly. (`safe` hooks,
scheduler ticks and `Event.emit` subscribers catch and log their own errors
first; none of this applies to them.)
If Haxe code does not catch the exception it reaches the game's top-level
handler. Heaps installs one in `hxd.System.runMainLoop` through
`hl.Api.setErrorHandler`: the VM runs it *at the throw point*, then unwinds to
the loop's own `catch`, which reports again. Dead Cells' handler
(`tool.ErrorHandler.reportError`) assembles an error report, queries GL state
and posts it over HTTP; on Linux that was seen to hang and once to crash, leaving
a frozen window and no log.

What hlmod does about it, in order:

1. **It logs first.** Before the exception is thrown (so before any game handler
   runs), the complete Python traceback and the HL stack at the failing call are
   written to stderr, framed by `UNCAUGHT PYTHON ERROR` lines. An error that
   Python itself receives (Python called Haxe, which called back into failing
   Python) is not logged here: it returns to Python as a `RuntimeError` whose
   message carries the traceback, and is logged if it escapes further.
2. **It applies `on_uncaught_error`**, once the exception has no Haxe `catch`
   left and is about to reach the game's handler (or, on a thread with no
   handler, the thread's top):

   | mode | what happens |
   |---|---|
   | `propagate` (default) | the game's handler runs. Today's behaviour, plus the logging above and the watchdog below. |
   | `exit` | write `hlmod_crash_<timestamp>.txt` and `_exit(70)` immediately: the handler and the rest of the program never run. Nothing is flushed on the way out: mod `shutdown()` callbacks do not run and unsaved `hlmod.toml` changes are lost. |
   | `continue` | swallow the error at the bridge and return a default, so the game carries on. |

   An error that Haxe code catches itself is the game's business and is never
   turned into an exit; it is still logged (as "may still be caught"), except under
   `continue`, which swallows at the bridge whether or not Haxe code would have caught it.
3. **The watchdog.** Under `propagate`, once an error has reached the game's
   handler a background OS thread (no GIL, no GC, no HL) waits for the game to
   make progress: the thread installing an error handler again (Heaps does this
   every frame, so a handler that returns and a loop that resumes disarm it) or
   exiting. If neither happens within `uncaught_watchdog` seconds (default 10), it writes the crash report and
   `_exit(70)`. It is armed only by such an error, so a game that is merely slow
   or idle is never touched. Raise the timeout if your handler legitimately does
   slow work (Dead Cells' report is an HTTP upload); `0` disables the watchdog.

### Why `propagate` is the default

Haxe games treat an uncaught exception as recoverable: Heaps' loop reports it and
carries on with the next frame, and on Windows Dead Cells' handler does work. Killing the
game for every mod bug would be stricter than the game itself, and would lose
players' unsaved progress over a harmless callback failure. The actual harm is
the silent freeze, which logging plus the watchdog remove: the worst case is a
10-second pause followed by a crash report, instead of a hang. Choose `exit` for
CI and mod development (a failing test must fail, loudly and fast), or when you
would rather lose the session than continue in a possibly inconsistent state.
Choose `continue` only knowingly.

### Where `continue` is safe, and where it is not

`continue` skips the throw, so the failed call must still return something:

- A **hook** that failed before reaching the original lets the original run, as
  `safe=True` does. A hook that had already called the original (or `call_next`
  into it) cannot be retried: the call returns a default instead.
- A **callback or override** returns the default for its HL return type: nothing
  for `Void`, `0` / `0.0` / `false` for numbers and booleans, `null` for objects,
  strings and closures. That is safe when the caller treats the result as optional
  or best-effort (UI callbacks, listeners, comparators on empty data). It is **not**
  safe where the caller relies on a real value or on the callback's side effects
  having happened: a `null` from a callback the game assumes returns an object turns
  the error into a Haxe `Null access` later, far from the cause, and a skipped
  override leaves the object half updated. Errors that were *the game's own*
  exceptions passing back through `call_original` are swallowed as well.
- Constructors, and any error raised while a Python-to-Haxe call is in progress,
  are not affected: those reach Python as a normal exception.

The crash report (`hlmod_crash_<YYYYmmdd_HHMMSS>.txt`, in `crash_dir`, by default
the working directory) holds the reason, the hlmod version, the bytecode SHA-256,
the time and thread, the policy, the loaded mods, the Python traceback and the HL
stack. See [Global configuration](./configuration.md#the-hlmod-table) for the settings.
Windows and macOS builds share the code. The Windows watchdog and `exit` paths
(including the crash report file) have been exercised only on a MinGW build under
Wine, not on real Windows; macOS has not been run.

## The profiler is Linux-tested only

`hlmod.profile_start`/`profile_end` (see [The sampling profiler](./profiler.md)) are regression-tested on Linux. The Windows path (thread suspension instead of a signal) has run only from a MinGW build under Wine, and the nightly runs it on the Windows legs without blocking them; the macOS path shares the session logic but has not been run. Calling `profile_start` while a session runs, or `profile_end` with none running, raises `RuntimeError`. A session is stopped (and written) when the game exits, but an abnormal exit loses it.
