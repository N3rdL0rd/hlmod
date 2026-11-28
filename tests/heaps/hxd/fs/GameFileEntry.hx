package hxd.fs;

import hxd.impl.ArrayIterator;

// Stands in for a pak entry: streams by loading the whole file on `open()`
// (exactly what Dead Cells' PakEntry does) and lists its children itself.
class GameFileEntry extends FileEntry {
    public static var watched: Array<String> = [];

    var fullPath: String;
    var content: String;
    var subs: Array<FileEntry>;
    var openedBytes: haxe.io.Bytes;
    var bytesPosition = 0;

    public function new(path: String, content: String, ?subs: Array<FileEntry>) {
        super(path.split("/").pop());
        this.fullPath = path;
        this.content = content;
        this.subs = subs;
    }

    override function get_path(): String {
        return fullPath;
    }

    override function get_isDirectory(): Bool {
        return subs != null;
    }

#if heaps_readbytes
    override function get_size(): Int {
        return haxe.io.Bytes.ofString(content).length;
    }

    override public function readBytes(out: haxe.io.Bytes, outPos: Int, pos: Int, len: Int): Int {
        var bytes = haxe.io.Bytes.ofString(content);
        if (pos + len > bytes.length) len = bytes.length - pos;
        out.blit(outPos, bytes, pos, len);
        return len;
    }
#end

    public override function getSign(): Int {
        return 42;
    }

    public override function getBytes(): haxe.io.Bytes {
        return haxe.io.Bytes.ofString(content);
    }

    override public function open(): Void {
        openedBytes = getBytes();
        bytesPosition = 0;
    }

    override public function skip(n: Int): Void {
        bytesPosition += n;
    }

    override public function readByte(): Int {
        return openedBytes.get(bytesPosition++);
    }

    override public function read(out: haxe.io.Bytes, pos: Int, len: Int): Void {
        out.blit(pos, openedBytes, bytesPosition, len);
        bytesPosition += len;
    }

    override public function close(): Void {
        openedBytes = null;
    }

    override public function watch(onChanged: Null<Void -> Void>): Void {
        watched.push(fullPath);
    }

    override public function iterator(): ArrayIterator<FileEntry> {
        return new ArrayIterator(subs == null ? [] : subs);
    }
}
