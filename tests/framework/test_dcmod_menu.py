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


class FakeArray:
    def __init__(self, items=()):
        self.items = list(items)

    def copy(self):
        return FakeArray(self.items)

    def resize(self, length):
        del self.items[length:]

    def pushDyn(self, value):
        self.items.append(value)


class WidgetOptions:
    """Records the exact arguments the game's own widget builders receive."""

    def __init__(self):
        self.calls = []
        self.scrollerFlow = "flow"
        self.widgets = FakeArray(["old widget"])

    def addSliderWidget(self, *args):
        self.calls.append(("slider",) + args)

    def addListWidget(self, *args):
        self.calls.append(("list",) + args)

    def addHSVColorWidget(self, *args):
        self.calls.append(("color",) + args)


class WidgetRowsTest(unittest.TestCase):
    def setUp(self):
        menu._pages.clear()
        menu._loose.clear()
        menu._loose_page.clear()
        FakeRegistration.current = FakeMod("demo")
        modules, self.game = dcmod_fakes.fake_game_modules("en")
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.options = WidgetOptions()
        self.page = menu.PageBuilder(self.options, None)

    def test_integer_slider_arguments_and_callback(self):
        stored = []
        self.page.slider("Volume", lambda: 40, stored.append, 0, 100, step=5)
        (kind, label, callback, current, step, flow, percent, raw, low, high, button, padding), = self.options.calls
        self.assertEqual((kind, label, current, step, flow, percent, raw, low, high, button, padding),
                         ("slider", "Volume", 40.0, 5.0, "flow", False, True, 0.0, 100.0, "sliderButton", 0))
        self.assertTrue(all(type(v) is float for v in (current, step, low, high)))
        callback(35.0)
        callback(130.0)       # out of range: clamped
        callback(-3.0)
        self.assertEqual(stored, [35, 100, 0])
        self.assertTrue(all(type(v) is int for v in stored))

    def test_float_slider_defaults_and_float_noise(self):
        stored = []
        self.page.slider("Speed", lambda: 7, stored.append, 0.5, 3.0, percent=True)
        call = self.options.calls[0]
        self.assertEqual(call[3:5], (3.0, 0.125))    # current clamped into range; step = range / 20
        self.assertEqual((call[6], call[7]), (True, False))   # percent replaces the raw value
        call[2](0.30000000000000004)
        self.assertEqual(stored, [0.5])               # below minimum: clamped
        call[2](0.1 + 0.2 + 1)
        self.assertEqual(stored[-1], 1.3)

    def test_slider_get_and_set_are_guarded_and_range_checked(self):
        def broken(*args):
            raise RuntimeError("boom")

        with self.assertLogs("dcmod.menu", "ERROR"):
            self.page.slider("Bad", broken, broken, 1, 4)
            self.options.calls[0][2](2.0)
        self.assertEqual(self.options.calls[0][3], 1.0)   # unreadable value falls back to the minimum
        for args in ((1, 1), (2, 1)):
            with self.assertRaises(ValueError):
                self.page.slider("x", lambda: 1, print, *args)
        with self.assertRaises(ValueError):
            self.page.slider("x", lambda: 1, print, 0, 1, step=0)

    def test_slider_description_is_a_line_below(self):
        lines = []

        class Line:
            def set_maxWidth(self, width):
                pass

        flow = types.SimpleNamespace(getProperties=lambda line: types.SimpleNamespace())
        self.options.scrollerFlow = flow
        self.options.mainFlow = types.SimpleNamespace(maxWidth=100)
        self.options.get_pixelScale = lambda: 1.0
        stubs = types.ModuleType("stubs")
        stubs.Assets = types.SimpleNamespace(makeText=lambda text, color, wrap, parent: lines.append(text) or Line())
        with mock.patch.dict(sys.modules, {"stubs": stubs}):
            menu.PageBuilder(self.options, None).slider("S", lambda: 1, print, 0, 2, description="About it")
        self.assertEqual(lines, ["About it"])

    def test_choice_builds_a_haxe_array_of_labels_and_maps_the_index_back(self):
        stored = []
        self.page.choice("Mode", {"e": "Easy", "h": "Hard", "x": "Extreme"}, lambda: "h", stored.append,
                         description="Pick one")
        (kind, label, description, callback, index, count, texts, offset, flow), = self.options.calls
        self.assertEqual((kind, label, description, index, count, offset, flow),
                         ("list", "Mode", "Pick one", 1, 3, 5, "flow"))
        self.assertEqual(texts.items, ["Easy", "Hard", "Extreme"])
        self.assertEqual(self.options.widgets.items, ["old widget"])   # the source array is untouched
        callback(2)
        callback(7)           # an index the game never sends is ignored
        self.assertEqual(stored, ["x"])

    def test_choice_plain_values_pairs_and_unknown_current(self):
        self.page.choice("Number", [1, 2, 3], lambda: 99, print)
        self.page.choice("Pairs", [("a", "Alpha"), ("b", "Beta")], lambda: "b", print)
        first, second = self.options.calls
        self.assertEqual((first[4], first[6].items), (0, ["1", "2", "3"]))
        self.assertEqual((second[4], second[6].items), (1, ["Alpha", "Beta"]))
        with self.assertRaises(ValueError):
            self.page.choice("Empty", [], lambda: 1, print)

    def test_color_row_without_and_with_an_enable_switch(self):
        stored, enabled = [], []
        self.page.color("Tint", lambda: 0x123456, stored.append)
        kind, label, description, on_val, shown, callback, current, flow = self.options.calls[0]
        self.assertEqual((kind, label, description, shown, current, flow),
                         ("color", "Tint", None, True, 0x123456, "flow"))
        self.assertIs(on_val(), True)          # always on: nothing to flip
        callback(0xFF8000)
        self.assertEqual(stored, [0xFF8000])
        self.page.color("Glow", lambda: 0xFFFFFF, print, enabled=(lambda: False, enabled.append))
        on_val, shown = self.options.calls[1][3:5]
        self.assertIs(shown, False)
        self.assertIs(on_val(), True)
        self.assertIs(on_val(), False)
        self.assertEqual(enabled, [True, False])

    def test_settings_page_picks_the_widget_per_setting(self):
        class Shown:
            flag = Setting(True, "Flag doc.")
            volume = Setting(3, "Volume doc.")
            volume.minimum, volume.maximum, volume.step = 0, 10, 1
            gain = Setting(0.5, "Gain doc.")
            gain.minimum, gain.maximum = 0.0, 1.0
            mode = Setting("b", "Mode doc.")
            mode.choices = ["a", "b"]
            tint = Setting(0xFFFFFF, "Tint doc.")
            tint.color = True
            unbounded = Setting(7, "No range, so no widget.")
            text = Setting("hello", "Free text, so no widget.")

            def __init__(self):
                self.flag, self.volume, self.gain, self.mode, self.tint = True, 4, 0.25, "a", 0x00FF00

        shown = Shown()
        menu.settings_page("Demo", shown)
        FakeRegistration.current = None

        class Toggles(WidgetOptions):
            def addToggleWidget(self, *args):
                self.calls.append(("toggle",) + args)

            def addSeparator(self, *args):
                pass

        options = Toggles()
        lines = []
        patcher = mock.patch.object(menu.PageBuilder, "_text_line", lambda self, text: lines.append(text))
        patcher.start()
        self.addCleanup(patcher.stop)
        menu._pages[0].build(menu.PageBuilder(options, None))
        self.assertEqual([call[0] for call in options.calls], ["toggle", "slider", "slider", "list", "color"])
        toggle, volume, gain, mode, tint = options.calls
        self.assertEqual(volume[3:5] + volume[8:10], (4.0, 1.0, 0.0, 10.0))
        volume[2](6.0)
        self.assertEqual((shown.volume, type(shown.volume)), (6, int))      # an int setting stays an int
        gain[2](0.75)
        self.assertEqual(shown.gain, 0.75)
        self.assertEqual((mode[4], mode[6].items), (0, ["a", "b"]))
        mode[3](1)
        self.assertEqual(shown.mode, "b")
        self.assertEqual(lines, ["Volume doc.", "Gain doc."])    # sliders have no subtitle: doc goes below
        self.assertEqual(tint[6], 0x00FF00)
        tint[5](0x102030)
        self.assertEqual(shown.tint, 0x102030)

    def test_loose_rows_for_the_new_widgets_share_the_mod_page(self):
        menu.slider("S", lambda: 1, print, 0, 2)
        menu.choice("C", [1, 2], lambda: 1, print)
        menu.color("K", lambda: 0, print)
        self.assertEqual([p.title for p in menu._pages], ["Demo"])
        menu._pages[0].build(self.page)
        self.assertEqual([call[0] for call in self.options.calls], ["slider", "list", "color"])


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
