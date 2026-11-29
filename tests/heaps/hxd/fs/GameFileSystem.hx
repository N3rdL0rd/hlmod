package hxd.fs;

// The "base game" filesystem: a fixed, hardcoded set of built-in resources,
// standing in for a real EmbedFileSystem/LocalFileSystem/pak FileSystem -
// hlmod's overlay must not care which concrete class this is.
class GameFileSystem implements FileSystem {
    var dict: Map<String, GameFileEntry> = new Map();
    var root: GameFileEntry;

    public function new() {
        var cdb = '{"sheets":[{"name":"item","columns":[{"name":"id","typeStr":"0"},{"name":"name","typeStr":"1"}],"lines":[{"id":"Alpha","name":"Alpha"},{"id":"Beta","name":"Beta"}],"separators":[]}]}';
        var base = file("dir/base.txt", "Base In Dir");
        var shadow = file("dir/shadow.txt", "Base Shadow");
        var dirEntry = new GameFileEntry("dir", null, [base, shadow]);
        dict.set("dir", dirEntry);
        root = new GameFileEntry("", null, [file("title.txt", "Base Game Title"), file("credits.txt", "Base Game Credits"),
            file("data.cdb", cdb), file("big.txt", StringTools.rpad("", "B", 300)), file("big2.txt", StringTools.rpad("", "B", 300)), file("untouched.txt", "Untouched Base"), file("replaced.txt", "Base Replaced"), file("layer.txt", "Base Layer"), dirEntry]);
        dict.set("", root);
    }

    function file(path: String, content: String): GameFileEntry {
        var e = new GameFileEntry(path, content);
        dict.set(path, e);
        return e;
    }

    public function getRoot(): FileEntry {
        return root;
    }

    public function get(path: String): FileEntry {
        var e = dict.get(path);
        if (e == null) throw "File not found: " + path;
        return e;
    }

    public function exists(path: String): Bool {
        return dict.exists(path);
    }

#if heaps_readbytes
    public function dir(path: String): Array<FileEntry> {
        var e = get(path);
        var out = [];
        for (child in e) out.push(child);
        return out;
    }
#end

    public function dispose(): Void {}
}
