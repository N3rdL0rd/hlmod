@:keep
class DynHolder {
    public var field:Dynamic;
    public function new() {}
    public function callField(a:Dynamic, b:Dynamic):Dynamic { return field(a, b); }
}

@:keep
class DynFixture {
    static var stored:Dynamic;

    static function check(ok:Bool, message:String):Void {
        if (!ok) throw message;
    }

    // Provided by Python: a plain callable returned as Dynamic; it answers the number of arguments it received.
    static function makeRecorder():Dynamic { return null; }
    static function makeFixed():Dynamic { return null; }
    static function makeFailing():Dynamic { return null; }
    static function makeGcProbe():Dynamic { return null; }
    static function pythonChecks():Void {}

    static function call0(f:Dynamic):Dynamic { return f(); }
    static function call1(f:Dynamic, a:Dynamic):Dynamic { return f(a); }
    static function call3(f:Dynamic, a:Dynamic, b:Dynamic, c:Dynamic):Dynamic { return f(a, b, c); }
    static function reflect(f:Dynamic, args:Array<Dynamic>):Dynamic { return Reflect.callMethod(null, f, args); }
    static function reflectN(f:Dynamic, n:Int):Dynamic { var a:Array<Dynamic> = [for (i in 0...n) i + 1]; return Reflect.callMethod(null, f, a); }
    static function mapN(f:Dynamic, n:Int):String { var a:Array<Dynamic> = [for (i in 0...n) i + 1]; return a.map(f).join(","); }
    static function mapAll(f:Dynamic, items:Array<Dynamic>):Array<Dynamic> { return items.map(f); }
    static function store(f:Dynamic):Void { stored = f; }
    static function callStored(a:Dynamic):Dynamic { return stored(a); }
    static function holder(f:Dynamic):DynHolder { var h = new DynHolder(); h.field = f; return h; }
    static function holderCall(h:DynHolder, a:Dynamic, b:Dynamic):Dynamic { return h.callField(a, b); }
    static function viaTyped(f:Dynamic, x:Int):Int { var g:Int->Int = f; return g(x); }
    static function typedParam(g:Int->Int, x:Int):Int { return g(x); }
    static function isFunction(f:Dynamic):Bool { return Reflect.isFunction(f); }
    static function guarded(f:Dynamic):String {
        try { f(1); return "no exception"; } catch (e:Dynamic) { return "caught:" + Std.string(e); }
    }

    // Haxe closures received from Python as Dynamic.
    static function makeVarArgs():Dynamic { return Reflect.makeVarArgs(function(args:Array<Dynamic>):Dynamic { return args.length + ":" + args.join(","); }); }
    static function makeFixed2():Dynamic { return function(a:Int, b:Int):Int { return a * 10 + b; }; }
    static function makeNone():Dynamic { return function():String { return "none"; }; }
    static function makeThrowing():Dynamic { return Reflect.makeVarArgs(function(args:Array<Dynamic>):Dynamic { throw "boom:" + args.length; }); }
    static function makeNullary():Dynamic { return Reflect.makeVarArgs(function(args:Array<Dynamic>):Dynamic { return null; }); }

    public static function run():Void {
        var rec:Dynamic = makeRecorder();
        check(isFunction(rec), "callback is not a function");
        check(call0(rec) == 0, "0 args");
        check(call1(rec, 7) == 1, "1 arg");
        check(call3(rec, 1, 2.5, "x") == 3, "3 args");
        check(reflect(rec, [1, 2.5, "x", null, true]) == 5, "callMethod 5 args");
        check(reflect(rec, []) == 0, "callMethod 0 args");
        var mapped = mapAll(rec, [10, 20, 30]);
        check(mapped.length == 3 && mapped[0] == 1 && mapped[2] == 1, "Array.map");
        store(rec);
        check(callStored("late") == 1, "stored Dynamic field");
        var h = holder(rec);
        check(h.callField(1, 2) == 2, "object Dynamic field");
        check(viaTyped(rec, 5) == 1, "Dynamic cast to a typed Int->Int");
        check(typedParam(rec, 5) == 1, "typed Int->Int parameter");

        var fixed:Dynamic = makeFixed();
        check(call3(fixed, "a", 2, 3) == "a:2", "arity-2 closure ignores extra args");
        check(reflect(fixed, [4, 5]) == "4:5", "arity-2 callMethod");
        var raised = false;
        try { call1(fixed, 1); } catch (e:Dynamic) { raised = true; }
        check(raised, "arity-2 closure called with one argument must fail");

        var failing:Dynamic = makeFailing();
        var message = guarded(failing);
        check(message.indexOf("caught:") == 0 && message.indexOf("ValueError") >= 0 && message.indexOf("py-boom") >= 0, "Python exception in callback: " + message);

        var probe:Dynamic = makeGcProbe();
        store(probe);
        pythonChecks();
        check(callStored(1) == "probe:1", "callback not retained by the Haxe side");
        Sys.println("DYN_FIXTURE_OK");
    }
}
