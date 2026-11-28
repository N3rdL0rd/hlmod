"""dcmod.menu's pure logic: page registry, settings pages, loose rows. The
native `hlmod`/`modcore` modules are replaced by tiny fakes."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import dcmod_fakes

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
    saved.update({name: sys.modules.get(name) for name in ("dcmod", "dcmod.lang", "dcmod._texts")})
    try:
        dcmod_fakes.load_dcmod_text()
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


class FakeOptions:
    """Records what the page builder hands to the game's `ui.Options`."""

    def __init__(self):
        self.calls = []
        self.scrollerFlow = None

    def addToggleWidget(self, label, description, flip, state, flow):
        self.calls.append(("toggle", label, description))

    def addSimpleWidget(self, label, description, callback, offset, flow):
        self.calls.append(("simple", label, description))

    def addSeparator(self, title, flow):
        self.calls.append(("separator", title))


class LocalisedMenuTest(unittest.TestCase):
    def setUp(self):
        menu._pages.clear()
        FakeRegistration.current = FakeMod("demo")
        self.language = "en"
        modules, self.game = dcmod_fakes.fake_game_modules("en")
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        registration = menu.lang.add({"DEMO_RESET": "Réinitialiser", "DEMO_RESET_DOC": "Remet à zéro"}, "fr")
        self.addCleanup(registration.close)

    def build(self, rows):
        options = FakeOptions()
        rows(menu.PageBuilder(options, None))
        return options.calls

    def test_plain_strings_pass_through_unchanged(self):
        calls = self.build(lambda page: (page.toggle("Plain", lambda: True, lambda on: None, description="Doc"),
                                         page.button("Go", lambda: None), page.separator("Sep")))
        self.assertEqual(calls, [("toggle", "Plain", "Doc"), ("simple", "Go", None), ("separator", "Sep")])
        self.assertTrue(all(type(part) in (str, type(None)) for call in calls for part in call))

    def test_lazy_text_is_resolved_when_the_widget_is_built(self):
        label = menu.lang.key("DEMO_RESET", default="Reset")
        description = menu.lang.key("DEMO_RESET_DOC", default="Zeroes it")

        def rows(page):
            page.button(label, lambda: None, description=description)
            page.separator(label)

        self.assertEqual(self.build(rows), [("simple", "Reset", "Zeroes it"), ("separator", "Reset")])
        self.game.LANG = "fr"      # the next time the page opens it is built again
        self.assertEqual(self.build(rows), [("simple", "Réinitialiser", "Remet à zéro"),
                                            ("separator", "Réinitialiser")])

    def test_untranslated_key_uses_default_then_key(self):
        calls = self.build(lambda page: (page.button(menu.lang.key("NOPE", default="Fallback"), lambda: None),
                                         page.button(menu.lang.key("NOPE_TOO"), lambda: None)))
        self.assertEqual([c[1] for c in calls], ["Fallback", "NOPE_TOO"])

    def test_page_titles_and_mod_names_may_be_lazy(self):
        title = menu.lang.key("DEMO_RESET", default="Reset")
        menu.add_page(title, lambda page: None)
        self.assertIs(menu._pages[0].title, title)
        mod = FakeMod("demo")
        mod.module.MOD_INFO["name"] = title
        self.assertIs(menu._mod_title(mod), title)

    def test_hub_entry_follows_the_language(self):
        menu.add_page("A", lambda page: None)
        options = FakeOptions()
        menu.build(options)
        self.assertEqual(options.calls, [("simple", "Mods", "1 mod page")])
        self.game.LANG = "fr"
        options = FakeOptions()
        menu.add_page("B", lambda page: None)
        menu.build(options)
        self.assertEqual(options.calls, [("simple", "Mods", menu._texts.FR["MENU_MODS_MANY"].format(count=2))])

    def test_settings_page_key_prefix_and_dcmod_table(self):
        class Shown:
            remove_news = Setting(True, "Remove the news.")
            untranslated = Setting(False, "Never translated.")

            def __init__(self):
                self.remove_news, self.untranslated = True, False

        menu.settings_page("Demo", Shown(), key_prefix="DCMOD_SETTING_")
        self.assertEqual(self.build(menu._pages[0].build), [
            ("toggle", "Remove news", "Remove the news."),
            ("toggle", "Untranslated", "Never translated.")])
        self.game.LANG = "fr"
        self.assertEqual(self.build(menu._pages[0].build), [
            ("toggle", menu._texts.FR["DCMOD_SETTING_REMOVE_NEWS"], menu._texts.FR["DCMOD_SETTING_REMOVE_NEWS_DOC"]),
            ("toggle", "Untranslated", "Never translated.")])

    def test_settings_page_without_prefix_does_not_look_keys_up(self):
        class Shown:
            remove_news = Setting(True, "Remove the news.")

            def __init__(self):
                self.remove_news = True

        self.game.LANG = "fr"
        menu.settings_page("Demo", Shown())
        self.assertEqual(self.build(menu._pages[0].build), [("toggle", "Remove news", "Remove the news.")])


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
