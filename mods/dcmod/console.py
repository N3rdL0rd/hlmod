"""Commands for the game's debug console.

Dead Cells ships an in-game console (open it with `Ctrl+Shift+F1`); `dcmod` keeps
it enabled. Add your own commands to it:

    from dcmod import console

    @console.command("hello", "Say hello: /hello [name]")
    def hello(name="world"):
        console.log(f"Hello, {name}!")

Typed as `/hello Ada`, the command's arguments arrive as strings (split like a
shell: quote to keep spaces). A command that raises prints the error to the
console instead of reaching the game. Commands are owned by the registering
mod and vanish when it unloads.
"""
from __future__ import annotations

import logging
import shlex
from collections.abc import Callable
from typing import Any, overload

from modcore import Registration
from modcore._lifecycle import _activate

from . import globals

_log = logging.getLogger("dcmod.console")
_commands: dict[str, tuple[Callable[..., Any], str, Registration]] = {}


def log(text: str, color: int | None = None) -> None:
    """Print a line to the in-game console (and the terminal)."""
    print(text)
    if globals.CONSOLE is not None:
        globals.CONSOLE.log(text, 0xFFFFFF if color is None else color)


@overload
def command(name: str, help: str = "") -> Callable[[Callable[..., Any]], Callable[..., Any]]: ...
@overload
def command(name: str, help: str, function: Callable[..., Any]) -> Registration: ...
def command(name: str, help: str = "", function: Callable[..., Any] | None = None):
    """Register `/name`. Use as a decorator, or pass `function` to get a
    `Registration` back."""
    def add(callback: Callable[..., Any]) -> Registration:
        if name in _commands:
            raise ValueError(f"Console command /{name} is already registered")

        def remove() -> None:
            _commands.pop(name, None)

        registration = Registration(remove)
        _commands[name] = (callback, help, registration)
        return registration

    if function is not None:
        return add(function)

    def decorator(callback: Callable[..., Any]) -> Callable[..., Any]:
        add(callback)
        return callback

    return decorator


def dispatch(line: str) -> bool:
    """Run a typed line if it names a registered command. Returns whether it did."""
    text = line.strip()
    if text.startswith("/"):
        text = text[1:]
    if not text:
        return False
    try:
        parts = shlex.split(text)
    except ValueError:
        return False
    entry = _commands.get(parts[0])
    if entry is None:
        return False
    callback, help_text, registration = entry
    with _activate(registration.owner):
        try:
            callback(*parts[1:])
        except Exception as error:
            _log.exception("Console command /%s failed", parts[0])
            log(f"/{parts[0]}: {type(error).__name__}: {error}", 0xFF5555)
            if help_text:
                log(help_text)
    return True
