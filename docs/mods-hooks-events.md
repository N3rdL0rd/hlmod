---
sidebar_position: 8
---

# Mods, hooks and events

Every mod is a module or package with a literal `MOD_INFO`. The framework loads
mods in dependency order, runs an optional `initialize()`, and owns everything a
mod registers so unloading cannot leave stale callbacks behind.

```python
MOD_INFO = {"id": "my_mod", "dependencies": ["dcmod"]}

from dcmod import events
from modcore import HookContext, hook
from stubs.pr import Game

@events.game_update.listen(priority=10)
def on_update(game: Game) -> None:
    ...

@hook(Game.update)
def wrap_update(context: HookContext[[Game], None], game: Game) -> None:
    context.call_next(game)   # run the remaining hooks, then the original
```

The framework loads mods in dependency order, runs an optional `initialize()`, and owns everything a mod registers (hooks, event subscriptions) so unloading cannot leave stale callbacks behind. Mods compose through two mechanisms: hooks on game functions and events between mods.

## `MOD_INFO`

`MOD_INFO` must be a plain, literal dictionary assigned at module scope: `MOD_INFO = {...}` or `MOD_INFO: dict = {...}`, with no function calls, f-strings or references to other constants. The loader reads it from the source without importing the module, so that the dependency order is known before anything is imported. Anything computed, such as `{"id": "x", "version": get_version()}`, is rejected.

| Key | Required | Type | Meaning |
| --- | --- | --- | --- |
| `id` | yes | non-empty `str` | Logical identifier. Used as the dependency-graph key and as the argument mods pass to `load_mod`/`unload_mod`/`reload_mod`. Doesn't have to match the file or package name. |
| `dependencies` | no (default `[]`) | list of requirement strings | Other mods that must finish loading first, optionally with a version constraint: `"dcmod"`, `"dcmod>=0.3,<1"`, `"?cosmetics>=1"`. Deduplicated, order-preserving. See [Versions and dependencies](#versions-and-dependencies). |
| `enabled` | no (default `True`) | `bool` | `False` skips the mod entirely - it's not imported, and it's not in the dependency graph, so nothing can depend on it either. |
| `version` | no | `str` | The mod's version (`"1.4.0"`, `"0.3.0rc1"`). Other mods' version constraints are checked against it; a mod without one can only be required without a constraint. |
| `name`, `description` | no | `str` | Purely descriptive, for humans. |

Any other keys in `MOD_INFO` are passed through untouched; the loader only looks at `id`, `version`, `dependencies` and `enabled`.

`modcore` is an ordinary mod as far as dependencies go: `"dependencies": ["modcore"]` in your own `MOD_INFO` (as `dcmod` declares) is a real ordering constraint.

## Discovery and load order

At startup the mod sorter walks the primary mods directory plus anything listed in `HLMOD_EXTRA_MODS` (see [Developing outside the mods directory](./external-mods.md)), skipping anything starting with `_` and the generated `stubs/` package. For each `*.py` file and each package directory's `__init__.py` it looks for a literal `MOD_INFO`. A directory's import name is its directory name; a single-file mod's import name is the filename without `.py`, not `MOD_INFO.name`.

Problems found at this stage (duplicate ids, missing or too-old dependencies, cycles) do not fail on the first one: the sorter collects all of them and prints one report. See [Versions and dependencies](#versions-and-dependencies).

Mods are loaded in dependency order. Among independent mods the order is discovery order (alphabetical per directory, primary directory before `HLMOD_EXTRA_MODS` entries), so the same set of files always loads in the same sequence. Cycles are reported with the cycle path, `a -> b -> a`, and every mod on a cycle is skipped.

The startup sort governs only the initial batch. `load_mod` can be called at runtime by any mod (for example a mod manager loading plugins on demand) and checks its own dependency preconditions, including version constraints (see [Runtime loading and reloading](#runtime-loading-and-reloading)).

## Versions and dependencies

Each entry of `MOD_INFO["dependencies"]` is a *requirement*:

```
requirement := ["?"] mod-id [ specifier ("," specifier)* ]
specifier   := ("==" | "!=" | ">=" | "<=" | ">" | "<" | "~=") version
```

```python
MOD_INFO = {
    "id": "my_mod",
    "version": "1.0.0",
    "dependencies": [
        "modcore",            # any version
        "dcmod>=0.2",         # at least 0.2
        "heaps>=0.2,<1",      # a range (comma = AND)
        "hlmod>=0.1.0",       # the hlmod runtime itself (its version, see below)
        "?cosmetics>=1",      # optional: loaded first if present and compatible
    ],
}
```

Whitespace around the id and operators is ignored. Versions are dotted integers
with an optional pre-release (`a`/`b`/`rc`, also spelled `alpha`/`beta`/`c`),
`.postN` and `.devN` suffix, compared PEP 440 style:
`1.0.dev1 < 1.0a1 < 1.0b1 < 1.0rc1 < 1.0 < 1.0.post1`,
and `1.0 == 1`. Unlike pip, pre-releases are compared plainly (`<1` accepts
`1.0rc1`). Extras beyond that:

- `==1.2.*` / `!=1.2.*` match a release prefix.
- `~=1.2` is `>=1.2,==1.*`; `~=1.2.3` is `>=1.2.3,==1.2.*` (needs two or more parts).
- `hlmod` is a pseudo-dependency: its version is the runtime's release version (`hlmod.version`, currently `0.1.0`;
  `hl --hlmod-version` prints it without starting a game). Mods may not use `hlmod` as their own id.
- The `?` prefix marks an optional dependency. Absent, skipped or version-incompatible
  optional dependencies are *not* an error: the mod loads without them (an
  incompatible one is mentioned as a note). Present ones load first, and unloading
  them cascades like a hard dependency. An optional edge that would close a cycle is dropped.

The versions come from each mod's `MOD_INFO["version"]`. The framework mods are
`modcore`, `heaps` and `dcmod` (`0.2.0`, `0.4.0` and `0.2.0`; pre-1.0: the API is still moving).
Requiring a constraint on a mod that declares no version is an error.

### Failure policy

All checks run in the embedded sorter, before any mod is imported, and every
problem is gathered into **one** report printed to stderr:

```
[hlmod] 3 mod(s) skipped because their requirements are not met:
  mod 'cosmetic_pack' 1.0.0 (cosmetic_pack):
    - needs dcmod>=0.5 but dcmod 0.2.0 is installed; update dcmod
  mod 'extras' (extras):
    - needs 'cosmetic_pack', which is skipped: needs dcmod>=0.5 but dcmod 0.2.0 is installed; update dcmod
  mod 'lootr' (lootr):
    - needs 'dcmdo' which is not installed (did you mean 'dcmod'?)
```

- **Missing dependency**: names the dependency, suggests a close known id, and says
  when it is installed but `"enabled": False`.
- **Version conflict**: `needs dcmod>=0.5 but dcmod 0.2.0 is installed; update dcmod`
  (or that it is too new when an upper bound fails).
- **Cycle**: every mod on it is skipped, with the cycle path.
- **Duplicate ids**: all files claiming the id are skipped and listed.
- **Unreadable `MOD_INFO` or malformed requirement**: the mod is skipped with the parse error.

A mod with unmet requirements is *skipped*, and so are the mods that (hard-)depend
A mod with unmet requirements is *skipped*, and so are the mods that (hard-)depend
on it, transitively, with the chain explained. Everything else loads normally.
Only if `modcore` itself is affected does startup abort. Disabled mods (`"enabled": False`)
are ignored (but a dependency on one is reported as such).

After loading, the result is available from Python:

```python
import modcore
for mod in modcore.mods():
    print(mod.id, mod.version, mod.requirements, mod.resolved)   # resolved: {"dcmod": "0.2.0", ...}
for skipped in modcore.skipped_mods():
    print(skipped.id, skipped.reasons)
```

The REPL `mods` command lists both (see [the REPL](./repl.md)).

### Runtime loading and reloading

`load_mod` and `reload_mod` apply the same constraint grammar and matching as the startup sorter, against the versions currently loaded. A mod whose `requirements` are not met is not loaded; the `ModError` lists every unmet constraint:

```
Mod 'user' load: dependency 'heaps' is 0.4.0, but this mod needs heaps>=0.5; dependency 'ghost' is not loaded
```

- A missing non-optional dependency is `dependency 'x' is not loaded`; a dependency without a version under a constraint is `dependency 'x' declares no version, but this mod needs x>=1`.
- `hlmod` constraints are checked against the runtime's version.
- An optional requirement (`?name`) is checked only when that mod is loaded and is also passed in `dependencies`; an absent or unlinked one is ignored, as at startup.
- `reload_mod` re-reads the mod's `MOD_INFO` (version and `dependencies`) from disk. With `cascade=True` it checks the reloaded mod's and every dependant's requirements against the post-reload versions *before* anything is unloaded, and refuses with `Mod 'heaps' reload: 'dcmod' would break: dependency 'heaps' is 0.6.0, but this mod needs heaps>=0.4,<0.6 (nothing was unloaded)`. Without `cascade`, a mod that others depend on is not reloaded at all (`required by ...`).

## The `Mod` object and its lifecycle

Every loaded mod is a `Mod` with `id`, `module_name`, `dependencies` (ids actually loaded before it), `version`, `requirements` (the raw `MOD_INFO["dependencies"]` strings), `resolved` (dependency id to resolved version), `module` and `state`. `state` moves through `"loading"` → `"loaded"` → `"unloading"` → `"unloaded"`. Nothing can be registered by a mod that is unloading, and a mod that is already unloading cannot be unloaded again.

`load_mod(mod_id, module_name, dependencies=(), version=None, requirements=(), resolved=None)` is used by the startup loader and by any later runtime caller. It refuses to load when the framework is shutting down, when a mod is already registered under `mod_id`, when another mod owns `module_name`, and when a dependency is the mod itself (`"dependency cycle"`), not loaded, or still `"loading"` (`"dependency 'x' is 'loading'; possible cycle"`, which happens when a dependency's `initialize()` loads something that depends back on it). Otherwise it imports the mod and calls its `initialize()`, with the mod set as the current mod so that everything registered during import or `initialize()` is attributed to it.

If import or `initialize()` raises, everything the mod registered is rolled back, its module and submodules are removed from `sys.modules`, and the error is re-raised. An `Exception` is wrapped as `ModError(mod_id, "load", "import or initialize failed")` with the original chained; a `BaseException` (`SystemExit`, `KeyboardInterrupt`) is re-raised as itself.

`current_mod()` returns the `Mod` that is active right now (per task and thread). `register_hook(...)` and `Event.subscribe(...)` default their `owner=` argument to it. `ModError` carries `.mod_id` and `.operation` attributes.

## `Registration`

Every hook and every event subscription returns a `Registration`:

- `close()` removes the hook or subscription; a second call does nothing.
- It is owned by the active mod and is closed automatically when that mod unloads. Creating one for an owner that is not `"loading"` or `"loaded"` raises `ModError(..., "register", "owner is not active")`.
- It is a context manager, so a hook or subscription scoped to one block is a `with` statement.

Unloading a mod closes its registrations in reverse registration order. An error in one close does not stop the others; all failures are reported together.

Closing a registration by hand:

```python
from modcore import HookContext, Registration, current_mod, register_hook
from stubs.pr import Game, Hero

_god_mode: Registration | None = None

def block_damage(context: HookContext[[Hero, int], None], hero: Hero, amount: int) -> None:
    pass  # never calls context.call_next: the hit just doesn't happen

def enable_god_mode() -> None:
    global _god_mode
    if _god_mode is None:
        _god_mode = register_hook(Hero.take_damage, block_damage, priority=100)

def disable_god_mode() -> None:
    global _god_mode
    if _god_mode is not None:
        _god_mode.close()   # second close() from anywhere else would be a no-op
        _god_mode = None
```

If the mod is unloaded with god mode still on, the same `Registration` is closed automatically.

## Unloading, reloading, and shutdown

`unload_mod(mod_id, *, cascade=False)` unloads the mod and, first, everything that depends on it. If something still depends on the mod and `cascade` is `False`, it refuses with `"required by x, y"`; with `cascade=True` it unloads the whole dependent chain, dependents first. Each mod's own module-level `shutdown()` runs if it defined one (a plain `from modcore import shutdown` does not count), then its registrations are closed and its module and submodules are removed from `sys.modules`. Errors are collected so one broken mod does not stop the others; if anything failed, `unload_mod` raises a `BaseExceptionGroup` at the end.

`reload_mod(mod_id, *, cascade=False)` unloads and then loads the same mods again (target first, then its dependents), picking up edited source on disk; [the dev loop](./dev-loop.md) hot reload uses it. It refuses when `modcore` is in the affected set (`"the framework cannot reload itself"`). If a mod in the sequence fails to reload, the mods already reloaded in that attempt are unloaded again rather than left half-reloaded, and mods not yet reached stay unloaded.

:::note
Reloading swaps out a mod's *Python* module state. Any native HL object that is already alive keeps the class and closures it was constructed with. See [Known issues](./known-issues.md#reloading-doesnt-touch-already-running-native-instances).
:::

`finish_loading()` runs once after every mod of the initial batch has loaded and emits the `mods_loaded` event. It signals that every `initialize()` has run, not that the game is ready to play. It raises `RuntimeError` if any mod is still `"loading"` or `"unloading"`, and calling it again does nothing. `shutdown()` runs at process exit: it emits `shutting_down`, then unloads every remaining mod in reverse load order, collecting errors into one `BaseExceptionGroup`.

## Hooks: composing behavior on one function

`register_hook(target, callback, *, priority=0, owner=None)` and its decorator form `hook(target, *, priority=0, owner=None)` install a Python callback into the call chain of one HL function. `target` is a function name, a raw integer findex, a sequence of findexes (the same callback on all of them), or a generated method reference like `Game.update`. Bound methods are rejected (use `Class.method`, so the receiver stays an explicit argument), and a target with keyword-only parameters or `**kwargs` cannot be hooked.

All hooks on one function share one chain. Higher priority runs first; among equal priorities the hook registered first runs first: **priority, then registration order**.

`HookContext` is the first argument of your callback. `context.call_next(*args)` calls the next hook in the chain, or the original function once the chain is exhausted. `context.call_original(*args)` jumps straight to the original function and skips every remaining hook, including lower-priority hooks of other mods. That is right when you decide whether the call happens at all, and a bug when you did not expect other mods to hook the same function; if you only mean to bypass your own logic, use `call_next`.

If a hook raises, the exception gets a note naming the findex and the owning mod (one note per hook it unwinds through) and propagates; the original is not called again. It reaches the game's call site as a catchable HL exception carrying the Python traceback (see [Hooks that cannot take the game down](#hooks-that-cannot-take-the-game-down-safe-and-optional) for hooks that are safe by default).

`call_next`/`call_original` accept keyword arguments only for a target that has a signature (a generated method reference): `context.call_next(hero=h, amount=5)` is bound to that signature. Against a name or findex target it raises `TypeError`.

## Hooks that cannot take the game down: `safe` and `optional`

A hook is a callback running inside the game's own call stack, so a bug in it
would normally be a crash in the game. **Hooks are safe by default**: an
exception in your callback is logged with the mod id and traceback, and the
call carries on. Pass `safe=False` to a hook that must stop the call when it
fails, or set the environment variable `HLMOD_STRICT_HOOKS=1` while developing
to flip the default so every unmarked hook fails loudly (explicit `safe=True`
still wins). Two keyword arguments to `hook`,
`register_hook`, `prefix_hook`, `postfix_hook` and `patch` turn the common
failure modes into log lines:

```python
@hook("tool.$ServerApi.canSaveScore", safe=True, optional=True)
def no_scores(context): ...
```

- **`safe`** (default `True`) - if your callback raises, the error is logged (with the
  mod id) and the call carries on as if you had not interfered: the rest of
  the chain and the original run if you had not called `call_next` yet, or
  the result you already got is kept if you had. An exception thrown by the
  *rest of the chain* (the game, or another mod) always propagates - it is not
  yours to swallow. Use it for hooks that observe or decorate; leave it off
  when a failed hook must stop the call.
- **`optional=True`** - a target the loaded game does not have is logged and
  skipped instead of raising at import. Use it for version-sensitive game
  functions, so one missing function disables one feature rather than aborting
  startup. Each skip is logged as it happens, and once all mods have loaded
  (`finish_loading`) one consolidated warning lists every skipped hook grouped by
  mod, with the reason (function not found, unhookable ref parameter, or the
  error). Nothing is logged when nothing was skipped. The same data is
  `modcore.skipped_hooks()` (a tuple of `SkippedHook(mod_id, target, reason,
  detail, optional)`) and the REPL's `skipped` command. Unloading or reloading
  a mod drops its records, so a hook that registers on reload leaves the report.

A hook with `safe=False`, a Python subclass override or a
`make_callback` closure that Haxe calls is not covered by `safe` (event
subscribers and scheduler callbacks are caught and logged by their dispatcher): its exception
is thrown into the game as an HL exception. hlmod logs the full Python traceback
and HL stack first, then follows `on_uncaught_error` (`propagate`, `exit` or
`continue`) and arms a watchdog if the game's own handler never returns; see
[Uncaught Python errors inside the game](./known-issues.md#uncaught-python-errors-inside-the-game).
An error that Python receives (Python called Haxe, which called back into a
failing callback) is an ordinary `RuntimeError` with the traceback in its message.

### By-reference parameters

A parameter declared `hl.Ref<T>` - also how the compiler passes an optional
primitive such as `?x:Int`, `Null<Bool>` or `x:Int = 5` - is a pointer into
the *caller's* variable. A hook receives it as an `HlRef` whose `.value`
reads and writes through that pointer, with the real element type
(`Int`, `Float`, `Bool`, `Single`, `Int64`, object pointers...), so a hook
can observe and change the caller's variable:

```python
@hook(Data.loadFrom)
def load_from(context, self, path, flag):
    flag.value = True          # visible to the caller afterwards
    return context.call_next(self, path, flag)
```

The reference is only *lent* for the native call: the hook, everything it
calls, and `call_next`. Once the hooked call returns (or raises, or the
original throws) the object is dead, and any use - storing it for a
scheduler callback, a closure, another thread - raises
`RuntimeError: reference is no longer valid`. It also raises if used from a
thread other than the one making the call, and it cannot be stored as a
`Dynamic` or a field; read `.value` instead. Nested and re-entrant calls each
get their own reference; an enclosing call's reference stays valid inside a
nested one. A parameter that a caller left `null` (an omitted default)
arrives as `None`.

`call_next(...)` / `call_original(...)` accept, for such a parameter:

- the same `HlRef` that you received: the caller's own variable is passed on,
  so writes by the rest of the chain and the original reach the caller;
- a plain `bool`/`int`/`float` (or `HlRef.create(...)`): a different,
  temporary variable. The callee sees the value, but its writes stay in the
  temporary and never reach the caller (set `ref.value` first if the caller
  should change);
- `None` for an omitted default.

`register_hook` raises `UnhookableTarget`, naming the parameter and
type, for a reference to something with no Python representation (a struct,
`void`, ...).

A Python subclass override of a Haxe method, and a Python callback, receive a
`hl.Ref<T>` parameter the same way: an `HlRef` over the caller's variable with the
same lifetime rules. Writes through it reach the caller; once the override
returns or raises it is dead, and keeping it raises
`RuntimeError: reference is no longer valid` on use. A reference never leaves
Python as a result: a `hlmod.call` result, a field read or a variable read that
would be a stack reference raises `TypeError` (the stack slot would dangle once
its frame exits). Hook the caller, or have the Haxe side return the value, to
work with it.

## Events: decoupled publish/subscribe

Hooks intercept one specific game call. Events let library code announce that something happened without caring who listens: `dcmod` publishes `game_update` from its own `Game.update` hook, so other mods can subscribe to "the game updated" without hooking anything:

# In a core library such as dcmod.
from modcore import Event
game_update: Event[[Game]] = Event("dcmod.game_update")

@hook(Game.update)
def publish(context: HookContext[[Game], None], game: Game) -> None:
    context.call_next(game)
    game_update.emit(game)
```

`Event(name)` needs only a name, used in log messages (there is no global event registry). `subscribe(callback, *, priority=0, owner=None)` and the `@event.listen(priority=0, owner=None)` decorator return a `Registration` and use the same priority-then-registration-order rule as hooks.

`emit(*args, **kwargs)` calls every current subscriber in priority order, each with its owning mod active. A subscriber that unsubscribes during a dispatch takes effect on the next `emit()`, not the current one. A subscriber raising an ordinary `Exception` is logged with the event's name and the owning mod id, and dispatch continues with the remaining subscribers. A `BaseException` (`SystemExit`, `KeyboardInterrupt`, `asyncio.CancelledError`) propagates out of `emit()` and aborts that dispatch.

A hook stands in for something the game uses the result of, so a failing hook stops the call unless it is `safe`; an event is a notification with no result, so one broken subscriber does not affect the others.

`modcore` has two events, both zero-argument: `mods_loaded`, emitted once by `finish_loading()` after every startup mod has initialized, and `shutting_down`, emitted once by `shutdown()` before any mod is torn down. Subscribe to them to defer work that needs every mod's `initialize()` to have run, or to flush state before the process exits.

## Gotchas

- A mod with `"enabled": False` is absent from the dependency graph: anything still declaring it as a dependency fails resolution with "unmet dependency".
- `register_hook`/`Event.subscribe` raise `ModError` for an owner that is not `"loading"` or `"loaded"`, typically when calling another mod's function after that mod started unloading.
- `call_original` skips every hook below you in priority order too.
- `reload_mod` on a mod nothing depends on works with `cascade=False`; if something depends on it, you need `cascade=True` or it refuses with "required by ...".
- Unloading removes a mod's module and every submodule from `sys.modules` but does not touch native HL instances created earlier; see [Known issues](./known-issues.md).

## See also

- [Developing outside the mods directory](./external-mods.md) - `HLMOD_EXTRA_MODS`/`HLMOD_MODS_DIR`, which directories are searched.
- [Harmony-style patches](./harmony-patches.md) - `patch`/`prefix_hook`/`postfix_hook`, which share the exact same per-findex chain and priority ordering hooks use.
- [Hooking native functions](./native-hooks.md) - what `register_hook` does differently when the target is a `@:hlNative` function instead of bytecode.
- [Dev loop](./dev-loop.md) - the hot-reload workflow built on `reload_mod`.
- [Global configuration](./configuration.md) - `modcore.config`, for mod settings that need to outlive a reload.
- [Known issues](./known-issues.md) - what reloading does and doesn't fix up on live native objects.
