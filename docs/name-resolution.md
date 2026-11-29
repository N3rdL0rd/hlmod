---
sidebar_position: 11
---

# Resolving names to indices

`hlmod.findex_for_name("$Class.method")` resolves a bytecode function; the
companion `hlmod.type_index_for_name("Class")` resolves an obj/struct/enum
type, for `alloc_obj`, `create_subclass`, `enum_new`, and anywhere else a type
index is needed. `hlmod.native_findex(lib, name)` does the same for
`@:hlNative` declarations, which live in their own table.

Function and type indices are positions in arrays the Haxe compiler built for
one particular build. Adding a method to an unrelated class or changing the
compiler version can shift every index after that point, so a mod that
hardcodes `hlmod.call(4821, args)` can silently call something else after a
game update. A name stays valid for as long as the class and method keep it.

## Name formats

`findex_for_name` matches `"<class name>.<method name>"`. Functions without an
owning type or a name (anonymous closures, mostly) cannot be resolved this way.
A miss raises `NameError: No such function!`.

Static methods live on a companion type named `$ClassName`, so
`"$BridgeBase.staticCompute"` resolves the *static* `staticCompute`, while
`"BridgeBase.compute"` resolves an *instance* method defined directly on
`BridgeBase`.

`type_index_for_name` matches the exact name of an object, struct or enum
type; it is the same name `inspect_native(...)["name"]` reports. If you are not
sure what a class is called in bytecode (nested types and Haxe naming quirks
can differ from what you would guess), inspect a live instance. A miss raises
`KeyError`, not `NameError`.

`native_findex(lib, name)` matches the library string and the native's name,
the two arguments of Haxe's `@:hlNative(lib, name)`. A miss raises `KeyError`.

All three raise `RuntimeError: hlmod is not initialized.` if called before
hlmod is initialized; mods only run after initialization, so this does not
occur inside a mod.

## Using it

`modcore.hook()`/`register_hook()` accept a name string directly and resolve it
for you:

```python
from modcore import hook

@hook("$BridgeFixture.compute")
def on_compute(context, delta):
    return context.call_next(delta) + 1
```

The generated stub classes in `stubs/` resolve static methods lazily on first
call and cache the result. Use the raw functions where a findex or type index is
needed directly: `call`, the lower-level form of `register_hook`, or the
allocation and enum APIs:

```python
import hlmod

# Resolving a static method and calling it directly.
compute = hlmod.findex_for_name("$BridgeBase.staticCompute")
result = hlmod.call(compute, (5,))

# Resolving an enum type to build one of its cases by hand.
choice_type = hlmod.type_index_for_name("ValueChoice")
# ValueChoice's constructors, in declaration order: Empty, Payload, Nested.
payload = hlmod.enum_new(choice_type, 1, (42, "hello"))

# Resolving a native and hooking it - see ./native-hooks.md.
frozen = hlmod.native_findex("std", "sys_time")
hlmod.register_hook(frozen, lambda native_context: 0.0)
```

:::note
Enum constructor indices are not resolved by name. `enum_new`'s
`constructor_index` is positional, matching declaration order in the source;
`inspect_native` on an existing instance of the enum (or on the type itself)
shows that order.
:::

## See also

- [Hooking native functions](./native-hooks.md) - hooking the findex `native_findex` returns.
- [Python subclasses and native values](./subclassing.md) - `create_subclass`
  and friends, the usual consumers of `type_index_for_name`.
