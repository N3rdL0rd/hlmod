package hxd.res;

import hxd.fs.FileSystem;

class Loader {
    public var fs: FileSystem;
    public function new(fs: FileSystem) {
        this.fs = fs;
    }
    public function load(path: String): haxe.io.Bytes {
        return fs.get(path).getBytes();
    }
    public function exists(path: String): Bool {
        return fs.exists(path);
    }
#if heaps_readbytes
    public function dir(path: String): Array<hxd.fs.FileEntry> {
        return fs.dir(path);
    }
#end
}
