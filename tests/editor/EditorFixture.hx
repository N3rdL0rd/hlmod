@:keep
class BridgeBase {
    public var value:Int;
    public var peer:BridgeBase;
    public var values:hl.NativeArray<Int>;
    public static var total:Int = 1;

    public function new(value:Int) {
        this.value = value;
        this.values = new hl.NativeArray<Int>(1);
        this.values[0] = value;
    }

    public function compute(delta:Int):Int { return value + delta; }
    public dynamic function changeable(delta:Int):Int { return value + delta; }
    public function nullable(value:Null<Int>):Null<Int> { return value; }
    public function array():hl.NativeArray<Int> { return values; }
    public static function twice(value:Int):Int { return value * 2; }
}

@:keep
class BridgeChild extends BridgeBase {
    public function new(value:Int) { super(value); }
    override public function compute(delta:Int):Int { return super.compute(delta) * 2; }
}

typedef Point = { var x:Int; var y:Int; }

@:keep
class Shapes {
    public var origin:Point;
    public var tags:Array<String>;
    public var onDone:(Int, String) -> Bool;
    public var anything:Dynamic;

    public function new(origin:Point) {
        this.origin = origin;
        this.tags = [];
        this.onDone = function(i:Int, s:String) return i > 0;
    }

    public function move(to:Point, finished:(Int) -> Void):{ var x:Int; var y:Int; var label:String; } {
        finished(to.x);
        return { x: to.x, y: to.y, label: "moved" };
    }

    public function scale(factor:Int = 2, flag:Bool = false, ?name:String, ?ratio:Float):Int {
        return flag ? factor * 2 : factor;
    }

    public function bump(counter:hl.Ref<Int>):Void { counter.set(counter.get() + 1); }
    public function maybe(f:Null<Float>):Null<Float> { return f; }
    public function onEvent(callback:Dynamic):Void { callback(1); }
    public function names():Array<String> { return tags; }
}

@:keep
class EditorFixture {
    static function main():Void {
        var value = new BridgeChild(1);
        var shapes = new Shapes({ x: 1, y: 2 });
        shapes.move({ x: 3, y: 4 }, function(i) {});
        var c = 0;
        shapes.bump(c);
        shapes.scale(); shapes.maybe(null); shapes.onEvent(function(i) {}); shapes.names();
        if (value.compute(1) != 4) throw "bad editor fixture";
        Sys.println("EDITOR_FIXTURE_OK");
    }
}
