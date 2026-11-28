package hxd.impl;

// Same shape as Heaps' hxd.impl.ArrayIterator: `FileEntry.iterator()` hands
// one back, and hlmod's overlay builds its own for merged directory listings.
@:generic
class ArrayIterator<T> {
    var a: Array<T>;
    var i: Int;
    var l: Int;

    public inline function new(a: Array<T>) {
        this.a = a;
        i = 0;
        l = a.length;
    }

    public inline function hasNext(): Bool {
        return i < l;
    }

    public inline function next(): T {
        return a[i++];
    }
}
