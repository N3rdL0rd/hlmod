import hxd.Res;

class HeapsFixture {
    @:keep
    static function loadPath(path: String): String {
        return Res.loader.load(path).toString();
    }

    @:keep
    static function signOf(path: String): Int {
        return Res.loader.fs.get(path).getSign();
    }

    static function main() {
        Res.initLocal();
        trace(loadPath("title.txt"));
        for (i in 0...3) hxd.Timer.update();
        trace("HEAPS_FIXTURE_OK");
    }
}
