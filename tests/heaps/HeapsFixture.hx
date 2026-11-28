import hxd.Res;
import hxd.fs.FileEntry;

// Every `@:keep` function below is called from heaps_overlay_mod.py; each one
// reads a resource the way one of Dead Cells' loaders does (whole bytes,
// the entry's own open/read stream, `FileInput`, directory iteration...).
class HeapsFixture {
    @:keep
    static function loadPath(path: String): String {
        return Res.loader.load(path).toString();
    }

    @:keep
    static function textOf(path: String): String {
        return Res.loader.fs.get(path).getText();
    }

    @:keep
    static function signOf(path: String): Int {
        return Res.loader.fs.get(path).getSign();
    }

    // `Image.getSize`-style stream: open, skip a header, read a few bytes, close.
    @:keep
    static function streamRead(path: String, skip: Int, len: Int): String {
        var e = Res.loader.fs.get(path);
        e.open();
        e.skip(skip);
        var first = e.readByte();
        var out = haxe.io.Bytes.alloc(len);
        e.read(out, 0, len);
        e.close();
        // a second pass proves open() rewinds
        e.open();
        var again = e.readByte();
        e.close();
        return first + ":" + out.toHex() + ":" + again;
    }

    @:keep
    static function inputRead(path: String, skip: Int, len: Int): String {
        var input = new hxd.fs.FileInput(Res.loader.fs.get(path));
        input.skip(skip);
        var bytes = input.read(len);
        input.close();
        return bytes.toHex();
    }

    @:keep
    static function listDir(path: String): String {
        var names = [];
        for (e in Res.loader.fs.get(path)) names.push(e.path + (e.isDirectory ? "/" : ""));
        names.sort(Reflect.compare);
        return names.join(",");
    }

    @:keep
    static function listRoot(): String {
        var names = [];
        for (e in Res.loader.fs.getRoot()) names.push(e.path + (e.isDirectory ? "/" : ""));
        names.sort(Reflect.compare);
        return names.join(",");
    }

    @:keep
    static function existsPath(path: String): Bool {
        return Res.loader.exists(path);
    }

    @:keep
    static function isDirectory(path: String): Bool {
        return Res.loader.fs.get(path).isDirectory;
    }

    @:keep
    static function nameInfo(path: String): String {
        var e = Res.loader.fs.get(path);
        return e.name + "|" + e.extension + "|" + e.directory + "|" + e.path + "|" + e.isAvailable;
    }

    @:keep
    static function watchPath(path: String): String {
        Res.loader.fs.get(path).watch(null);
        return hxd.fs.GameFileEntry.watched.join(",");
    }

    @:keep
    static function loadCallback(path: String): Bool {
        var called = false;
        Res.loader.fs.get(path).load(function() called = true);
        return called;
    }

    @:keep
    static function isSame(path: String): Bool {
        // untouched resources must still hand back the game's own entry
        return Std.isOfType(Res.loader.fs.get(path), hxd.fs.GameFileEntry);
    }

#if heaps_readbytes
    @:keep
    static function randomRead(path: String, pos: Int, len: Int): String {
        var e = Res.loader.fs.get(path);
        var out = haxe.io.Bytes.alloc(len + 2);
        var n = e.readBytes(out, 1, pos, len);
        return n + ":" + out.toHex();
    }

    @:keep
    static function sizeOf(path: String): Int {
        return Res.loader.fs.get(path).size;
    }

    @:keep
    static function dirOf(path: String): String {
        var names = [for (e in Res.loader.dir(path)) e.path];
        names.sort(Reflect.compare);
        return names.join(",");
    }
#end

    static function main() {
        Res.initLocal();
        trace(loadPath("title.txt"));
        for (i in 0...3) hxd.Timer.update();
        trace("HEAPS_FIXTURE_OK");
    }
}
