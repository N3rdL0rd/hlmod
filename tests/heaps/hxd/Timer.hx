package hxd;

// Mirrors the one real-Heaps hook point hlmod's `heaps` mod uses to drive
// per-frame events and `modcore.scheduler`.
class Timer {
    public static var frames = 0;

    public static function update(): Void {
        frames++;
    }
}
