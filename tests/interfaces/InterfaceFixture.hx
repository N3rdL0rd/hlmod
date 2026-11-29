interface Greeter {
    function greet(name: String): String;
    function shout(name: String): String;
}

// Implements Greeter for real, so the *existing* override path (a Python
// subclass overriding an already-declared ancestor method) keeps composing
// correctly alongside brand-new interface-only methods below.
class NativeGreeter implements Greeter {
    public function new() {}
    public function greet(name: String): String {
        return "native-hi " + name;
    }
    public function shout(name: String): String {
        return "native-hello " + name.toUpperCase();
    }
}

// Deliberately does NOT implement Greeter and declares no greet()/shout()
// methods at all - the "brand-new interface method" case, not an override.
class PlainBase {
    public var tag: Int;
    public function new() {
        tag = 42;
    }
}

// A method with a by-reference parameter: the compiler passes the caller's
// local variable by pointer, so a Python override receives a call-scoped HlRef.
class RefBox {
    public function new() {}
    public function bump(slot: hl.Ref<Int>, by: Int): Int {
        slot.set(slot.get() + by);
        return slot.get();
    }
}

class InterfaceFixture {
    @:keep
    static function callBump(box: RefBox, start: Int, by: Int): Int {
        var local = start;
        var returned = box.bump(local, by);
        return local * 1000 + returned;
    }

    @:keep
    static function callBumpCatching(box: RefBox, start: Int): Int {
        var local = start;
        try { box.bump(local, 1); } catch (e: Dynamic) { return -local; }
        return local;
    }

    @:keep
    static function callThrough(g: Greeter, name: String): String {
        return g.greet(name) + "/" + g.shout(name);
    }

    static function main() {
        var native = new NativeGreeter();
        trace(callThrough(native, "vanilla"));
        trace("INTERFACE_FIXTURE_OK");
    }
}
