"""Shared fakes for dcmod's pure-Python tests: `dcmod.lang` and `dcmod._texts`
loaded by path under a fake `dcmod` package, plus a fake game `Lang`."""

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class FakeRegistration:
    current = None

    def __init__(self, close):
        self._close = close

    def close(self):
        self._close()


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_dcmod_text():
    """Install a fake `dcmod` package (with real `lang` and `_texts`) in
    `sys.modules` and return `(lang, texts)`. Needs `modcore.Registration` in
    `sys.modules` already (tests that load menu.py install their own fake)."""
    package = types.ModuleType("dcmod")
    package.__path__ = []
    sys.modules["dcmod"] = package
    package.lang = _load("dcmod.lang", "mods/dcmod/lang.py")
    package._texts = _load("dcmod._texts", "mods/dcmod/_texts.py")
    return package.lang, package._texts


class FakeGameTexts:
    """What `Lang.t` is for the lookups dcmod makes: `.texts.exists(key)` and `.get(key, params)`."""

    def __init__(self, texts):
        self.texts = types.SimpleNamespace(exists=lambda key: key in texts)
        self._texts = texts

    def get(self, key, params):
        return self._texts.get(key, key)


def fake_game_modules(language, game_texts=None):
    """`stubs.Lang` and `hlobj.HlDynObject` fakes, for `patch.dict(sys.modules, ...)`."""
    lang_class = types.SimpleNamespace(LANG=language, t=FakeGameTexts(game_texts or {}))
    stubs = types.ModuleType("stubs")
    stubs.Lang = lang_class
    hlobj = types.ModuleType("hlobj")
    hlobj.HlDynObject = dict
    return {"stubs": stubs, "hlobj": hlobj}, lang_class
