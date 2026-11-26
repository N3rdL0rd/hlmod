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

class PatchFixture {
    static function main(): Void {
        Sys.println("RESULT " + Calc.compute(6, 7) + " " + Calc.other(5));
    }
}
