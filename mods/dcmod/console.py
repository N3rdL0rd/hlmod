"""Commands for the game's debug console.

Dead Cells ships an in-game console (open it with `Ctrl+Shift+F1`); `dcmod` keeps
it enabled. Add your own commands to it:

    from dcmod import console

    @console.command("give", "Give the hero an item")
    def give(item: str, count: int = 1, *, loud: bool = False):
        ...                      # /give Sword 3 --loud

The signature is the command's argument syntax: annotations (`str`, `int`,
`float`, `bool`, `Enum`, `Literal`, `Optional[...]`, `*args: T`) convert the typed
words, keyword-only `bool`s are `--flags` and other keyword-only parameters are
`--name value` options. A line that does not fit prints the reason and a usage
line (`/give <item:str> [count:int=1] [--loud]`) instead of an exception (those
messages, and `help`, can be translated: pass `lang.key(...)` as `help`). Your
commands appear in the game's own `/help`, complete with Tab, and vanish when
the registering mod unloads. See `docs/dcmod-console.md`.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import modcore
from modcore import HookContext, Registration, hook
from modcore._lifecycle import _activate

from . import globals, lang
from ._console_args import ArgError, Spec, Token, common_prefix, tokenize
from ._texts import T
from .settings import settings

_log = logging.getLogger("dcmod.console")

_WHITE = 0xFFFFFF
_RED = 0xFF5555
_YELLOW = 0xFFD24D
_GRAY = 0xAAAAAA


@dataclass
class _Command:
    name: str
    function: Callable[..., Any]
    help: lang.Text
    aliases: tuple[str, ...]
    spec: Spec
    registration: Registration

    def help_line(self) -> str:
        names = "|".join((self.name, *self.aliases))
        usage = self.spec.usage()
        line = "/" + names + usage[len(self.name) + 1:]
        help = str(lang.render(self.help))  # resolved now, in the current language
        return f"{line} : {help}" if help else line


_commands: dict[str, _Command] = {}  # canonical name -> command
_aliases: dict[str, str] = {}  # alias -> canonical name


def log(text: lang.Text, color: int | None = None) -> None:
    """Print a line to the in-game console (and the terminal)."""
    text = str(lang.render(text))
    print(text)
    if globals.CONSOLE is not None:
        globals.CONSOLE.log(text, _WHITE if color is None else color)


def run(line: str) -> None:
    """Run a command line as if typed into the console (the leading `/` is optional)."""
    if globals.CONSOLE is None:
        raise RuntimeError("the in-game console does not exist yet (wait for events.console_ready)")
    globals.CONSOLE.runCommand(line)


# -- registration -------------------------------------------------------------

def _owner_label(registration: Registration) -> str:
    return f"mod {registration.owner.id!r}" if registration.owner is not None else "the REPL"


def _check_name(name: str) -> str:
    text = name[1:] if name.startswith("/") else name
    if not text or any(c.isspace() or c in "\"'\\" for c in text):
        raise ValueError(f"Invalid console command name {name!r}: use a non-empty word without "
                         "spaces, quotes or backslashes")
    return text


def _lookup(name: str) -> _Command | None:
    name = _aliases.get(name, name)
    return _commands.get(name)


def add_command(name: str, function: Callable[..., Any], help: lang.Text = "",
                aliases: Iterable[str] = ()) -> Registration:
    """Register `/name` (and `/alias` for each alias) to run `function`.

    Arguments are parsed from `function`'s signature; see the module docs. If
    `help` is empty the first line of the docstring is used. Returns a
    `Registration` (it is also closed automatically when the owning mod unloads).
    Raises `ValueError` if a name is taken, naming who owns it."""
    name = _check_name(name)
    if isinstance(aliases, str):
        aliases = (aliases,)
    alias_names = tuple(dict.fromkeys(_check_name(a) for a in aliases))
    spec = Spec.from_function(name, function)
    if not help and function.__doc__:
        help = function.__doc__.strip().splitlines()[0]

    for taken in (name, *alias_names):
        existing = _lookup(taken)
        if existing is not None:
            raise ValueError(f"Console command /{taken} is already registered by "
                             f"{_owner_label(existing.registration)}"
                             + (f" (as /{existing.name})" if existing.name != taken else ""))
    if name in alias_names:
        raise ValueError(f"Console command /{name} lists itself as an alias")

    def remove() -> None:
        _commands.pop(name, None)
        for alias in alias_names:
            _aliases.pop(alias, None)

    registration = Registration(remove)
    _commands[name] = _Command(name, function, help, alias_names, spec, registration)
    for alias in alias_names:
        _aliases[alias] = name
    return registration


def command(name: str | Callable[..., Any] | None = None, help: lang.Text = "", *,
            aliases: Iterable[str] = ()) -> Any:
    """Decorator: register the function as `/name` (default: the function's name).

        @console.command("cells", "Add cells", aliases=("c",))
        def cells(amount: int = 100): ...

    The decorated function is returned unchanged, so it stays callable."""
    if callable(name):  # bare `@console.command`
        add_command(name.__name__, name)
        return name

    def decorator(function: Callable[..., Any]) -> Callable[..., Any]:
        add_command(name or function.__name__, function, help, aliases)
        return function

    return decorator


# -- dispatch -----------------------------------------------------------------

def dispatch(line: str, console: Any = None) -> bool:
    """Run a typed line if it names a registered command. Returns whether it did."""
    text = line.strip()
    if text.startswith("/"):
        text = text[1:]
    tokens = tokenize(text)
    if not tokens.items:
        return False
    entry = _lookup(tokens.items[0].text)
    if entry is None:
        return False

    console = console if console is not None else globals.CONSOLE
    if console is not None:  # the game's own history, for the up arrow
        try:
            console.logs.push(text)
            console.logIndex = -1
        except Exception:
            _log.debug("Could not add %r to the console history", text, exc_info=True)
    if tokens.unbalanced is not None:
        log(T("CONSOLE_UNCLOSED_QUOTE", name=entry.name, quote=tokens.unbalanced), _YELLOW)

    with _activate(entry.registration.owner):
        try:
            args, kwargs = entry.spec.parse(tokens.items[1:])
        except ArgError as error:
            log(f"/{entry.name}: {error.localised(lang.text)}", _RED)
            log(T("CONSOLE_USAGE", usage=entry.spec.usage()), _GRAY)
            return True
        try:
            result = entry.function(*args, **kwargs)
        except Exception as error:
            _log.exception("Console command /%s failed", entry.name)
            log(f"/{entry.name}: {type(error).__name__}: {error}", _RED)
            return True
    if result is not None:
        log(str(result))
    return True


# -- help and completion ------------------------------------------------------

def _game_names(console: Any) -> list[str]:
    """Names and aliases of the game's own commands (best effort)."""
    names: list[str] = []
    for table in (console.commands, console.aliases):
        try:
            keys = table.keys()
            while keys.hasNext():
                names.append(str(keys.next()))
        except Exception:
            _log.debug("Could not list the game's console commands", exc_info=True)
    return names


def _complete(console: Any) -> None:
    text = str(console.tf.text).replace("\t", "")
    start = 1 if text.startswith("/") else 0
    body = text[start:]
    stripped = body.lstrip()
    lead = start + len(body) - len(stripped)
    head, space, rest = stripped.partition(" ")
    candidates: list[str]
    if not space:
        partial_raw = head
        candidates = sorted({*_commands, *_aliases, *_game_names(console)})
    else:
        entry = _lookup(head)
        if entry is None:
            return
        tokens = tokenize(rest)
        items = list(tokens.items)
        ends_open = not rest or rest[-1].isspace()
        partial_raw = "" if ends_open else rest.rsplit(None, 1)[-1]
        if not ends_open:
            if tokens.unbalanced is not None or items[-1].quoted or "\\" in partial_raw:
                return
            partial: Token = items.pop()
        else:
            partial = Token("")
        candidates = entry.spec.candidates(items, partial.text)
    prefix = partial_raw if not space else partial.text
    matches = sorted({c for c in candidates if c.lower().startswith(prefix.lower())})
    if not matches:
        return
    completion = matches[0] if len(matches) == 1 else common_prefix(matches)
    if len(matches) > 1:
        log("  ".join(matches), _GRAY)
    if len(completion) < len(prefix):
        completion = prefix
    if any(c.isspace() for c in completion):
        completion = '"' + completion + '"'
    new_text = text[:len(text) - len(partial_raw)] + completion + (" " if len(matches) == 1 else "")
    console.tf.set_text(new_text)
    console.tf.cursorIndex = len(new_text)


@hook("h2d.Console.handleCommand", optional=True, safe=True)
def _hook_handle_command(context: HookContext[[Any, Any], None], this: Any, line: Any) -> None:
    if line is None or not dispatch(str(line), this):
        context.call_next(this, line)


@hook("h2d.Console.showHelp", optional=True, safe=True)
def _hook_show_help(context: HookContext[[Any, Any], None], this: Any, name: Any) -> None:
    if name is not None:
        entry = _lookup(str(name).lstrip("/"))
        if entry is not None:
            log(entry.help_line())
            return
        try:
            return context.call_next(this, name)
        except RuntimeError as error:  # the game throws "Command not found"
            if "Command not found" not in str(error):
                raise
            return log(T("CONSOLE_NOT_FOUND", name=name), _RED)
    context.call_next(this, name)
    for entry in sorted(_commands.values(), key=lambda c: c.name):
        log(entry.help_line())


@hook("h2d.Console.handleKey", optional=True, safe=True)
def _hook_handle_key(context: HookContext[[Any, Any], None], this: Any, event: Any) -> None:
    if event.keyCode == 9 and this.bg.visible:  # Tab
        event.cancel = True
        _complete(this)
        return
    context.call_next(this, event)


@hook("h2d.Console.show", optional=True, safe=True)
def _hook_show(context: HookContext[[Any], None], this: Any) -> None:
    """The game's console fades its log text out a few seconds after the last
    line and then never shows it again until a new line arrives, so opening the
    console afterwards shows an empty log. Bring the history back on open."""
    context.call_next(this)
    text = this.logTxt
    if text is not None:
        text.set_visible(True)
        text.alpha = 1.0


# -- logger routing -----------------------------------------------------------

_LEVEL_COLORS = ((logging.ERROR, _RED), (logging.WARNING, _YELLOW), (logging.INFO, _WHITE),
                 (0, _GRAY))


class _ConsoleLogHandler(logging.Handler):
    """Mirrors `hlmod.*` log records into the in-game console while
    `settings.mirror_logs_to_console` is on."""

    _dcmod_console = True

    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(logging.Formatter("[%(name)s] %(levelname)s: %(message)s"))
        self._busy = False

    def emit(self, record: logging.LogRecord) -> None:
        console = globals.CONSOLE
        if (console is None or self._busy or not settings.mirror_logs_to_console
                or threading.current_thread() is not threading.main_thread()):
            return
        self._busy = True  # the console's own log may log
        try:
            color = next(c for level, c in _LEVEL_COLORS if record.levelno >= level)
            for line in self.format(record).splitlines():
                console.log(line, color)
        except Exception:
            self.handleError(record)
        finally:
            self._busy = False


def _install_log_handler() -> None:
    logger = modcore.get_logger("hlmod")  # also installs modcore's own stdout handler first
    for stale in [h for h in logger.handlers if getattr(h, "_dcmod_console", False)]:
        logger.removeHandler(stale)  # left behind by a previous load of this module
    handler = _ConsoleLogHandler()
    logger.addHandler(handler)
    Registration(lambda: logger.removeHandler(handler))


_install_log_handler()
