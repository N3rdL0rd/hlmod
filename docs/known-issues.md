---
sidebar_position: 31
---

# Known issues

Current limits and problems.

## DirectX support is limited

Games ship the Haxe bindings of the `directx.hdll` they were compiled against, and that library's ABI has drifted a lot over the years. hlmod absorbs the two ways that drift breaks a game:

- `dx.Event` has gained fields (`mouseXRel`/`mouseYRel`, `scanCode`, `dropFile`). hlmod writes only the fields the game's own `dx.Event` class has, so games with an older class (Evoland 2) work.
- When a primitive's signature changed upstream (`win_clip_cursor`, `create_depth_stencil_view`), `directx.hdll` also exports the historical signatures, and the loader binds the one matching the game's bytecode, logging `bound legacy ABI variant vN`. If nothing matches, the VM aborts with `Invalid signature for function`.

What's left is the graphics path itself: anything leaning on older DirectX bindings can still crash or segfault, and that is inherited from the bindings. If the game ships an OpenGL executable (eg. Dead Cells), prefer it.

## Native hooking is x86-64 only

Hooking a `@:hlNative` function needs to find and overwrite a safe instruction sequence at the function's entry point (see [Hooking native functions](./native-hooks.md)). That only works on x86-64, and only when at least 12 bytes of linear, non-branching instructions can be identified; otherwise hooking raises `RuntimeError: Native hooking requires an x86-64 build of hlmod` or a decoder-specific message instead of patching the wrong bytes. On aarch64 builds it is unavailable.

If you hit this, the native in question is not hookable; bytecode-level hooking has no such restriction and is usually available as a fallback if there is a Haxe-level call site you can intercept.

## Reloading doesn't touch already-running native instances

`reload_mod` swaps out a mod's Python module state, but any native HL object that's already alive keeps the class and closures it was constructed with. The vtable of a live object is not rewritten (see the [design philosophy](./design-philosophy.md)), so a hot-reloaded change to, say, a subclass's `__init__` won't retroactively apply to objects that already exist. New instances pick up the change immediately.

## Platform support

The only fully supported build targets are Linux (glibc) and Windows (MSVC). MinGW/MSYS2/Cygwin builds are provided in nightlies but are not fully supported; see [Building](./building.md). macOS is not supported.

## dcmod supports one Dead Cells build

dcmod's weapon id table, `predictable_stamp` value and hook names match the Steam `steam-35` build only. Any other build still loads (dcmod logs one warning naming the features that may not work), but `weapons.define(base="<id>")` fails until the build's table is generated. See [dcmod: accepted game builds](./dcmod-builds.md).

## Dynamic calls take at most 64 arguments

Python-to-Haxe calls (`hlmod.call`, closures, methods, constructors) and Python callbacks take at most 64 arguments, counting a bound receiver; hooks support 64 as well. A call over the limit raises `ValueError` naming the function and the limit. `Struct` arguments are unsupported in dynamic calls.

## Stack-backed references only live for the native call

A hook, a Python subclass override or a Python callback receives a `hl.Ref<T>` parameter as an `HlRef` over the caller's stack slot (see [By-reference parameters](./mods-hooks-events.md#by-reference-parameters)). It is invalidated when the call ends and cannot be kept: store `.value`, not the reference. A replaced plain value passed to `call_next` is a temporary, so the original's writes to it do not reach the caller. A stack-backed reference is never returned to Python: a `hlmod.call` result or a field read that would be one raises `TypeError` (only heap `HlRef`s can escape); hook the caller, or have the Haxe side return the value.

## Uncaught Python errors inside the game

A Python callback that raises, with nothing in Python to catch it, is turned
into a HashLink exception (`Python callback: Traceback ...`) thrown into the
game. That covers a hook with `safe=False` (or a mod under `HLMOD_STRICT_HOOKS`),
a Python subclass override, a `make_callback`/`make_dynamic_callback` closure or Python callable that
Haxe calls, and any other Python code Haxe invokes directly. (`safe` hooks,
scheduler ticks and `Event.emit` subscribers catch and log their own errors
first; none of this applies to them.)
If Haxe code does not catch the exception it reaches the game's top-level handler. Dead Cells' handler builds an error report and posts it over HTTP; on Linux that has hung and once crashed, leaving a frozen window and no log.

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
   | `propagate` (default) | the game's handler runs. The game's default behaviour, plus the logging above and the watchdog below. |
   | `exit` | write `hlmod_crash_<timestamp>.txt` and `_exit(70)` immediately: the handler and the rest of the program never run. Nothing is flushed on the way out: mod `shutdown()` callbacks do not run and unsaved `hlmod.toml` changes are lost. |
   | `continue` | swallow the error at the bridge and return a default, so the game carries on. |

   An error that Haxe code catches itself is the game's business and is never
   turned into an exit; it is still logged (as "may still be caught"), except under
   `continue`, which swallows at the bridge whether or not Haxe code would have caught it.
3. **The watchdog.** Under `propagate`, once an error has reached the game's
   handler a background OS thread (no GIL, no GC, no HL) waits for the game to
   make progress: the thread installing an error handler again (Heaps does this
   every frame, so a handler that returns and a loop that resumes disarm it) or
   exiting. If neither happens within `uncaught_watchdog` seconds (default 10, or the game
   profile's value: 60 for Dead Cells; see [why 60 s for Dead Cells](#the-dead-cells-error-handler)),
   it writes the crash report and `_exit(70)`. It is armed only by such an error, so a game that is merely slow
   or idle is never touched. Raise the timeout if your handler legitimately does
   slow work; `0` disables the watchdog. The effective value and where it came from
   (`default`, `profile <game>`, `[hlmod] uncaught_watchdog`, `$HLMOD_UNCAUGHT_WATCHDOG`) are in the startup
   log and the crash report.

### The game's own exceptions are never touched

The policy above is only about errors that **originate in Python** (hook callbacks,
overrides, `make_callback`/`make_dynamic_callback` closures, any Python code Haxe calls).
An exception thrown by the **game's own code**, for example inside the original function a
hook wraps, is not a Python error, and a mod that merely hooks a function must not change
whether the game's `catch` sees it (Haxe code uses exceptions as control flow, asserts,
`Std.parseInt` failures, resource probes such as the `Missing shaders.cache` Dead Cells catches itself).
So when the original throws, the very same HL exception value is rethrown to the hook's caller
after it has passed through the Python hook chain, in **every** mode:

| the exception was thrown by | `propagate` | `exit` | `continue` |
|---|---|---|---|
| Python (hook, override, callback, scheduler tick) and escapes the chain | thrown into the game, handler + watchdog | crash report and `_exit(70)` if no Haxe catch is left | swallowed (default result; a failed hook before the original lets the original run) |
| the game's original, passing back through `call_original`/`call_next` | rethrown unchanged | rethrown unchanged (never exits) | rethrown unchanged (never swallowed) |
| the game's own code, reached through a Python callback that called Haxe (`hlmod.call`...) and did not catch it | rethrown unchanged | rethrown unchanged | rethrown unchanged |
| Python, but a mod caught the game's exception and raised something else | as the first row | as the first row | as the first row |

A Python-to-Haxe call that ends in a Haxe exception raises a `RuntimeError` ("Haxe call raised: ..."). When that same error object leaves the Python callback, the game's exception is rethrown as it was. A mod that catches it and raises a new exception (`raise Other() from error`) has made a Python error, and the policy applies. A Haxe call that fails because a *Python* callback below it failed is still a Python error. The rethrown exception keeps its value but gets a fresh HL stack trace.

Logging says which side an error came from, and which mod's hook was on the stack:

- A Python error is logged between `UNCAUGHT PYTHON ERROR` lines with `Origin: PYTHON` and a `Mod hooks on the stack:`
  list (`Hook findex N, mod 'id'`; for a callback or override: "No mod hook was on the stack"). The crash report
  carries `origin: Python`, the same list and the effective watchdog.
- A game exception is silent while Haxe code is going to catch it (that would be noise: such exceptions are routine). Only
  one that reaches the game's top-level handler is logged, between `GAME EXCEPTION (not a Python error)` lines with
  `Origin: the GAME` and the hooks it passed through, and it never triggers `exit`, a crash report or the watchdog.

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

`continue` skips the throw, so the failed call must still return something. It only ever swallows
**Python-originated** errors (see the table above); the game's own exceptions always propagate.

- A **hook** that failed before reaching the original lets the original run, as
  `safe=True` does (and if the original then throws, its exception reaches the caller as usual).
  A hook that had already called the original (or `call_next`
  into it) cannot be retried: the call returns a default instead.
- A **safe hook** that fails before `call_next` falls through to the original; exceptions thrown by
  the original propagate unchanged. One that fails *after* `call_next` returned logs and returns
  the original's result. If `call_next` itself raised (the game's exception, or a later hook's), the
  safe wrapper does not swallow it.
- A **callback or override** returns the default for its HL return type: nothing
  for `Void`, `0` / `0.0` / `false` for numbers and booleans, `null` for objects,
  strings and closures. That is safe when the caller treats the result as optional
  or best-effort (UI callbacks, listeners, comparators on empty data). It is **not**
  safe where the caller relies on a real value or on the callback's side effects
  having happened: a `null` from a callback the game assumes returns an object turns
  the error into a Haxe `Null access` later, far from the cause, and a skipped
  override leaves the object half updated.
- Constructors, and any error raised while a Python-to-Haxe call is in progress,
  are not affected: those reach Python as a normal exception.

The crash report (`hlmod_crash_<YYYYmmdd_HHMMSS>.txt`, in `crash_dir`, by default
the working directory) holds the reason, the hlmod version, the bytecode SHA-256,
the time and thread, the policy, the loaded mods, the Python traceback and the HL
stack. See [Global configuration](./configuration.md#the-hlmod-table) for the settings.

### The Dead Cells error handler

Dead Cells' error handler runs on the throwing (main) thread. It assembles a report and POSTs it to the developers' server, then, on Windows, shows a modal "Uncaught Exception" dialog until the user clicks Exit (on Linux the dialog does not appear). The same error is then reported a second time by the main loop, so one error normally runs the handler twice.

Online, a report takes up to a few seconds. With an unreachable or black-holed network, each report can wait about 10 s to connect, up to 10 s per handshake read, plus DNS resolver time, so the default 10 s watchdog could end a handler that was only waiting on its network timeouts. Every wait is bounded, so the handler does not hang forever. Hence the 60 s default for Dead Cells: two reports with a connect and a handshake timeout each, plus resolver slack. A handler that blocks for any other reason is what the watchdog is for.

On Windows the dialog stays open until the watchdog fires; set `uncaught_watchdog = 0` there if an open dialog should not end the game.

## Profiler sessions are lost on abnormal exit

A profiler session ([The sampling profiler](./profiler.md)) is written when the game exits normally; an abnormal exit loses it.
