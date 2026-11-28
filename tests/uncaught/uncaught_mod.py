MOD_INFO = {"id": "uncaught_fixture", "dependencies": []}

import hlmod
import modcore


def findex(name):
    return hlmod.findex_for_name("$UncaughtFixture." + name)


def call(name, *args):
    return hlmod.call(findex(name), args)


# A raw hook has no `safe` wrapper: its failure is an uncaught Python error.
def failing_hook(context, x):
    raise RuntimeError("BOOM_HOOK")


hlmod.register_hook(findex("hooked"), failing_hook)


@modcore.hook("$UncaughtFixture.hookedSafe", safe=True)
def failing_safe_hook(context, x):
    raise RuntimeError("BOOM_SAFE")


def failing_callback(x):
    raise RuntimeError("BOOM_CALLBACK")


# The game's own exception passing back through Python: it must reach the Haxe caller
# unchanged in every on_uncaught_error mode.
@modcore.hook("$UncaughtFixture.thrower", safe=False)
def passthrough_hook(context, x):
    return context.call_next(x)


@modcore.hook("$UncaughtFixture.throwerPyFail", safe=False)
def failing_before_original(context, x):
    raise RuntimeError("BOOM_PYFAIL")


@modcore.hook("$UncaughtFixture.throwerSafeBefore", safe=True)
def safe_failing_before(context, x):
    raise RuntimeError("BOOM_SAFE_BEFORE")


@modcore.hook("$UncaughtFixture.throwerSafeAfter", safe=True)
def safe_failing_after(context, x):
    context.call_next(x)  # the original throws: this line never returns
    raise RuntimeError("BOOM_SAFE_AFTER")


def game_callback(x):
    return call("thrower", x)


def setup(context):
    """Runs from Haxe's main, after the class statics exist."""
    call("retain", failing_callback)
    call("retainGame", game_callback)
    # Python called Haxe and the Haxe code called back into failing Python: the error
    # comes back to Python, which is a handler; it must not count as uncaught.
    try:
        call("invokeRetained", 1)
    except RuntimeError as error:
        assert "BOOM_CALLBACK" in str(error), error
        print("PY_RECEIVED", flush=True)
    else:
        raise AssertionError("the failing callback did not raise into Python")


hlmod.register_hook(findex("pythonSetup"), setup)
