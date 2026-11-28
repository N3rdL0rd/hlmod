"""`dcmod.scripts` (the glue around `ScriptHost`) with the native layer faked: the setting gates
everything, Workshop activation/deactivation through `ScriptManager.loadScripts`/`reset`, local
directories, the allow-list, and owner replacement on a second run of the same script. The fake
hscript treats a script file as Python source whose globals are the interpreter's variables."""

import importlib.util
import logging
import os
import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


class _Registration:
    def __init__(self, close=None):
        self.closed = False
        self._close = close

    def close(self):
        if not self.closed:
            self.closed = True
            if self._close:
                self._close()


class FakeEvent:
    def __init__(self, name=""):
        self.name = name
        self.subs = []

    def subscribe(self, callback, *, priority=0):
        entry = (priority, callback)
        self.subs.append(entry)
        self.subs.sort(key=lambda item: -item[0])
        return _Registration(lambda: self.subs.remove(entry))

    def emit(self, *args):
        for _, callback in tuple(self.subs):
            callback(*args)


class FakeScheduler:
    def __init__(self):
        self.queued = []

    def next_tick(self, fn, *args):
        self.queued.append((fn, args))
        return _Registration()

    def after(self, seconds, fn):
        return _Registration()

    every = after

    def run(self):
        queued, self.queued = self.queued, []
        for fn, args in queued:
            fn(*args)


class FakeStore(dict):
    def close(self):
        pass


class FakeInterp:
    def __init__(self):
        self.variables = self

    def set(self, key, value):
        self.__dict__.setdefault("vars", {})[key] = value

    def execute(self, source):
        scope = dict(self.__dict__.get("vars", {}))
        try:
            code = compile(source, "<hx>", "eval")
        except SyntaxError:
            exec(source, scope)
        else:
            return eval(code, scope)


class FakeParser:
    allowTypes = False

    def parseString(self, source, origin, position):
        return source


def build(setting_on, **extra):
    """Load `dcmod.scripts` (and the real `scripthost`) under a fake `dcmod` package."""
    flag = {"on": setting_on}
    # a class per call so the property does not leak between tests
    cls = type("S", (), {"run_workshop_scripts": property(lambda self: flag["on"]),
                         "workshop_script_mods": extra.get("mods", ""),
                         "workshop_script_dirs": extra.get("dirs", "")})
    settings = cls()
    events = types.ModuleType("dcmod.events")
    for name in ("game_ready", "run_started", "run_ended", "hero_damaged", "frame", "save_loaded"):
        setattr(events, name, FakeEvent(name))
    events.Event = FakeEvent
    saves_store = {}
    saves = types.ModuleType("dcmod.saves")
    saves.data = lambda mod_id: saves_store.setdefault(mod_id, FakeStore())
    scheduler = FakeScheduler()
    hooks = {}
    registrations = []

    def register_hook(target, callback, **kwargs):
        hooks[target] = callback
        return _Registration()

    stores = {}
    modcore = types.ModuleType("modcore")
    modcore.Event = FakeEvent
    modcore.Registration = lambda close: registrations.append(_Registration(close)) or registrations[-1]
    modcore.register_hook = register_hook
    modcore.scheduler = scheduler
    modcore.storage = types.SimpleNamespace(
        Store=FakeStore, open_store=lambda name, mod_id: stores.setdefault((name, mod_id), FakeStore()))
    lifecycle = types.ModuleType("modcore._lifecycle")
    import contextlib
    lifecycle._activate = lambda owner: contextlib.nullcontext()
    package = types.ModuleType("dcmod")
    package.__path__ = []
    package.events, package.saves = events, saves
    settings_module = types.ModuleType("dcmod.settings")
    settings_module.settings = settings
    hlobj = types.ModuleType("hlobj")
    hlobj.HlDynObject = dict
    stubs = types.ModuleType("stubs")
    hscript = types.ModuleType("stubs.hscript")
    hscript.Interp, hscript.Parser = FakeInterp, FakeParser
    stubs.hscript = hscript
    modules = {"dcmod": package, "dcmod.events": events, "dcmod.saves": saves, "dcmod.settings": settings_module,
               "modcore": modcore, "modcore._lifecycle": lifecycle, "hlobj": hlobj, "stubs": stubs,
               "stubs.hscript": hscript}
    patcher = mock.patch.dict(sys.modules, modules)
    patcher.start()
    try:
        for name in ("scripthost", "scripts"):
            spec = importlib.util.spec_from_file_location(f"dcmod.{name}", ROOT / f"mods/dcmod/{name}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            setattr(package, name, module)
            spec.loader.exec_module(module)
    except BaseException:
        patcher.stop()
        raise
    return types.SimpleNamespace(scripts=module, flag=flag, events=events, scheduler=scheduler, hooks=hooks,
                                 registrations=registrations, stores=stores, saves=saves_store, stop=patcher.stop)


LOAD = "tool.mod.script.ScriptManager.loadScripts"
RESET = "tool.mod.script.ScriptManager.reset"
SCRIPT = '''
runs = Hlmod["config"]["get"]("runs", 0) + 1
Hlmod["config"]["set"]("runs", runs)
Hlmod["on"]("hero_damaged", lambda hero, amount, source: seen.append((hero, amount)))
Hlmod["save"]["set"]("marker", "x")
seen = []
'''


class Context:
    def __init__(self, test, setting_on=True, **extra):
        self.fx = build(setting_on, **extra)
        test.addCleanup(self.fx.stop)
        self.context = types.SimpleNamespace(call_next=lambda *a: None)

    def activate(self, mod_dir):
        self.fx.hooks[LOAD](self.context, object(), mod_dir + "/Scripts/")
        self.fx.scheduler.run()


def make_mod(root, name, source=SCRIPT):
    folder = Path(root, name, "hlmod")
    folder.mkdir(parents=True)
    (folder / "main.hx").write_text(source)
    return str(Path(root, name))


class GlueTests(unittest.TestCase):
    def test_setting_off_installs_nothing(self):
        ctx = Context(self, setting_on=False)
        self.assertEqual(ctx.fx.hooks, {})
        self.assertEqual(ctx.fx.registrations, [])
        self.assertIsNone(ctx.fx.scripts._host)
        self.assertEqual(ctx.fx.events.game_ready.subs, [])
        self.assertFalse(ctx.fx.scripts.start_owner("x", "/nonexistent", "local"))

    def test_setting_on_installs_hooks_and_warns(self):
        with self.assertLogs("dcmod.scripts", level="WARNING") as logs:
            ctx = Context(self)
        self.assertEqual(set(ctx.fx.hooks), {LOAD, RESET})
        self.assertIn("run_workshop_scripts is ON", logs.output[0])
        self.assertIsNotNone(ctx.fx.scripts._host)

    def test_workshop_activation_runs_scripts_next_tick_and_reset_drops_them(self):
        with TemporaryDirectory() as root:
            mod = make_mod(root, "123456")
            ctx = Context(self)
            ctx.activate(mod)
            host = ctx.fx.scripts._host
            self.assertEqual(host.owners(), ["123456"])
            self.assertEqual(host.listener_count("123456"), 1)
            ctx.fx.events.hero_damaged.emit("hero", 3, None)
            ctx.fx.hooks[RESET](ctx.context, object())
            self.assertEqual(host.owners(), [])
            self.assertEqual(ctx.fx.events.hero_damaged.subs, [])

    def test_running_twice_replaces_rather_than_duplicates(self):
        with TemporaryDirectory() as root:
            mod = make_mod(root, "7")
            ctx = Context(self)
            ctx.activate(mod)
            ctx.activate(mod)
            host = ctx.fx.scripts._host
            self.assertEqual(host.listener_count(), 1)
            self.assertEqual(ctx.fx.stores[("config", "script-7")]["runs"], 2)
            self.assertEqual(ctx.fx.saves["script-7"]["marker"], "x")

    def test_mod_without_script_folder_is_ignored(self):
        with TemporaryDirectory() as root:
            Path(root, "9").mkdir()
            ctx = Context(self)
            ctx.activate(str(Path(root, "9")))
            self.assertEqual(ctx.fx.scripts._host.owners(), [])
            self.assertEqual(ctx.fx.scheduler.queued, [])

    def test_allow_list(self):
        with TemporaryDirectory() as root:
            ok, other = make_mod(root, "1"), make_mod(root, "2")
            ctx = Context(self, mods=" 1 , 3")
            ctx.activate(ok)
            ctx.activate(other)
            self.assertEqual(ctx.fx.scripts._host.owners(), ["1"])

    def test_local_dirs_start_at_game_ready_and_survive_reset(self):
        with TemporaryDirectory() as root:
            mod = make_mod(root, "dev")
            ctx = Context(self, dirs=mod)
            self.assertEqual(ctx.fx.scripts._host.owners(), [])
            ctx.fx.events.game_ready.emit("boot")
            ctx.fx.scheduler.run()
            host = ctx.fx.scripts._host
            self.assertEqual(host.owners(), ["local-dev"])
            ctx.fx.hooks[RESET](ctx.context, object())
            self.assertEqual(host.owners(), ["local-dev"])

    def test_environment_directories(self):
        with TemporaryDirectory() as root:
            a, b = make_mod(root, "a"), make_mod(root, "b")
            ctx = Context(self)
            with mock.patch.dict(os.environ, {"HLMOD_WORKSHOP_DIRS": os.pathsep.join([a, b])}):
                self.assertEqual(ctx.fx.scripts.local_dirs(), [a, b])

    def test_script_error_is_logged_and_other_scripts_still_run(self):
        with TemporaryDirectory() as root:
            mod = make_mod(root, "m", "raise RuntimeError('boom')")
            Path(mod, "hlmod", "z.hx").write_text("Hlmod['config']['set']('z', 1)")
            ctx = Context(self)
            with self.assertLogs("dcmod.scripts", level="ERROR"):
                ctx.activate(mod)
            self.assertEqual(ctx.fx.stores[("config", "script-m")]["z"], 1)

    def test_turning_the_setting_off_releases_everything(self):
        with TemporaryDirectory() as root:
            mod = make_mod(root, "5")
            ctx = Context(self)
            ctx.activate(mod)
            ctx.fx.flag["on"] = False
            ctx.fx.events.hero_damaged.emit("hero", 1, None)       # first event notices and shuts down
            self.assertTrue(ctx.fx.scripts._host.closed)
            self.assertEqual(ctx.fx.events.hero_damaged.subs, [])
            self.assertFalse(ctx.fx.scripts.start_owner("5", mod, "local"))

    def test_dcmod_unloading_shuts_down(self):
        with TemporaryDirectory() as root:
            mod = make_mod(root, "6")
            ctx = Context(self)
            ctx.activate(mod)
            host = ctx.fx.scripts._host
            ctx.fx.registrations[0].close()               # the registration dcmod owns
            self.assertTrue(host.closed)
            self.assertIsNone(ctx.fx.scripts._host)


if __name__ == "__main__":
    unittest.main()
