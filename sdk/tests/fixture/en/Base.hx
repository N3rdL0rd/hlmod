package en;

class Base {
	public var dx:Float = 0;
	public var name:String = "base";

	public function new() {}

	public function update(v:Int):Void {
		dx += v;
	}

	public function tick():Void {
		dx *= 0.5;
	}

	public static function boot(label:String):Int {
		return label.length;
	}
}
