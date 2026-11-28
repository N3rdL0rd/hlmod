package hxd.fs;

import hxd.impl.ArrayIterator;

// Mirrors Dead Cells' hxd.fs.FileEntry: a *stateful* stream protocol on the
// entry itself (open/skip/readByte/read/close), `name` as a field and
// `path`/`directory`/`extension`/`isAvailable`/`isDirectory` as properties.
// With -D heaps_readbytes it also has newer Heaps' random-access
// `readBytes`/`size`, which Dead Cells' older Heaps predates.
class FileEntry {
    public var name(default, null): String;
    public var path(get, never): String;
    public var directory(get, never): String;
    public var extension(get, never): String;
    public var isAvailable(get, never): Bool;
    public var isDirectory(get, never): Bool;
#if heaps_readbytes
    public var size(get, never): Int;
#end

    public function new(name: String) {
        this.name = name;
    }

    function get_path(): String {
        throw "path() not implemented";
    }

    function get_directory(): String {
        var p = path.split("/");
        p.pop();
        return p.join("/");
    }

    function get_extension(): String {
        var np = name.split(".");
        return np.length == 1 ? "" : np.pop().toLowerCase();
    }

    function get_isAvailable(): Bool {
        return true;
    }

    function get_isDirectory(): Bool {
        return false;
    }

#if heaps_readbytes
    function get_size(): Int {
        throw "size not implemented";
    }

    public function readBytes(out: haxe.io.Bytes, outPos: Int, pos: Int, len: Int): Int {
        throw "readBytes not implemented";
    }
#end

    public function getSign(): Int {
        return 0;
    }

    public function getBytes(): haxe.io.Bytes {
        throw "getBytes not implemented";
    }

    public function getText(): String {
        return getBytes().toString();
    }

    public function open(): Void {}

    public function skip(nbytes: Int): Void {}

    public function readByte(): Int {
        return 0;
    }

    public function read(out: haxe.io.Bytes, pos: Int, size: Int): Void {}

    public function close(): Void {}

    public function load(onReady: Void -> Void): Void {
        if (!isAvailable) throw "load() not implemented";
        if (onReady != null) onReady();
    }

    public function loadBitmap(onLoaded: Dynamic -> Void): Void {
        throw "loadBitmap() not implemented";
    }

    public function watch(onChanged: Null<Void -> Void>): Void {}

    public function iterator(): ArrayIterator<FileEntry> {
        return null;
    }
}
