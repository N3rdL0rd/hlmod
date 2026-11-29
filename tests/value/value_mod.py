MOD_INFO = {"id": "value_fixture", "dependencies": []}

import hlmod
from hlobj import HlCallable, HlDynObject, HlEnum, HlPtr, HlRef, inspect_native
from hlobj import HlBytes
from modcore import hook
from stubs import DynHolder, ValueChild

reference = None


def call(name, *args):
    return hlmod.call(hlmod.findex_for_name("$ValueFixture." + name), args)


def raises(error, function, *args):
    try:
        function(*args)
    except error:
        return
    raise AssertionError(f"Expected {error.__name__} from {function.__name__}")


@hook("$ValueFixture.pythonChecks")
def python_checks(context, choice, record, child):
    global reference
    assert isinstance(choice, HlEnum)
    assert choice.constructor_name == "Payload"
    assert choice.constructor_index == 1
    assert choice.parameters == (42, "native")
    assert call("echoChoice", choice) == choice
    metadata = inspect_native(choice)
    constructors = {entry["name"]: entry for entry in metadata["constructors"]}
    assert constructors["Payload"]["parameters"][0]["kind"] == "i32"
    assert constructors["Payload"]["parameters"][1]["name"] == "String"
    empty = HlEnum.create(choice.type_index, "Empty")
    assert empty.parameters == ()
    assert call("echoChoice", empty) == empty
    payload = HlEnum.create(choice.type_index, "Payload", 51, "python")
    assert call("echoChoice", payload).parameters == (51, "python")
    nested = HlEnum.create(choice.type_index, "Nested", payload)
    assert call("echoChoice", nested).parameters == (payload,)
    raises(TypeError, call, "echoChoice", call("makeOther"))
    raises(TypeError, HlEnum.create, choice.type_index, "Payload", "bad", "type")
    raises(TypeError, HlEnum.create, choice.type_index, "Payload", 5)
    raises(ValueError, HlEnum.create, choice.type_index, "Unknown")
    raises(TypeError, HlEnum, HlPtr(1, 18))

    assert isinstance(record, HlDynObject)
    assert record["count"] == 12
    assert record["nested"].parameters == (9, "nested")
    assert set(record) == {"count", "remove", "nested"}
    assert "count" in dir(record)
    snapshot = iter(record)
    record["later"] = 5
    assert "later" not in tuple(snapshot)
    record["count"] = "changed"
    del record["remove"]
    raises(KeyError, record.__getitem__, "remove")
    raises(KeyError, record.__delitem__, "remove")
    record["none"] = None
    assert record["none"] is None and "none" in record
    record["unicode_\u2603"] = 101
    assert record["unicode_\u2603"] == 101 and "unicode_\u2603" in tuple(record)
    raises(ValueError, record.__setitem__, "bad\0name", 1)
    record["callback"] = lambda value: value  # a plain callable becomes a variadic Dynamic closure
    assert record["callback"](34) == 34
    callback = call("makeCallback")
    assert isinstance(callback, HlCallable)
    record["callback"] = callback
    assert record["callback"](33) == 33
    created = HlDynObject()
    created["enum"] = payload
    created["child"] = record
    echoed = call("echoDynamic", created)
    assert echoed["enum"] == payload
    echoed["child"]["viaNested"] = 67
    assert record["viaNested"] == 67
    assert {entry["name"] for entry in inspect_native(record)["fields"]} == set(record)
    raises(TypeError, hlmod.dynobj_get, HlPtr(1, 16), "count")

    child_info = inspect_native(child)
    fields = {entry["name"]: entry for entry in child_info["fields"]}
    methods = {entry["name"]: entry for entry in child_info["methods"]}
    assert fields["inherited"]["index"] != fields["own"]["index"]
    assert fields["inherited"]["declaring_type_index"] != fields["own"]["declaring_type_index"]
    assert methods["inheritedMethod"]["arguments"][-1]["kind"] == "i32"
    assert methods["ownMethod"]["return_type"]["kind"] == "bool"
    assert hlmod.get_obj_field(child._hlmod_ptr, fields["inherited"]["index"]) == 17
    assert "inherited" in dir(child) and "inheritedMethod" in dir(child)
    raises(TypeError, inspect_native, HlPtr(1, 11))
    raises(IndexError, inspect_native, -1)

    assert hlmod.type_index_for_name("ValueChild") == child._hlmod_ptr.type_index
    raises(KeyError, hlmod.type_index_for_name, "NoSuchClassAtAll")

    writer = call("makeRefWriter")
    ref_type = inspect_native(writer)["arguments"][0]["type_index"]
    assert inspect_native(ref_type)["element_type"]["kind"] == "i32"
    reference = HlRef[int].create(ref_type, 73)
    assert reference.value == 73
    assert reference.element_type_index == inspect_native(ref_type)["element_type"]["type_index"]
    echoed_ref = call("echoRef", reference)
    echoed_ref.value = 82
    assert reference.value == 82
    assert writer(reference, 91) == 91 and reference.value == 91
    raises(TypeError, reference.__class__.value.fset, reference, "bad")
    raises(TypeError, call, "floatRef", reference)
    raises(TypeError, HlRef.create, choice.type_index, 1)
    raises(TypeError, hlmod.ref_get, HlPtr(1, 14))
    try:
        call("unsafeRef")
    except TypeError as error:
        assert "cannot be returned to Python" in str(error) and "hook the caller" in str(error), error
    else:
        raise AssertionError("a stack-backed reference escaped through a call result")
    native_bytes = call("makeBytes")
    assert isinstance(native_bytes, HlBytes)
    assert len(native_bytes) >= 4 and native_bytes.capacity >= 4
    assert native_bytes.read(0, 4) == b"\x01\x02\x03\x04"
    assert native_bytes[1] == 2 and native_bytes[0:2] == b"\x01\x02"
    native_bytes[0] = 9
    assert call("readByte", native_bytes, 0) == 9
    native_bytes[2:4] = b"\x07\x08"
    assert native_bytes.read(2, 2) == b"\x07\x08"
    raises(IndexError, native_bytes.read, 0, len(native_bytes) + 1)
    raises(IndexError, native_bytes.write, b"\x00", len(native_bytes))
    raises(ValueError, native_bytes.__setitem__, slice(0, 2), b"\x00")
    assert call("echoBytes", native_bytes) is not None
    # A plain Python buffer is copied into HL, so later edits are not shared.
    assert call("bytesTotal", bytearray(b"\x01\x02\x03"), 3) == 6
    assert call("bytesTotal", HlBytes.from_bytes(b"\x01\x02\x03"), 3) == 6
    created = HlBytes.create(4)
    assert len(created) == 4 and created.read() == b"\x00\x00\x00\x00"
    assert HlBytes.from_bytes("hi".encode("utf-16-le")).decode(length=4) == "hi"
    raises(TypeError, HlBytes, HlPtr(1, 8))
    reference.value = 73
    check_boxing()
    print("PYTHON_VALUE_CHECKS_OK", flush=True)


def check_boxing():
    """Plain values for `x:T = default` parameters (compiled as ref<T>) are boxed; real hl.Ref<T> ones are not."""
    assert call("defaultInt", None) == "int:5"
    assert call("defaultInt", 7) == "int:7" and call("defaultInt", -3) == "int:-3"
    assert call("defaultBool", None) == "bool:true" and call("defaultBool", False) == "bool:false"
    assert call("defaultFloat", None) == "float:1.5"
    assert call("defaultFloat", 2.5) == "float:2.5" and call("defaultFloat", 2) == "float:2"
    assert call("defaults", 3, "x", False) == "x/int:3/bool:false"
    assert call("defaults", None, "y", None) == "y/int:5/bool:true"
    # Null<T> (`?x:Int`) parameters take plain values as well.
    assert call("nullableInt", None) == "null" and call("nullableInt", 4) == "int:4"
    # Hand-boxed references keep working.
    ref_type = inspect_native(hlmod.function_type_index(hlmod.findex_for_name("$ValueFixture.defaultInt")))["arguments"][0]["type_index"]
    assert call("defaultInt", HlRef.create(ref_type, 9)) == "int:9"

    def refuses(fragments, *args):
        try:
            call(*args)
        except TypeError as error:
            for fragment in fragments:
                assert fragment in str(error), (fragment, str(error))
            return
        raise AssertionError(f"Expected TypeError from {args}")

    refuses(("defaultInt", "count", "ref<i32>", "str"), "defaultInt", "7")
    refuses(("defaultInt", "count", "int"), "defaultInt", 1.5)
    refuses(("defaultInt", "count"), "defaultInt", True)
    refuses(("defaultBool", "flag", "bool"), "defaultBool", 1)
    refuses(("defaults", "flag"), "defaults", 1, "x", "no")
    raises(OverflowError, call, "defaultInt", 2 ** 40)
    # A genuine hl.Ref<T> parameter still demands a reference.
    refuses(("readRef", "value", "by-reference", "HlRef"), "readRef", 5)
    assert call("readRef", HlRef.create(ref_type, 21)) == 21


@hook("$ValueFixture.gcChecks")
def gc_checks(context, child):
    ptr = child._hlmod_ptr
    assert hlmod.is_gc_ptr(ptr), "a freshly allocated native object must be GC-managed"
    assert hlmod.gc_memsize(ptr) > 0
    assert hlmod.gc_memsize(hlmod.array_new(3, [])) is not None
    before = hlmod.gc_stats()
    assert set(before) == {"total_allocated", "allocation_count", "current_memory"}
    assert before["allocation_count"] > 0
    # `child` is still reachable from the caller's own Haxe stack frame, so a
    # real collection here must not free it - reading its field afterwards
    # both proves that and exercises gc_major() actually running the GC
    # rather than being a no-op stub.
    hlmod.gc_major()
    assert child.own is True
    after = hlmod.gc_stats()
    assert after["total_allocated"] >= before["total_allocated"], "total_allocated must never decrease"
    hlmod.gc_enable(False)
    hlmod.gc_enable(True)
    print("PYTHON_GC_CHECKS_OK", flush=True)

@hook("$ValueFixture.pythonRef")
def python_ref(context):
    return reference


@hook("$ValueFixture.pythonBytes")
def python_bytes(context):
    return HlBytes.from_bytes(b"\x01\x02\x03")


@hook("$ValueFixture.pythonRefChecks")
def python_ref_checks(context, value):
    assert isinstance(value, HlRef)
    assert value.value == 81 and reference.value == 81
    value.value = 99
    assert reference.value == 99
    print("PYTHON_REF_CHECKS_OK", flush=True)


# --- Stack-backed references: lent to a hook for the duration of the native call ---
import threading

stale: list = []


def expired(proxy):
    for use in (lambda: proxy.value, lambda: setattr(proxy, "value", proxy.value),
                lambda: proxy.element_type_index, lambda: call("readRef", proxy)):
        try:
            use()
        except RuntimeError as error:
            assert "no longer valid" in str(error), error
        else:
            raise AssertionError("an expired stack reference must raise RuntimeError")


def on_other_thread(proxy):
    errors = []

    def use():
        try:
            proxy.value
        except RuntimeError as error:
            errors.append(str(error))

    worker = threading.Thread(target=use)
    worker.start()
    worker.join()
    assert errors and "thread" in errors[0], errors


@hook("$ValueFixture.stackInt")
def stack_int(context, r):
    assert isinstance(r, HlRef) and r.value == 5
    on_other_thread(r)
    assert call("readRef", r) == 5  # forwards the live pointer to another by-reference callee
    raises(TypeError, call, "echoDynamic", r)  # cannot be stored as a heap Dynamic
    r.value = 7
    stale.append(r)
    context.call_next(r)  # the original doubles the caller's slot through the same pointer
    assert r.value == 14


@hook("$ValueFixture.stackFloat")
def stack_float(context, r):
    assert r.value == 1.5
    r.value = 3.0
    stale.append(r)
    context.call_next(10.0)  # a temporary box: the original's write must not reach the caller
    assert r.value == 3.0
    box = HlRef.create(inspect_native(r)["type_index"], 20.0)
    context.call_next(box)  # a heap reference is passed as is and written through
    assert box.value == 20.5 and r.value == 3.0


stack_bool_calls = 0


@hook("$ValueFixture.stackBool", safe=False)
def stack_bool(context, r):
    global stack_bool_calls
    stack_bool_calls += 1
    stale.append(r)
    if stack_bool_calls == 1:
        assert r.value is False
        r.value = True
        raise ValueError("hook failure with a live stack reference")
    return context.call_next(r)  # a later call works normally after the failure


@hook("$ValueFixture.stackNest")
def stack_nest(context, depth, r):
    outer = list(stale_levels)
    for proxy in outer:
        assert proxy.value >= 1  # enclosing levels are still inside their call
    stale_levels.append(r)
    stale.append(r)
    try:
        return context.call_next(depth, r)
    finally:
        stale_levels.pop()


stale_levels: list = []


@hook("$ValueFixture.stackStale")
def stack_stale(context):
    assert len(stale) == 1 + 1 + 2 + 3, len(stale)
    for proxy in stale:
        expired(proxy)
    print("PYTHON_STALE_REFS_OK", flush=True)


# --- Calls with more than nine arguments, through every entry point ---
from stubs import WideHost, WideTag

KINDS = ("int", "float", "bool", "str", "int64", "tag", "nullable", "default")


def wide_args(count):
    """Canonical argument i of each kind; `expected` mirrors WideFixture's own rendering."""
    args, text = [], []
    for i in range(count):
        kind = KINDS[i % 8]
        if kind == "int": value = rendered = i * 3 + 1
        elif kind == "float": value = i + 0.25; rendered = value
        elif kind == "bool": value = i % 2 == 0; rendered = "true" if value else "false"
        elif kind == "str": value = rendered = f"s{i}"
        elif kind == "int64": value = rendered = (1 << 32) + i
        elif kind == "tag": value = WideTag(f"t{i}"); rendered = f"t{i}"
        elif kind == "nullable": value = None if i % 4 == 2 else i; rendered = "null" if value is None else i
        else: value = rendered = i
        args.append(value)
        text.append(str(rendered))
    return args, "|".join(text)


def wide_checks():
    for count in (10, 12, 16, 24):
        args, expected = wide_args(count)
        wide = f"$WideFixture.wide{count}"
        assert hlmod.call(hlmod.findex_for_name(wide), tuple(args)) == expected, count
        # Defaulted and nullable parameters accept None.
        none_args = list(args)
        none_args[7] = None
        none_args[6] = None
        parts = expected.split("|")
        parts[6] = "null"
        parts[7] = "5"
        assert hlmod.call(hlmod.findex_for_name(wide), tuple(none_args)) == "|".join(parts), count
        # Static function and the closure that wraps it.
        closure = call_wide(f"closure{count}")
        assert isinstance(closure, HlCallable)
        assert closure(*args) == expected
        # Constructor with twelve arguments, then instance methods through the proxy.
        host_args, host_text = wide_args(12)
        host = WideHost(*host_args)
        method = getattr(host, f"method{count}")
        assert method(*args) == f"{host_text}#{expected}", count
        # A closure that carries a bound receiver.
        bound = call_wide(f"bound{count}", host)
        assert bound(*args) == f"{host_text}#{expected}", count
        # Python callbacks with this many arguments, invoked from Haxe.
        invoke = hlmod.findex_for_name(f"$WideFixture.invoke{count}")
        signature = inspect_native(hlmod.function_type_index(invoke))["arguments"][0]["type_index"]
        seen = []

        def forward(*received, _count=count):
            seen.append(len(received))
            return hlmod.call(hlmod.findex_for_name(f"$WideFixture.wide{_count}"), received)

        callback = HlCallable(hlmod.make_callback(forward, signature))
        assert call_wide(f"invoke{count}", callback) == expected, count
        assert seen == [count], seen
        assert callback(*args) == expected
    # The limit is large but finite, and the error names the target.
    raises(TypeError, hlmod.call, hlmod.findex_for_name("$WideFixture.wide10"), tuple(wide_args(9)[0]))
    print("WIDE_CALL_CHECKS_OK", flush=True)


def call_wide(name, *args):
    return hlmod.call(hlmod.findex_for_name("$WideFixture." + name), args)


@hook("$ValueFixture.wideChecks")
def wide_checks_hook(context):
    wide_checks()


# --- Dynamic-typed callbacks ---------------------------------------------------
import gc
import weakref

recorded = []
probe_ref = None


def dyn_call(name, *args):
    return hlmod.call(hlmod.findex_for_name("$DynFixture." + name), args)


def record(*args):
    recorded.append(args)
    return len(args)


@hook("$DynFixture.makeRecorder")
def make_recorder(context):
    return record  # a plain callable returned where Haxe expects Dynamic


@hook("$DynFixture.makeFixed")
def make_fixed(context):
    return HlCallable(hlmod.make_dynamic_callback(lambda a, b: f"{a}:{b}", arity=2))


@hook("$DynFixture.makeFailing")
def make_failing(context):
    def fail(*args):
        raise ValueError("py-boom")
    return fail


@hook("$DynFixture.makeGcProbe")
def make_gc_probe(context):
    global probe_ref

    def probe(value):
        return f"probe:{value}"

    probe_ref = weakref.ref(probe)
    return probe  # the only strong Python reference ends with this frame


def dynamic_python_checks():
    # Native callers delivered boxed Dynamic values of varying types.
    assert recorded[0] == (), recorded[0]
    assert recorded[1] == (7,)
    assert recorded[2] == (1, 2.5, "x")
    assert recorded[3] == (1, 2.5, "x", None, True), recorded[3]
    assert recorded[4] == ()
    assert recorded[5:8] == [(10,), (20,), (30,)], recorded[5:8]
    assert recorded[8] == ("late",)
    assert recorded[9] == (1, 2)
    assert [type(v) for v in recorded[3]] == [int, float, str, type(None), bool]

    # The probe lost its last Python reference; only the Haxe static keeps it.
    for _ in range(3):
        gc.collect()
        hlmod.gc_major()
    assert probe_ref() is not None, "HL-held callback was collected with its Python callable"

    # Calling Haxe closures typed Dynamic from Python, with any argument count.
    varargs = dyn_call("makeVarArgs")
    assert isinstance(varargs, HlCallable)
    assert varargs() == "0:"
    assert varargs(1) == "1:1"
    assert varargs(1, 2.5, "x", None, True) == "5:1,2.5,x,null,true", varargs(1, 2.5, "x", None, True)
    assert varargs(*range(20)).startswith("20:0,1,2")
    assert dyn_call("makeNullary")(1, 2) is None
    assert dyn_call("makeFixed2")(4, 5) == 45
    assert dyn_call("makeNone")() == "none"
    raises(TypeError, dyn_call("makeFixed2"), 1)
    try:
        dyn_call("makeThrowing")(1, 2)
    except RuntimeError as error:
        assert "boom:2" in str(error), error
    else:
        raise AssertionError("Haxe exception from a variadic closure must raise")

    # Python callables converted automatically wherever the parameter is Dynamic.
    before = len(recorded)
    assert dyn_call("call3", record, 1, 2.5, "x") == 3
    assert recorded[before] == (1, 2.5, "x")
    assert dyn_call("reflectN", lambda *a: sum(a), 3) == 6
    assert dyn_call("reflectN", lambda: "no args", 0) == "no args"
    seen = dyn_call("mapN", lambda x: x * 2, 3)
    assert seen == "2,4,6", seen
    # ... and it still works as a typed Int->Int through Dynamic.
    assert dyn_call("viaTyped", lambda x: x + 1, 41) == 42
    assert dyn_call("typedParam", lambda x: x + 1, 41) == 42
    # An explicit callback is the same closure type the automatic path produces.
    explicit = hlmod.make_dynamic_callback(lambda *a: len(a))
    assert dyn_call("call3", explicit, 1, 2, 3) == 3
    assert HlCallable(explicit)(1, 2, 3, 4) == 4
    assert dyn_call("isFunction", explicit) is True
    holder = dyn_call("holder", None)
    holder.field = lambda a, b: a + b  # native Dynamic field set through the proxy
    assert dyn_call("holderCall", holder, 20, 22) == 42
    # Python callbacks may call back into Haxe and return other native values.
    assert dyn_call("call1", lambda f: dyn_call("call1", f, 3) + 1, record) == 2
    # An error in a callback becomes a catchable Haxe exception, seen from Python as RuntimeError.
    def bad(*args):
        raise KeyError("py-bad")
    try:
        dyn_call("call1", bad, 1)
    except RuntimeError as error:
        assert "KeyError" in str(error) and "py-bad" in str(error), error
    else:
        raise AssertionError("callback exception must reach the Haxe caller")
    assert "py-bad" in dyn_call("guarded", bad)
    raises(ValueError, hlmod.make_dynamic_callback, record, -1)
    raises(TypeError, hlmod.make_dynamic_callback, 5)
    print("DYN_PYTHON_CHECKS_OK", flush=True)


@hook("$DynFixture.pythonChecks")
def dynamic_python_checks_hook(context):
    dynamic_python_checks()
