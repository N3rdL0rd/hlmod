import haxe.Int64;

@:keep
class Calculator {
    public static function add(a:Int, b:Int):Int {
        return a + b;
    }

    public static function multiply(a:Int, b:Int):Int {
        return a * b;
    }

    public static function negate(a:Int):Int {
        return -a;
    }

    public static function bump(r:hl.Ref<Int>):Void {
        r.set(r.get() + 1);
    }

    public static function bumped(start:Int):Int {
        var value = start;
        bump(value);
        return value;
    }

    public static function wide12(a0:Int, a1:Float, a2:Bool, a3:String, a4:Int64, a5:Calculator, ?a6:Int, a7:Float, a8:Int, a9:Bool, a10:String, a11:Int64):String {
        return ("" + a0) + "|" + ("" + a1) + "|" + ("" + a2) + "|" + a3 + "|" + ("" + a4) + "|" + a5.total + "|" + (a6 == null ? "null" : "" + a6) + "|" + ("" + a7) + "|" + ("" + a8) + "|" + ("" + a9) + "|" + a10 + "|" + ("" + a11);
    }

    public static function wide24(a0:Int, a1:Float, a2:Bool, a3:String, a4:Int64, a5:Calculator, ?a6:Int, a7:Float, a8:Int, a9:Bool, a10:String, a11:Int64, a12:Int, a13:Float, a14:Bool, a15:String, a16:Int64, a17:Calculator, ?a18:Int, a19:Float, a20:Int, a21:Bool, a22:String, a23:Int64):String {
        return ("" + a0) + "|" + ("" + a1) + "|" + ("" + a2) + "|" + a3 + "|" + ("" + a4) + "|" + a5.total + "|" + (a6 == null ? "null" : "" + a6) + "|" + ("" + a7) + "|" + ("" + a8) + "|" + ("" + a9) + "|" + a10 + "|" + ("" + a11) + "|" + ("" + a12) + "|" + ("" + a13) + "|" + ("" + a14) + "|" + a15 + "|" + ("" + a16) + "|" + a17.total + "|" + (a18 == null ? "null" : "" + a18) + "|" + ("" + a19) + "|" + ("" + a20) + "|" + ("" + a21) + "|" + a22 + "|" + ("" + a23);
    }

    public var total:Int;

    public function new(start:Int) {
        total = start;
    }

    public function accumulate(delta:Int):Int {
        total += delta;
        return total;
    }

    public function chained(value:Int):Int {
        return value;
    }
}

@:keep
class HarmonyFixture {
    static function verify():Void {
        throw "harmony fixture controller did not run";
    }

    static function checkWide():Void {
        var got12 = Calculator.wide12(1, 1.5, true, "s3", haxe.Int64.make(1, 4), new Calculator(5), null, 7.5, 25, false, "s10", haxe.Int64.make(1, 11));
        if (got12 != "<101|1.5|true|s3|4294967300|5|null|7.5|25|false|s10|4294967307>") throw "wide12: " + got12;
        var got24 = Calculator.wide24(1, 1.5, true, "s3", haxe.Int64.make(1, 4), new Calculator(5), null, 7.5, 25, false, "s10", haxe.Int64.make(1, 11), 37, 13.5, true, "s15", haxe.Int64.make(1, 16), new Calculator(17), null, 19.5, 61, false, "s22", haxe.Int64.make(1, 23));
        if (got24 != "<101|1.5|true|s3|4294967300|5|null|7.5|25|false|s10|4294967307|37|13.5|true|s15|4294967312|17|null|19.5|61|false|s22|4294967319>") throw "wide24: " + got24;
    }

    static function nativeTime():Float {
        return Sys.time();
    }

    static function main():Void {
        verify();
        checkWide();
        Sys.println("HARMONY_FIXTURE_OK");
    }
}
