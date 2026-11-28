package en;

class Hero extends Base {
	public var hp:Int = 10;

	public function new(hp:Int) {
		super();
		this.hp = hp;
	}

	override public function update(v:Int):Void {
		super.update(v);
		hp -= 1;
	}

	public function addF(id:String, ?noStats:Bool):Void {
		if (noStats == null)
			hp++;
		dx = dx + id.length;
	}

	public static function create():Hero {
		return new Hero(3);
	}
}
