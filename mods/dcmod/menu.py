"""Entries in the game's options menu.

    from dcmod import menu

    menu.button("My Mod: reset stats", reset_stats)
    menu.toggle("My Mod: cheats", lambda: cfg["cheats"], lambda on: cfg.__setitem__("cheats", on))

Entries are appended to the main options page (`ui.Options.showMain`) in
registration order, every time it is built (buttons and toggles only: the game's
slider widget takes more arguments than hlmod can pass in one call), and are owned by the registering
mod - unload it and they vanish from the next build. Callbacks that raise are
logged; they never reach the game's UI code. Labels are shown as given (the
game does not localise them; pass `dcmod.lang.t(...)` for translated text).
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from modcore import Registration
from modcore._lifecycle import _activate

_log = logging.getLogger("dcmod.menu")


class _Entry:
    def __init__(self, kind: str, label: str, description: str | None, **details: Any) -> None:
        self.kind = kind
        self.label = label
        self.description = description
        self.details = details
        self.registration: Registration


_entries: list[_Entry] = []


def _register(entry: _Entry) -> Registration:
    _entries.append(entry)

    def remove() -> None:
        _entries.remove(entry)

    entry.registration = Registration(remove)
    return entry.registration


def _guard(entry: _Entry, function: Callable[..., Any], default: Any = None) -> Callable[..., Any]:
    def run(*args: Any) -> Any:
        with _activate(entry.registration.owner):
            try:
                return function(*args)
            except Exception:
                _log.exception("Menu entry %r failed", entry.label)
                return default
    return run


def button(label: str, on_click: Callable[[], None], *, description: str | None = None) -> Registration:
    """A row that calls `on_click()` when chosen."""
    return _register(_Entry("button", label, description, on_click=on_click))


def toggle(label: str, get: Callable[[], bool], set: Callable[[bool], None], *,
           description: str | None = None) -> Registration:
    """An on/off row. `get()` supplies the state each time the page is built;
    `set(new_state)` is called when the player flips it."""
    return _register(_Entry("toggle", label, description, get=get, set=set))


def _nullable(method: Callable[..., Any], position: int, value: Any) -> Any:
    """Box `value` for a nullable-primitive parameter (a typed native reference
    in the stubs: `HlRef[Any] | None`). `position` counts `this` as 0."""
    from hlmod import function_type_index, inspect_native
    from hlobj import HlRef

    arguments = inspect_native(function_type_index(method.__hl_findex__))["arguments"]
    return HlRef.create(arguments[position]["type_index"], value)


def build(options: Any) -> None:
    """Add every registered entry to a freshly built options page."""
    for entry in tuple(_entries):
        details = entry.details
        if entry.kind == "button":
            callback = _guard(entry, details["on_click"])
            options.addSimpleWidget(entry.label, entry.description, callback, None, None)
        elif entry.kind == "toggle":
            state = {"on": bool(_guard(entry, details["get"], False)())}

            def flip(entry=entry, state=state, set=details["set"]) -> bool:
                state["on"] = not state["on"]
                _guard(entry, set)(state["on"])
                return state["on"]

            options.addToggleWidget(entry.label, entry.description, flip,
                                    _nullable(type(options).addToggleWidget, 4, state["on"]), None)
