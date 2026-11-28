import sys.thread.Thread;

class Node {
    public var name:String;
    public var next:Node;

    public function new(name:String, next:Node) {
        this.name = name;
        this.next = next;
    }
}

/** A busy main thread plus a busy second HL thread, with entry points the Python mod drives. */
@:keep
class ProfilerFixture {
    static var retained:Void->Void;
    static var workerStop = false;
    static var workerAlive = false;
    static var collectorStop = false;
    static var collectorAlive = false;

    @:keep @:noInline static function retain(f:Void->Void):Void {
        retained = f;
    }

    /** The "game loop" calling back into Python. */
    @:keep @:noInline static function invokeRetained():Void {
        retained();
    }

    /** Busy work on the calling thread that allocates (so the GC runs) for about `ms` milliseconds. */
    @:keep @:noInline static function work(ms:Int):Int {
        var end = haxe.Timer.stamp() + ms / 1000.0;
        var n = 0;
        var list:Node = null;
        while (haxe.Timer.stamp() < end) {
            for (i in 0...200) {
                list = new Node("x" + i, i % 100 == 0 ? null : list);
                n += list.name.length;
            }
        }
        return n;
    }

    /** Allocation-free arithmetic for roughly `ms` milliseconds. */
    @:keep @:noInline static function burn(ms:Int):Float {
        var end = haxe.Timer.stamp() + ms / 1000.0;
        var x = 0.0;
        while (haxe.Timer.stamp() < end)
            for (i in 0...1000)
                x += Math.sqrt(i * 1.5);
        return x;
    }

    /** A second HL thread that keeps burning CPU (but never allocates and sleeps between slices, so it
        cannot stall a stop-the-world collection triggered by the main thread). */
    @:keep @:noInline static function startWorker():Void {
        workerStop = false;
        workerAlive = true;
        Thread.create(function() {
            Sys.println("WORKER_STARTED");
            while (!workerStop) {
                burn(2);
                Sys.sleep(0.0005);
            }
            workerAlive = false;
        });
    }

    @:keep @:noInline static function stopWorker():Void {
        workerStop = true;
        while (workerAlive)
            Sys.sleep(0.001);
        Sys.sleep(0.05); // let the thread leave its closure before anything can tear the process down
    }

    /** A second HL thread that forces collections while the profiler samples. */
    @:keep @:noInline static function startCollector():Void {
        collectorStop = false;
        collectorAlive = true;
        Thread.create(function() {
            while (!collectorStop) {
                hl.Gc.major();
                Sys.sleep(0.002);
            }
            collectorAlive = false;
        });
    }

    @:keep @:noInline static function stopCollector():Void {
        collectorStop = true;
        while (collectorAlive)
            Sys.sleep(0.001);
        Sys.sleep(0.05);
    }

    /** A second HL thread runs the retained Python callback, then ends. */
    @:keep @:noInline static function invokeOnThread():Void {
        var done = new sys.thread.Lock();
        Thread.create(function() {
            retained();
            done.release();
        });
        done.wait();
    }

    /** Implemented by the Python mod once the statics exist. */
    @:keep @:noInline static function pythonSetup():Void {}

    static function main():Void {
        pythonSetup();
        Sys.println("FIXTURE_DONE");
    }
}
