package hxd.fs;

// Same as Heaps' hxd.fs.FileInput: a haxe.io.Input over the entry's own
// stream protocol.
class FileInput extends haxe.io.Input {
    var f: FileEntry;

    public function new(f: FileEntry) {
        this.f = f;
        f.open();
    }

    public function skip(nbytes: Int): Void {
        f.skip(nbytes);
    }

    override public function readByte(): Int {
        return f.readByte();
    }

    override public function readBytes(b: haxe.io.Bytes, pos: Int, len: Int): Int {
        f.read(b, pos, len);
        return len;
    }

    override public function close(): Void {
        f.close();
    }
}
