MOD_INFO = {"id": "interface_fixture", "dependencies": []}

import hlmod
from stubs import NativeGreeter, PlainBase, RefBox


def call(name, *args):
    return hlmod.call(hlmod.findex_for_name("$InterfaceFixture." + name), args)


def raises(error, function, *args):
    try:
        function(*args)
    except error:
        return
    raise AssertionError(f"Expected {error!r} from {function.__name__}")


def initialize():
    call_through = hlmod.findex_for_name("$InterfaceFixture.callThrough")
    call_through_type = hlmod.function_type_index(call_through)
    info = hlmod.inspect_native(call_through_type)
    greeter_type = info["arguments"][0]["type_index"]

    # The existing override path still works: a Python subclass of a class
    # that genuinely implements Greeter overrides its real ancestor methods.
    class PythonGreeter(NativeGreeter):
        def greet(self, name):
            return "py-hi " + name

        def shout(self, name):
            return "py-hello " + name.upper()

    overridden = PythonGreeter()
    assert call("callThrough", overridden, "world") == "py-hi world/py-hello WORLD"
    print("OVERRIDE_PATH_OK", flush=True)

    # The new path: PlainBase declares no greet()/shout() at all, so these
    # are brand-new native proto entries synthesized from the Greeter
    # interface, not overrides of anything.
    class PyGreeter(PlainBase, implements=[greeter_type]):
        def greet(self, name):
            return "new-hi " + name

        def shout(self, name):
            return "new-hello " + name.upper()

    instance = PyGreeter()
    result = hlmod.call(call_through, (instance, "world"))
    assert result == "new-hi world/new-hello WORLD", result
    print("NEW_INTERFACE_METHOD_OK", flush=True)

    # A second instance of the same synthesized type dispatches independently.
    second = PyGreeter()
    result2 = hlmod.call(call_through, (second, "again"))
    assert result2 == "new-hi again/new-hello AGAIN", result2
    print("SECOND_INSTANCE_OK", flush=True)

    # A synthesized interface method's Python side can still raise, and it
    # propagates as a catchable HL exception, same as any other hook/override.
    class RaisingGreeter(PlainBase, implements=[greeter_type]):
        def greet(self, name):
            raise ValueError("intentional")

        def shout(self, name):
            return name

    raises(Exception, hlmod.call, call_through, (RaisingGreeter(), "x"))
    print("EXCEPTION_PROPAGATION_OK", flush=True)

    check_reference_overrides()
    print("INTERFACE_MOD_OK", flush=True)


def check_reference_overrides():
    kept = []

    class WritingBox(RefBox):
        def bump(self, slot, by):
            assert type(slot).__name__ == "HlRef", type(slot)
            slot.value = slot.value + by * 10
            return slot.value + 1

    # A write through the reference reaches the Haxe caller's local variable.
    assert call("callBump", WritingBox(), 3, 2) == 23 * 1000 + 24
    assert call("callBump", WritingBox(), 3, 2) == 23 * 1000 + 24

    class KeepingBox(RefBox):
        def bump(self, slot, by):
            kept.append(slot)
            return 0

    call("callBump", KeepingBox(), 1, 1)
    # The reference is dead once the override returned.
    try:
        kept[0].value
    except RuntimeError as error:
        assert "no longer valid" in str(error), error
    else:
        raise AssertionError("stored stack reference stayed valid")
    try:
        kept[0].value = 5
    except RuntimeError:
        pass
    else:
        raise AssertionError("stored stack reference accepted a write")

    class RaisingBox(RefBox):
        def bump(self, slot, by):
            slot.value = 77
            kept.append(slot)
            raise ValueError("override failed")

    # A Python exception reaches Haxe as a catchable exception, the earlier write
    # is visible, and the reference is dead afterwards.
    assert call("callBumpCatching", RaisingBox(), 1) == -77
    try:
        kept[-1].value
    except RuntimeError:
        pass
    else:
        raise AssertionError("reference stayed valid after the override raised")

    class NestingBox(RefBox):
        def bump(self, slot, by):
            if by > 0:
                inner = call("callBump", NestingBox(), slot.value, by - 1)
                slot.value = inner // 1000 + 100
            return slot.value

    # Re-entrant calls each receive their own reference; the outer one stays valid.
    assert call("callBump", NestingBox(), 5, 1) == 105 * 1000 + 105

    class EscapingBox(RefBox):
        def bump(self, slot, by):
            hlmod.call(hlmod.findex_for_name("$InterfaceFixture.callBump"), (RefBox(), 1, 1))
            return slot.value

    assert call("callBump", EscapingBox(), 9, 0) == 9 * 1000 + 9
    print("REFERENCE_OVERRIDE_OK", flush=True)
