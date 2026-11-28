"""dcmod.lang's translatable text (`key`, `text`, `LazyText`), the fallback
chain, `.po` integration and dcmod's own `fr` table. The game's `Lang` is faked."""

import ast
import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import dcmod_fakes

ROOT = Path(__file__).resolve().parents[2]

_modcore = types.ModuleType("modcore")
_modcore.Registration = dcmod_fakes.FakeRegistration
with mock.patch.dict(sys.modules, {"modcore": _modcore, "dcmod": None}):
    lang, texts = dcmod_fakes.load_dcmod_text()
for name in ("dcmod", "dcmod.lang", "dcmod._texts"):
    sys.modules.pop(name, None)

console_args = dcmod_fakes._load("dcmod_console_args_lang_test", "mods/dcmod/_console_args.py")


class TextTests(unittest.TestCase):
    def setUp(self):
        modules, self.game = dcmod_fakes.fake_game_modules("fr")
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.registrations = []

    def add(self, table, language=None):
        registration = lang.add(table, language)
        self.addCleanup(registration.close)

    def test_str_is_not_touched_and_lazy_text_renders(self):
        self.assertEqual(lang.render("plain {x}"), "plain {x}")
        self.assertIsNone(lang.render(None))
        self.assertEqual(lang.render(lang.key("K", "Default")), "Default")

    def test_current_language_wins_then_english_then_default_then_key(self):
        self.add({"K": "Bonjour"}, "fr")
        self.add({"K": "Hello", "ONLY_EN": "English only"}, "en")
        self.assertEqual(str(lang.key("K", "Default")), "Bonjour")
        self.assertEqual(str(lang.key("ONLY_EN", "Default")), "English only")
        self.assertEqual(str(lang.key("MISSING", "Default")), "Default")
        self.assertEqual(str(lang.key("MISSING")), "MISSING")

    def test_game_table_sits_between_current_language_and_english(self):
        self.game.t = dcmod_fakes.FakeGameTexts({"OPTIONS": "Options (jeu)"})
        self.add({"OPTIONS": "Options (en)"}, "en")
        self.assertEqual(str(lang.key("OPTIONS", "x")), "Options (jeu)")

    def test_regional_language_uses_its_base_language_table(self):
        self.game.LANG = "zh-tw"
        self.add({"K": "base"}, "zh")
        self.assertEqual(str(lang.key("K")), "base")
        self.add({"K": "exact"}, "zh-tw")
        self.assertEqual(str(lang.key("K")), "exact")

    def test_language_change_is_picked_up_on_every_resolution(self):
        self.add({"K": "Bonjour"}, "fr")
        self.add({"K": "Hello"}, "en")
        label = lang.key("K")
        self.assertEqual(str(label), "Bonjour")
        self.game.LANG = "en"
        self.assertEqual(str(label), "Hello")
        self.game.LANG = "de"      # no German table: English
        self.assertEqual(str(label), "Hello")

    def test_params_in_both_syntaxes_single_pass(self):
        self.add({"N": "{count} items, ::count:: total, {unknown}"}, "fr")
        self.assertEqual(str(lang.key("N", count=3)), "3 items, 3 total, {unknown}")
        self.assertEqual(str(lang.key("N").format(count=4)), "4 items, 4 total, {unknown}")
        self.assertEqual(str(lang.key("X", "{a}", a="{b}", b="no")), "{b}")
        self.assertEqual(str(lang.key("D", "Hi {name}", name="you")), "Hi you")

    def test_no_game_means_english_table_and_defaults(self):
        with mock.patch.dict(sys.modules, {"stubs": None}):
            self.add({"K": "Hello"}, "en")
            self.assertEqual(str(lang.key("K", "d")), "Hello")
            self.assertEqual(str(lang.key("Z", "d")), "d")

    def test_lazy_text_behaves_like_text_in_formatting_and_concatenation(self):
        label = lang.key("K", "Hi")
        self.assertEqual(f"[{label}]", "[Hi]")
        self.assertEqual("> " + label, "> Hi")
        self.assertEqual(label + "!", "Hi!")
        self.assertEqual(f"{label:>4}", "  Hi")
        self.assertEqual(label, lang.key("K", "Hi"))

    def test_po_file_feeds_lazy_text(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fr.po"
            path.write_text('msgid "MY_LABEL"\nmsgstr "Étiquette {n}"\n', encoding="utf-8")
            registration = lang.add_file(path, "fr")
            try:
                self.assertEqual(str(lang.key("MY_LABEL", "Label {n}", n=2)), "Étiquette 2")
                self.game.LANG = "en"
                self.assertEqual(str(lang.key("MY_LABEL", "Label {n}", n=2)), "Label 2")
            finally:
                registration.close()
        self.assertEqual(str(lang.key("MY_LABEL", "Label")), "Label")


class DcmodTablesTests(unittest.TestCase):
    def setUp(self):
        modules, self.game = dcmod_fakes.fake_game_modules("fr")
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_every_key_used_has_an_english_text_and_fr_has_no_strays(self):
        self.assertFalse(set(texts.FR) - set(texts.EN) - self.setting_keys())

    def setting_keys(self):
        tree = ast.parse((ROOT / "mods/dcmod/settings.py").read_text(encoding="utf-8"))
        names = [n.targets[0].id for n in ast.walk(tree) if isinstance(n, ast.Assign)
                 and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Call)
                 and getattr(n.value.func, "id", "") == "_Setting"]
        return {f"DCMOD_SETTING_{n.upper()}{suffix}" for n in names for suffix in ("", "_DOC")}

    def test_french_placeholders_match_english(self):
        import re
        names = lambda text: sorted(re.findall(r"\{(\w+)\}", text))
        for key, text in texts.FR.items():
            if key in texts.EN:
                self.assertEqual(names(text), names(texts.EN[key]), key)

    def test_dcmod_text_follows_the_language_and_can_be_overridden(self):
        lazy = texts.T("MENU_MODS_MANY", count=3)
        self.assertEqual(str(lazy), texts.FR["MENU_MODS_MANY"].format(count=3))      # texts.py registers `en` and `fr` on import
        self.game.LANG = "en"
        self.assertEqual(str(lazy), "3 mod pages")
        self.game.LANG = "de"                               # no German table: English
        self.assertEqual(str(lazy), "3 mod pages")
        registration = lang.add({"MENU_MODS_MANY": "{count} Modseiten"}, "de")
        try:
            self.assertEqual(str(lazy), "3 Modseiten")
        finally:
            registration.close()

    def test_console_errors_translate_with_their_argument_label(self):
        def command(count: int): ...

        spec = console_args.Spec.from_function("f", command)
        with self.assertRaises(console_args.ArgError) as caught:
            spec.parse([console_args.Token("abc")])
        self.assertEqual(str(caught.exception), "count: 'abc' is not an integer")
        self.assertEqual(caught.exception.localised(lang.text), "count: " + texts.FR["CONSOLE_ERR_NOT_INT"].format(value="'abc'"))
        self.game.LANG = "en"
        self.assertEqual(caught.exception.localised(lang.text), "count: 'abc' is not an integer")


if __name__ == "__main__":
    unittest.main()
