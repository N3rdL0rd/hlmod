---
sidebar_position: 15
---

# Python subclasses and native values

Generated object stubs are real Python classes. Subclass one and the subclass becomes a native HL type: HL method calls reach your Python overrides.

```python
from stubs import BridgeBase

class Offset(BridgeBase):
    def __init__(self, value: int):
        super().__init__(value)  # Runs the native constructor on this instance.
        self.offset = 100       # Python-only state.

    def compute(self, delta: int) -> int:
        return super().compute(delta) + self.offset

obj = Offset(10)
obj.value = 20                  # Writes the inherited native field.
```

Passing `obj` to a compatible HL parameter passes a native subtype. HL method
calls reach its Python overrides; returning it through a base-class or `Dynamic`
value recovers the original Python instance, including Python-only state. Native
instances of the base class are unaffected. Wrapping an existing native object
does not run Python `__init__`. Ordinary Python mixins are supported, but multiple
native bases are rejected.

Native fields keep their HL layout and types. New Python attributes are not new
HL fields; class defaults/properties that shadow native data fields are rejected.
Native dynamic-method fields are live: assigning a compatible Python callable
changes subsequent calls from both languages. Explicit base calls and `super()`
still execute the selected base implementation. Calls already inlined by Haxe
cannot be intercepted after compilation.

## Implementing a Haxe interface

`implements=` gives a Python subclass new methods that satisfy a Haxe `interface`, when the native base class does not declare that interface.

```python
from stubs import PlainBase

class PyGreeter(PlainBase, implements=[greeter_type]):
    def greet(self, name):
        return "hi " + name

    def shout(self, name):
        return "hello " + name.upper()
```

`greeter_type` is the bytecode type index of a Haxe `interface Greeter` that `PlainBase` never mentions. Entries in `implements` are a raw type index or another subclass's `_hl_type_index`. Methods your class body defines that match the interface's non-static methods become part of the native type.

A `PyGreeter` instance can be passed anywhere Haxe code expects a `Greeter`, including interface-typed fields and parameters. Multiple instances dispatch independently, and a method raising in Python propagates as an ordinary catchable HL exception.

`implements=` only adds methods and still needs exactly one native base class; without one it raises `TypeError`.

## Overriding a live `dynamic` field without subclassing

Haxe's `dynamic function` methods are stored as a closure field, so they can be swapped at runtime without a subclass. Given a Haxe class with a field declared this way:

```haxe
public dynamic function changeable(delta:Int):Int {
    return value + delta + 500;
}
```

Python code holding a compatible instance can assign a plain callable to the attribute:

```python
from stubs import BridgeBase

mutable = BridgeBase(9)
assert mutable.changeable(1) == 510           # the native implementation

mutable.changeable = lambda delta: delta * 7  # swap the closure in place
assert mutable.changeable(2) == 14
```

The assignment installs a real HL closure, so Haxe code elsewhere in the game that calls `mutable.changeable(3)` on this object gets your lambda's answer too. Reading the attribute returns the closure installed right now.

This changes one field on the instances you assign it to, and only for members Haxe declared `dynamic`. Overriding an ordinary virtual method needs a subclass.

## Callbacks for `Dynamic` parameters

Many game APIs take a callback typed `Dynamic` (`h2d.Console.addCommand`'s
`callb`, option-widget callbacks, `haxe.Timer.delay`, event listeners). Haxe
passes any closure there and the callee decides how to call it later: directly
(`f(1, 2)`, which HashLink compiles to a dynamic call with every argument boxed),
through `Reflect.callMethod`, `Array.map`, or after casting it to a typed
function. A hand-picked function type only works if it matches that eventual call.

Pass a plain Python callable and hlmod does the right thing:

```python
hlmod.call(findex_for_add_command, (console, "hello", "say hello", args, lambda *a: print(a)))
widget.callback = lambda value: print(value)    # a `Dynamic` field
```

Whatever the caller passes (0, 1, 3 or 20 arguments, ints, floats, bools, strings, objects, `null`) arrives as Python values in `*args` (`int`, `float`, `bool`, `str`, native proxies, `None`), and the return value is converted back to `Dynamic`, so a callback may return `None`, a number, a string or a native object. Python's own signature decides what is acceptable: too few arguments raise `TypeError` in the callback (see the error policy below). The closure also survives being cast by Haxe to a typed function (`var g:Int->Int = f`).

Explicit forms:

- `hlmod.make_dynamic_callback(fn)` returns the closure as an `HlPtr`
  (wrap it with `HlCallable`, or pass it anywhere a `Dynamic` is expected).
- `hlmod.make_dynamic_callback(fn, arity=2)` builds a closure with exactly
  `arity` `Dynamic` parameters instead, for callees that inspect a closure's
  argument count (`hl.Type.getArgsCount`) or cast it to a typed function of that
  arity: calling it with fewer arguments fails like any Haxe call (`Missing
  arguments`); extra arguments are dropped, as Haxe does.
- `hlmod.make_callback(fn, type_index)` stays available for an exact typed
  signature (a particular `Int->String`, or unboxed values).

The lifetime rules are those of `make_callback`: the Python callable stays
alive for as long as HL can reach the closure, even after Python drops its
last reference. An exception in the callback follows the uncaught-error policy
(a catchable HL exception, `Python callback: Traceback ...`; see
[known issues](known-issues.md#uncaught-python-errors-inside-the-game)).

The converse works too. A closure Python receives as `Dynamic` is an
`HlCallable`; calling it needs no signature, whatever its kind. Closures built
by `Reflect.makeVarArgs` (hscript function values, scripted callbacks) report
`nargs == -1`: `proxy(*args)` boxes each argument as `Dynamic`, calls through
HashLink's dynamic call machinery and returns the result as a Python value.
Typed closures keep their strict arity and per-argument conversion.

## Conversion and ownership rules

These are the rules for values crossing between HL and Python. Every conversion follows an exact rule or raises.

- Native object, virtual, closure, and array wrappers carry their actual HL type
  and keep their native allocations alive. HL-held Python objects and callbacks
  retain their Python state; unreachable cross-runtime cycles are collected.
- `None` represents null pointer/nullable values, not scalar zero. Pointer-value
  annotations include `None`, since bytecode does not retain non-null guarantees.
- Integers are range-checked, including signed 64-bit values. `Bool` requires a
  Python `bool`. Strings preserve UTF-16 contents, embedded NULs, and leading BOM
  characters. Incompatible object and closure types raise `TypeError`.
- A primitive parameter with a default value (`x:Int = 5`) accepts a plain `bool`,
  `int` or `float` (or `None`) in a native call. `Null<T>`/`?x:Int`
  parameters take plain values too. Hand-built `HlRef`s still work. A by-reference
  `hl.Ref<T>` parameter refuses a plain value with a `TypeError` naming the
  function, parameter and expected type: pass an `HlRef` there. An override
  receives such a parameter as a call-scoped `HlRef` over the caller's variable
  (see [By-reference parameters](./mods-hooks-events.md#by-reference-parameters)).
- `HlArray` is a live native-array proxy, not a copied Python list. Its indexing
  reads/writes native storage; `HlArray.create(type_index, values)` creates
  an array with an explicit element type. Plain lists are not implicitly cast to
  HL native arrays: an `HARRAY` signature does not encode its element type.
- Python callables become typed HL closures when the receiving signature is
  known (a function-typed parameter or field: no type index needed). Passed where
  the parameter is `Dynamic` (a `dyn` parameter, field, hook return value or
  `HlDynObject` entry) they become a variadic closure; see
  [Callbacks for `Dynamic` parameters](#callbacks-for-dynamic-parameters).
  Python callback exceptions become catchable HL exceptions; HL exceptions in
  calls from Python become `RuntimeError`.
- Raw `HlPtr(address, kind)` values are opaque and untrusted. Integer addresses
  and untrusted pointers cannot be used as typed objects, arrays, or closures.
- `HlEnum`, `HlDynObject`, `HlRef[T]` and `HlBytes` wrap native enums, dynamic
  records, references and byte buffers; `inspect_native` reports real runtime
  fields, methods and enum constructors. Abstracts stay opaque `HlPtr` values by
  design. Packed/GUID values and unsupported struct/callback layouts raise
  explicit errors rather than guessing memory layout.
- Enum values compare structurally, like `Type.enumEq`: HL shares pointers only
  for compiler-created constants. Constructor *parameter names* are absent from
  bytecode, so parameters are positional.
- `HlBytes` bounds every read and write by the buffer's real allocation. HL
  bytes carry no length, so a wrapper knows its length only when Python
  allocated it, otherwise it reports the allocation size; buffers HL never
  allocated have no discoverable size and stay unreadable. Passing `bytes`
  where HL expects `hl.Bytes` copies into a GC-owned buffer, so pass `HlBytes`
  when both sides must share storage.
- Calls through HL's dynamic dispatcher accept at most 64 arguments, counting
  a bound receiver; a larger call raises `ValueError` naming the function. Native fields/static globals still follow HL initialization:
  import-time static reads may expose default values before Haxe initialization.

## Subclass instances and the game's saves

When the game saves an object that is a Python subclass instance (for example a
subclass of `InventItem` placed in the hero's inventory), the save contains the
native base class: the Python-only state is not written, and loading the save
produces a plain base-class object. The save itself stays valid and loads without
a mod. State that must survive a reload can be declared with
[`dcmod.persist`](./dcmod-persist.md) (stored in [`dcmod.saves`](./dcmod.md#per-slot-mod-data-dcmodsaves)
and given back to the object your code creates for the same item). [hxbit and subclasses](./contributing/hxbit-and-subclasses.md)
lists the details.

## See also

- [Design philosophy](./design-philosophy.md)
- [Hooking native functions](./native-hooks.md) - the sibling mechanism for
  intercepting code that has no Python subclass to override in the first place.
- [Editor support](./editor-support.md) - how the generated `.pyi` stubs make
  subclass constructors, overrides, and field types type-check correctly.
