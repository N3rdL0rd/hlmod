"""The hxbit serializer hooks in `dcmod.hooks`: what each emits, in which order relative to the
game's own call, and that the by-reference `savePosition`/`position` argument reaches the game
unchanged. `hooks.py` is loaded with the game modules faked and `modcore.hook` recording targets."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
NAMES = ("modcore", "stubs", "stubs.ui", "stubs.h2d", "stubs.pr", "dcmod", "dcmod.settings", "dcmod.util")
SIBLINGS = ("builds", "console", "debug", "events", "game_command", "globals", "lang", "menu", "persist", "saves", "weapons")


class FakeHookContext:
    """Subscriptable like the real `HookContext[[args], result]` annotations in `hooks.py`."""

    def __class_getitem__(cls, item):
        return cls


class Emitter:
    def __init__(self, calls, name):
        self.calls, self.name = calls, name

    def emit(self, *args):
        self.calls.append((self.name, args))


def load_hooks(calls):
    hooks = {}

    def hook(target, **_options):
        def register(function):
            hooks[target] = function
            return function
        return register

    fakes = {name: mock.MagicMock() for name in NAMES}
    fakes["modcore"] = types.SimpleNamespace(HookContext=FakeHookContext, hook=hook)
    package = types.ModuleType("dcmod")
    package.__path__ = []
    events = types.SimpleNamespace(**{name: Emitter(calls, name) for name in (
        "serialize_begin_save", "serialize_end_save", "serialize_begin_load", "serialize_end_load")})
    for sibling in SIBLINGS:
        setattr(package, sibling, events if sibling == "events" else mock.MagicMock())
    fakes["dcmod"] = package
    with mock.patch.dict(sys.modules, fakes):
        spec = importlib.util.spec_from_file_location("dcmod.hooks", ROOT / "mods/dcmod/hooks.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return hooks


class Context:
    """`HookContext`: `call_next` records its arguments in the shared call list."""

    def __init__(self, calls, result=None):
        self.calls, self.result = calls, result

    def call_next(self, *args):
        self.calls.append(("game", args))
        return self.result


class SerializerHookTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.hooks = load_hooks(self.calls)

    def test_save_events_follow_the_game_call_and_report_position(self):
        serializer, data = object(), object()
        self.hooks["hxbit.Serializer.beginSave"](Context(self.calls), serializer)
        position = types.SimpleNamespace(value=12)
        result = self.hooks["hxbit.Serializer.endSave"](Context(self.calls, data), serializer, position)
        self.assertIs(result, data)
        self.assertEqual([name for name, _ in self.calls],
                         ["game", "serialize_begin_save", "game", "serialize_end_save"])
        self.assertEqual(self.calls[3][1], (serializer, data, 12))
        self.assertIs(self.calls[2][1][1], position)  # the caller's own reference goes on to the game

    def test_omitted_position_is_zero_and_stays_omitted_for_the_game(self):
        serializer, data = object(), object()
        self.hooks["hxbit.Serializer.endSave"](Context(self.calls, data), serializer, None)
        self.hooks["hxbit.Serializer.beginLoad"](Context(self.calls), serializer, data, None)
        self.assertEqual(self.calls[1][1], (serializer, data, 0))
        self.assertEqual(self.calls[2][1], (serializer, data, 0))
        self.assertIsNone(self.calls[3][1][2])

    def test_load_events_wrap_the_game_call(self):
        serializer, data = object(), object()
        position = types.SimpleNamespace(value=59)
        self.hooks["hxbit.Serializer.beginLoad"](Context(self.calls), serializer, data, position)
        self.hooks["hxbit.Serializer.endLoad"](Context(self.calls), serializer)
        self.assertEqual([name for name, _ in self.calls],
                         ["serialize_begin_load", "game", "serialize_end_load", "game"])
        self.assertEqual(self.calls[0][1], (serializer, data, 59))


class HeaderParserTests(unittest.TestCase):
    """`tools/hxbit_probe.parse_hxs_header`/`scan_streams`: the stream layout `Serializer.endSave` writes."""

    @staticmethod
    def stream(classes, prefix=b""):
        def varstring(text):
            raw = text.encode()
            return bytes([len(raw) + 1]) + raw
        body = varstring("HXS") + b"\x01"
        for name, index, crc in classes:
            body += varstring(name) + bytes([index >> 8, index & 255]) + crc.to_bytes(4, "little", signed=True)
        return prefix + body + b"\x00"

    def test_header_lists_classes_and_scan_finds_streams_in_a_payload(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            import hxbit_probe
        finally:
            sys.path.remove(str(ROOT / "tools"))
        classes = [("tool.InventItem", 690, -5), ("User", 252, 77)]
        first = self.stream(classes)
        self.assertEqual(hxbit_probe.parse_hxs_header(first), classes)
        payload = b"\x07\x00\x00\x00junk" + self.stream(classes[:1]) + b"tail" + self.stream(classes, b"xy")
        found = hxbit_probe.scan_streams(payload)
        self.assertEqual([c for _, c in found], [classes[:1], classes])
        with self.assertRaises(ValueError):
            hxbit_probe.parse_hxs_header(b"\x04ABC\x01\x00")


if __name__ == "__main__":
    unittest.main()
