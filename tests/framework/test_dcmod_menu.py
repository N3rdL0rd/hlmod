"""dcmod.menu's pure logic: page registry, settings pages, loose rows. The
native `hlmod`/`modcore` modules are replaced by tiny fakes."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class FakeMod:
    def __init__(self, mod_id):
        self.id = mod_id
        self.module = types.SimpleNamespace(MOD_INFO={"name": mod_id.title()})


class FakeRegistration:
    current = None

    def __init__(self, close):
        self._close = close

    def close(self):
        self._close()


def load():
    modcore = types.ModuleType("modcore")
    modcore.Registration = FakeRegistration
    lifecycle = types.ModuleType("modcore._lifecycle")
    lifecycle.Mod = FakeMod
    lifecycle.current_mod = lambda: FakeRegistration.current
    from contextlib import contextmanager

    @contextmanager
    def activate(owner):
        yield
    lifecycle._activate = activate
    saved = {name: sys.modules.get(name) for name in ("modcore", "modcore._lifecycle")}
    sys.modules.update({"modcore": modcore, "modcore._lifecycle": lifecycle})
    try:
        spec = importlib.util.spec_from_file_location("dcmod_menu_test", ROOT / "mods/dcmod/menu.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    return module


menu = load()


class Setting:
    def __init__(self, default, doc):
        self.default, self.doc = default, doc


class Settings:
    flag = Setting(True, "A flag.")
    other = Setting(False, "Another.")
    number = Setting(3, "Not a bool.")
    secret = Setting(False, "Excluded.")

    def __init__(self):
        self.__dict__.update(flag=True, other=False, number=3, secret=False)


class Recorder:
    def __init__(self):
        self.rows = []

    def toggle(self, label, get, set, description=None):
        self.rows.append(("toggle", label, get(), description, set))

    def button(self, label, on_click, description=None):
        self.rows.append(("button", label))


class MenuTest(unittest.TestCase):
    def setUp(self):
        menu._pages.clear()
        menu._loose.clear()
        menu._loose_page.clear()
        FakeRegistration.current = FakeMod("demo")

    def test_settings_page_lists_only_bool_settings(self):
        settings = Settings()
        registration = menu.settings_page("Demo", settings, exclude=("secret",))
        recorder = Recorder()
        menu._pages[0].build(recorder)
        self.assertEqual([(r[1], r[2], r[3]) for r in recorder.rows],
                         [("Flag", True, "A flag."), ("Other", False, "Another.")])
        recorder.rows[1][4](True)
        self.assertTrue(settings.other)
        registration.close()
        self.assertEqual(menu._pages, [])

    def test_loose_rows_share_a_page_named_after_the_mod(self):
        first = menu.button("One", lambda: None)
        second = menu.toggle("Two", lambda: True, lambda on: None)
        self.assertEqual([p.title for p in menu._pages], ["Demo"])
        recorder = Recorder()
        menu._pages[0].build(recorder)
        self.assertEqual([r[1] for r in recorder.rows], ["One", "Two"])
        first.close()
        second.close()
        self.assertEqual(menu._pages, [])

    def test_page_decorator_registers_and_returns_function(self):
        @menu.page("Mine")
        def build(page):
            page.button("x", lambda: None)

        self.assertIs(menu._pages[0].build, build)
        self.assertIs(menu._pages[0].owner, FakeRegistration.current)

    def test_pause_buttons_register_and_remove(self):
        registration = menu.pause_button("Hi", lambda: None)
        self.assertEqual(len(menu._pause_buttons), 1)
        registration.close()
        self.assertEqual(menu._pause_buttons, [])


if __name__ == "__main__":
    unittest.main()
