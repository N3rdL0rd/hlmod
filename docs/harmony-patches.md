---
sidebar_position: 9
---

# Harmony-style patches

`modcore.prefix_hook`/`postfix_hook`/`patch` give you the C# Harmony
`[HarmonyPatch] class { static bool Prefix(...); static void Postfix(...); }`
convention: run some code before or after a function, and optionally veto or
rewrite what happens. It is sugar over `hook()`: each prefix, postfix or
patch installs one ordinary entry on the same per-function chain `hook()` and
`register_hook` use (see [Mods, hooks and events](./mods-hooks-events.md)).

```python
from modcore import patch, postfix_hook, prefix_hook

@prefix_hook(Weapon.create, priority=10)
def reject_locked(hero, item):
    if not hero.hasUnlocked(item):
        return False  # skip the original and every lower-priority hook/patch

@postfix_hook(Weapon.create, priority=0)
def log_result(result, hero, item):
    log(f"created {result}")

@patch(Weapon.create, priority=5)
class DoubleDamage:
    @staticmethod
    def postfix(result, hero, item):
        result.damage *= 2
```

Prefix and postfix functions do not receive the `HookContext`: a prefix sees
`(*args)` and a postfix sees `(result, *args)`. There is no equivalent of
`context.call_original()`; a prefix can only continue the chain (by not
returning `False`) or stop it (by returning `False`).

## Writing a prefix or postfix directly

```python
@prefix_hook(Weapon.create, priority=10)
def fn(*args) -> None | Literal[False] | tuple[Any, ...]: ...

@postfix_hook(Weapon.create, priority=0)
def fn(result, *args) -> Any | None: ...
```

Prefix return values:

- `False` (an identity check, not merely falsy) - skip the rest of the chain
  and the original for this entry. The arguments stay the original ones,
  `result` becomes `None`, and the postfix of the same patch, if any, still
  runs with that `None` result.
- a `tuple` - replaces the positional arguments passed to the rest of the
  chain and to this patch's own postfix. Any other non-`None` value raises `TypeError`.
- `None` - continue with the arguments unchanged.

A postfix runs whether or not the prefix of the same patch vetoed the call.
It is called with `result` (the real return value, or `None` after a skip)
and the arguments the prefix left behind. Returning a non-`None` value
replaces `result`; returning `None` keeps it. A postfix cannot tell "the
original returned `None`" from "a prefix skipped it" other than by checking
`result is None`.

## What a `@patch` class needs to look like

```python
@patch(Weapon.create, priority=5)
class ChargeCost:
    @staticmethod
    def prefix(hero, item):
        if hero.charge < item.cost:
            return False
        return (hero, item)

    @staticmethod
    def postfix(result, hero, item):
        if result is not None:
            hero.charge -= item.cost
        return result
```

- **Both are optional, but not both absent.** A class with neither raises
  `TypeError: Patch class 'Name' defines neither prefix nor postfix` at
  decoration time. A patch with only a postfix (like `DoubleDamage`) or only a
  prefix is normal.
- **`@staticmethod` or a plain function, not `@classmethod`.** There is no
  implicit `self`. A `classmethod` raises `TypeError: {cls}.{name} must be a
  plain function or @staticmethod, not @classmethod`, and a non-callable
  attribute raises `TypeError: {cls}.{name} must be callable`.
- **No inheritance.** Only `prefix` and `postfix` defined directly in the
  decorated class body are used. Define both in the class you decorate.

`@patch` stores the returned `Registration` on `cls._hlmod_patch_registration`
so you can close it manually.

## Composition versus plain `hook()`

hlmod composes every hook and every patch on one target into a **single
linear chain**, unlike C# Harmony, which keeps independent prefix, postfix and
transpiler lists. A patch's prefix+postfix pair occupies one slot at one
priority. What a skipping prefix cuts off is whatever sits at lower priority in
the chain: another patch, a plain `hook()`, or the original function, in
`(priority, registration order)`.

If a patch's prefix is at a higher priority than a plain `hook()` on the same
target and returns `False`, the plain hook does not run. If the plain `hook()`
is at the higher priority, it decides the patch's fate like any lower-priority
entry: `context.call_next(...)` runs the prefix/postfix pair, and
`context.call_original(...)` skips it.

:::note
Errors propagate like any hook error. A prefix that returns something other
than `None`, `False` or a `tuple` raises `TypeError`, which is annotated with
the function index and owning mod and surfaces as a catchable HL exception (see
[Mods, hooks and events](./mods-hooks-events.md)). It aborts the whole call,
not just that patch.
:::

`patch`, `prefix_hook` and `postfix_hook` accept the same `priority` and
`owner` keywords as `hook()`; unloading the owning mod removes the registration.

## See also

- [Mods, hooks and events](./mods-hooks-events.md) - the `hook()`/`register_hook`/`HookContext` chain that patches are built on.
- [Design philosophy](./design-philosophy.md) - why `modcore` favors thin Python sugar over new native mechanism.
