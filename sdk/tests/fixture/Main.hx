import en.Hero;

enum Color {
	Red;
	Green(v:Int);
}

class Main {
	static var WEAPONS = ["NunchuckPan", "Sword", "NunchuckPan"];

	static function pick(i:Int):String {
		return WEAPONS[i];
	}

	static function main() {
		var h = Hero.create();
		h.update(1);
		h.addF("x");
		Main.pick(0);
		Sys.println(en.Base.boot("NunchuckPan") + (switch Green(2) { case Red: 1; case Green(v): v; }));
		Sys.println(Main.pick(2));
	}
}
