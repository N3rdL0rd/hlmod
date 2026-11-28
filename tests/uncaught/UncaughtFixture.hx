/** A game-shaped program: a main loop with a top-level error handler (as Heaps'
    `hxd.System.runMainLoop` installs), plus targets for the Python mod. */
@:keep
class UncaughtFixture {
    static var retained:Int->Int;
    static var retainedGame:Int->Int;

    @:keep @:noInline static function retain(f:Int->Int):Void {
        retained = f;
    }

    @:keep @:noInline static function retainGame(f:Int->Int):Void {
        retainedGame = f;
    }

    /** The game's own deliberate exception: control flow that callers catch. */
    @:keep @:noInline static function thrower(x:Int):Int {
        log("THROWER_RAN");
        throw "GAME_THROW";
    }

    @:keep @:noInline static function throwerPyFail(x:Int):Int {
        log("THROWER_RAN");
        throw "GAME_THROW";
    }

    @:keep @:noInline static function throwerSafeBefore(x:Int):Int {
        log("THROWER_RAN");
        throw "GAME_THROW";
    }

    @:keep @:noInline static function throwerSafeAfter(x:Int):Int {
        log("THROWER_RAN");
        throw "GAME_THROW";
    }

    @:keep @:noInline static function invokeRetained(x:Int):Int {
        return retained(x);
    }

    @:keep @:noInline static function hooked(x:Int):Int {
        log("ORIGINAL_RAN");
        return x + 1;
    }

    @:keep @:noInline static function hookedSafe(x:Int):Int {
        return x + 10;
    }

    /** Implemented by the Python mod once the statics exist. */
    @:keep @:noInline static function pythonSetup():Void {}

    static function log(text:String):Void {
        var err = Sys.stderr();
        err.writeString(text + "\n");
        err.flush();
    }

    /** The game's own handler: reports, and may hang like Dead Cells' on Linux. */
    static function handler(e:Dynamic):Void {
        log("HANDLER_RAN");
        switch (Sys.getEnv("UNCAUGHT_HANDLER")) {
            case "sleep":
                while (true)
                    Sys.sleep(0.05);
            case "busy":
                var i = 0;
                while (true)
                    i++;
            default:
        }
    }

    static function trigger(name:String):Void {
        switch (name) {
            case "hook":
                log("RESULT " + hooked(1));
            case "callback":
                log("RESULT " + retained(1));
            case "caught":
                try {
                    hooked(1);
                } catch (e:Dynamic) {
                    log("GAME_CAUGHT");
                }
            case "rethrown":
                try {
                    hooked(1);
                } catch (e:Dynamic) {
                    log("GAME_RETHROWS");
                    throw e;
                }
            case "safe":
                log("RESULT " + hookedSafe(1));
            case "game_throw":
                expectThrow(() -> thrower(1));
            case "game_throw_uncaught":
                thrower(1);
            case "game_throw_pyfail":
                expectThrow(() -> throwerPyFail(1));
            case "game_throw_pyfail_uncaught":
                throwerPyFail(1);
            case "game_throw_safe_before":
                expectThrow(() -> throwerSafeBefore(1));
            case "game_throw_safe_after":
                expectThrow(() -> throwerSafeAfter(1));
            case "game_throw_callback":
                expectThrow(() -> retainedGame(1));
            default:
        }
    }

    /** Runs `f`, which must throw an exception its caller (this function) catches. */
    static function expectThrow(f:Void->Int):Void {
        try {
            f();
            log("NO_THROW");
        } catch (e:Dynamic) {
            log("GAME_CAUGHT_THROW " + e);
        }
    }

    static function main():Void {
        pythonSetup();
        var name = Sys.getEnv("UNCAUGHT_CASE");
        if (name == "idle") {
            Sys.sleep(2.5);
            log("FIXTURE_DONE");
            return;
        }
        try {
            hl.Api.setErrorHandler(handler);
            trigger(name);
            log("TRIGGER_RETURNED");
        } catch (e:Dynamic) {
            hl.Api.setErrorHandler(null);
            log("LOOP_CAUGHT");
        }
        log("AFTER_ERROR");
        // The main loop is running again, as hxd.System.runMainLoop does each iteration.
        hl.Api.setErrorHandler(handler);
        var pause = Sys.getEnv("UNCAUGHT_PAUSE");
        if (pause != null)
            Sys.sleep(Std.parseFloat(pause));
        log("FIXTURE_DONE");
    }
}
