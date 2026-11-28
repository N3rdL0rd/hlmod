"""Line-oriented backend for hlmod's native REPL server (see hlmod_repl.c).

Each TCP connection gets its own persistent namespace and its own
`code.InteractiveInterpreter`, exactly like `python3 -i`: single-line
statements/expressions run immediately, and multi-line compound statements
(`if ...:`, `def ...:`) are buffered until complete. A handful of shorthand
commands are checked first for quick introspection without importing
anything by hand; everything else is evaluated as Python. `open_connection`,
`handle_line`, and `close_connection` are called only from the native REPL
thread, under the GIL - never call these directly from a mod.
"""

import code
import io
import traceback
from contextlib import redirect_stderr, redirect_stdout
from typing import Any

from . import _hooks, _lifecycle

_PROMPT = ">>> "
_CONTINUATION_PROMPT = "... "
_BANNER = "hlmod REPL. Type Python, or one of: help, mods, hooks, skipped.\n"


class _Connection:
    __slots__ = ("namespace", "interpreter", "buffer")

    def __init__(self) -> None:
        self.namespace: dict[str, Any] = {"__name__": "__hlmod_repl__"}
        self.interpreter = code.InteractiveInterpreter(self.namespace)
        self.buffer: list[str] = []


_connections: dict[int, _Connection] = {}


def _list_mods() -> str:
    lines = []
    for mod in _lifecycle._mods.values():
        version = f" {mod.version}" if mod.version else ""
        resolved = {dep: ver for dep, ver in mod.resolved.items()}
        lines.append(f"{mod.id}{version} [{mod.state}] deps={list(mod.dependencies)} resolved={resolved}\n")
    for skipped in _lifecycle._skipped_mods:
        version = f" {skipped.version}" if skipped.version else ""
        lines.append(f"{skipped.id or skipped.module_name}{version} [skipped]\n")
        lines.extend(f"    - {reason}\n" for reason in skipped.reasons)
    return "".join(lines) or "(no mods loaded)\n"


def _list_hooks() -> str:
    if not _hooks._chains:
        return "(no native hooks registered)\n"
    lines = []
    for findex, chain in sorted(_hooks._chains.items()):
        for priority, callback, registration, _ in chain.entries:
            owner = registration.owner.id if registration.owner is not None else "<unowned>"
            lines.append(f"findex={findex} priority={priority} owner={owner} callback={callback!r}\n")
    return "".join(lines)


def _list_skipped() -> str:
    records = _hooks.skipped_hooks()
    if not records:
        return "(no optional hooks skipped)\n"
    return "".join(
        f"mod={record.mod_id or '<unowned>'} target={record.target} reason={record.reason}\n"
        for record in records
    )


_COMMANDS = {
    "help": lambda: "Commands: help, mods, hooks, skipped. Anything else is evaluated as Python.\n",
    "mods": _list_mods,
    "hooks": _list_hooks,
    "skipped": _list_skipped,
}


def open_connection(connection_id: int) -> str:
    _connections[connection_id] = _Connection()
    return _BANNER + _PROMPT


def close_connection(connection_id: int) -> None:
    _connections.pop(connection_id, None)


def handle_line(connection_id: int, line: str) -> str:
    connection = _connections.get(connection_id)
    if connection is None:
        return ""  # closed from under us (e.g. shutdown mid-line); nothing to say

    stripped = line.strip()
    if not connection.buffer and stripped in _COMMANDS:
        return _COMMANDS[stripped]() + _PROMPT

    connection.buffer.append(line)
    source = "\n".join(connection.buffer)
    output = io.StringIO()
    try:
        with redirect_stdout(output), redirect_stderr(output):
            needs_more = connection.interpreter.runsource(source, "<hlmod-repl>")
    except SystemExit:
        # exit()/quit() would otherwise propagate as a GIL-boundary error;
        # disconnecting is the REPL's actual exit mechanism.
        connection.buffer.clear()
        return "exit()/quit() are disabled here; disconnect instead.\n" + _PROMPT
    except BaseException:
        connection.buffer.clear()
        return traceback.format_exc() + _PROMPT

    if needs_more:
        return output.getvalue() + _CONTINUATION_PROMPT
    connection.buffer.clear()
    return output.getvalue() + _PROMPT
