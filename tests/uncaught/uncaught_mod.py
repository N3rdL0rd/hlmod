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


def setup(context):
    """Runs from Haxe's main, after the class statics exist."""
    call("retain", failing_callback)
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
