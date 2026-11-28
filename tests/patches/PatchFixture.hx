// Targets for the pre-launch bytecode patch tests: small, static, and kept
// so dead-code elimination cannot remove them.
@:keep
class Calc {
    public static function compute(a: Int, b: Int): Int {
        return a + b;
    }

    public static function other(a: Int): Int {
        return a * 2;
    }
}

// Targets for op-level (`mode: edit`) patches.
@:keep
class Edit {
    public static var notes = 0;

    public static function note(a: Int): Void {
        notes += a;
    }

    public static function scale(a: Int): Int {
        return a * 10 + 3;
    }

    public static function helperA(a: Int): Int {
        return a + 1;
    }

    public static function helperB(a: Int): Int {
        return a + 100;
    }

    public static function twice(a: Int): Int {
        return helperA(a) + 1;
    }

    public static function sign(a: Int): Int {
        if (a < 0) return -1;
        if (a == 0) return 0;
        return 1;
    }

    public static function pair(a: Int): Int {
        var x = a + 11;
        var y = a * 7;
        return x + y;
    }

    // `drift` and `drift2` differ between the original and the -D UPDATED build in an op the
    // patches do not depend on.
    public static function drift(a: Int): Int {
        var base = a * 10;
        #if UPDATED
        var extra = a - 3 - 1;
        #else
        var extra = a - 2;
        #end
        return base + extra;
    }

    public static function drift2(a: Int): Int {
        var base = a * 20;
        #if UPDATED
        var extra = a - 3 - 1;
        #else
        var extra = a - 2;
        #end
        return base + extra;
    }
}

class PatchFixture {
    static function main(): Void {
        Sys.println("RESULT " + Calc.compute(6, 7) + " " + Calc.other(5));
        var signs = "" + Edit.sign(-5) + Edit.sign(0) + Edit.sign(9);
        Sys.println("EDIT " + Edit.scale(2) + " " + Edit.twice(5) + " " + signs + " " + Edit.notes + " " + Edit.pair(3)
            + " " + Edit.drift(4) + " " + Edit.drift2(4));
    }
}
