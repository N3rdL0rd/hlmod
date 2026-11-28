"""Names instead of indices: resolving, substituting and fingerprinting.

Function, type and global indices change between game builds; names mostly do
not. This module builds name tables over a loaded crashlink `Bytecode`, turns
`@fn(...)`/`@type(...)` references in a patch body into the indices of *this*
build, and computes a build-independent fingerprint of a function (its hlasm
with every index replaced by the name it refers to and debug positions
stripped), so "the game changed this function" is detectable across builds.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from typing import Any

PRIMITIVES = {
    "void": 0, "u8": 1, "u16": 2, "i32": 3, "i64": 4, "f32": 5, "f64": 6, "bool": 7, "bytes": 8, "dyn": 9,
    "array": 12, "type": 13,
}
_KIND_NAMES = {0: "void", 1: "u8", 2: "u16", 3: "i32", 4: "i64", 5: "f32", 6: "f64", 7: "bool", 8: "bytes", 9: "dyn",
               10: "fun", 11: "obj", 12: "array", 13: "type", 14: "ref", 15: "virtual", 16: "dynobj", 17: "abstract",
               18: "enum", 19: "null", 20: "method", 21: "struct", 22: "packed"}

_REFERENCE = re.compile(r"@(fn|type|prim|native|global)\(([^()]*)\)")
_INDEX = re.compile(r"\b([ftg])@(\d+)\b")
_POSITION = re.compile(r"\s+@-?\d+:-?\d+\s*$")
_FIRST_POSITION = re.compile(r"@(-?\d+):(-?\d+)")


class SymbolError(LookupError):
    """A name in a patch does not resolve (or is ambiguous) in this bytecode."""


def kind_of(type_) -> int:
    kind = type_.kind
    return int(getattr(kind, "value", kind))


class Symbols:
    def __init__(self, code: Any) -> None:
        self.code = code
        self._functions: dict[str, list[int]] | None = None
        self._function_names: dict[int, str] = {}
        self._natives: dict[tuple[str, str], int] = {}
        self._types: dict[str, list[int]] | None = None
        self._type_labels: dict[int, str] = {}
        self._first_of_kind: dict[int, int] = {}

    # -- tables (built lazily: the function table is a couple of seconds) --

    def _build_functions(self) -> dict[str, list[int]]:
        if self._functions is None:
            table: dict[str, list[int]] = {}
            for function in self.code.functions:
                name = self.code.full_func_name(function)
                index = function.findex.value
                table.setdefault(name, []).append(index)
                self._function_names[index] = name
            for native in self.code.natives:
                lib, name = native.lib.resolve(self.code), native.name.resolve(self.code)
                index = native.findex.value
                self._natives[(lib, name)] = index
                self._function_names[index] = f"{lib}.{name}"
            self._functions = table
        return self._functions

    def _build_types(self) -> dict[str, list[int]]:
        if self._types is None:
            table: dict[str, list[int]] = {}
            for index, type_ in enumerate(self.code.types):
                self._first_of_kind.setdefault(kind_of(type_), index)
                definition = type_.definition
                name_ref = getattr(definition, "name", None)
                if name_ref is None:
                    continue
                try:
                    name = name_ref.resolve(self.code)
                except Exception:
                    continue
                if name:
                    table.setdefault(name, []).append(index)
                    self._type_labels[index] = name
            self._types = table
        return self._types

    # -- resolution ---------------------------------------------------------

    def _unique(self, table: dict[str, list[int]], name: str, what: str) -> int:
        found = table.get(name)
        if not found:
            close = difflib.get_close_matches(name, table, n=4, cutoff=0.6)
            hint = f"; did you mean {', '.join(repr(c) for c in close)}?" if close else ""
            raise SymbolError(f"no {what} named {name!r} in this bytecode{hint}")
        if len(found) > 1:
            raise SymbolError(f"{what} name {name!r} is ambiguous ({len(found)} matches: {found[:5]})")
        return found[0]

    def function(self, name: str) -> int:
        return self._unique(self._build_functions(), name, "function")

    def native(self, lib: str, name: str) -> int:
        self._build_functions()
        try:
            return self._natives[(lib, name)]
        except KeyError:
            raise SymbolError(f"no native {lib}.{name} in this bytecode") from None

    def type(self, name: str) -> int:
        return self._unique(self._build_types(), name, "type")

    def global_(self, name: str) -> int:
        """The global holding a class's (or enum's) static data."""
        index = self.type(name)
        try:
            value = int(self.code.types[index].definition._global.value)
        except AttributeError:
            raise SymbolError(f"type {name!r} has no global") from None
        if value <= 0:
            raise SymbolError(f"type {name!r} has no global")
        return value - 1

    def prim(self, kind: str) -> int:
        self._build_types()
        number = PRIMITIVES.get(kind.lower())
        if number is None:
            raise SymbolError(f"unknown primitive kind {kind!r}; known: {', '.join(PRIMITIVES)}")
        try:
            return self._first_of_kind[number]
        except KeyError:
            raise SymbolError(f"this bytecode has no {kind} type") from None

    def function_name(self, index: int) -> str:
        self._build_functions()
        return self._function_names.get(index, f"#{index}")

    def type_label(self, index: int) -> str:
        self._build_types()
        label = self._type_labels.get(index)
        if label is not None:
            return label
        try:
            return _KIND_NAMES.get(kind_of(self.code.types[index]), "?")
        except Exception:
            return "?"

    # -- substitution ---------------------------------------------------------

    def substitute(self, body: str) -> str:
        """Replace `@fn(...)`, `@native(lib, name)`, `@type(...)`, `@prim(...)`
        with `f@N` / `t@N`. Raises SymbolError naming the first bad reference
        and its line (relative to `body`)."""
        out_lines = []
        for number, line in enumerate(body.splitlines(), 1):
            def replace(match: re.Match[str]) -> str:
                kind, argument = match.group(1), match.group(2).strip()
                try:
                    if kind == "fn":
                        return f"f@{self.function(argument)}"
                    if kind == "type":
                        return f"t@{self.type(argument)}"
                    if kind == "prim":
                        return f"t@{self.prim(argument)}"
                    if kind == "global":
                        return f"g@{self.global_(argument)}"
                    lib, _, name = argument.partition(",")
                    return f"f@{self.native(lib.strip(), name.strip())}"
                except SymbolError as error:
                    raise SymbolError(f"line {number}: {error}") from None
            out_lines.append(_REFERENCE.sub(replace, line))
        return "\n".join(out_lines)

    # -- fingerprint ----------------------------------------------------------

    def canonical_line(self, line: str) -> str:
        """`line` with every `f@N`/`t@N`/`g@N` replaced by the name it points at."""
        def label(match: re.Match[str]) -> str:
            prefix, number = match.group(1), int(match.group(2))
            if prefix == "f":
                return f"f@{self.function_name(number)}"
            if prefix == "t":
                return f"t@{self.type_label(number)}"
            try:
                entry = self.code.globals[number]
                return f"g@{self.type_label(int(getattr(entry, 'value', entry)))}"
            except Exception:
                return "g@?"
        return _INDEX.sub(label, line)

    def canonical(self, function_text: str) -> str:
        """An hlasm function block with indices replaced by names and debug
        positions removed: stable across builds for an unchanged function."""
        lines = function_text.splitlines()
        # the `.f@N  # name` header differs by build
        return "\n".join(self.canonical_line(_POSITION.sub("", line.rstrip())) for line in lines[1:])

    def fingerprint(self, function_text: str) -> str:
        digest = hashlib.sha1(self.canonical(function_text).encode("utf-8")).hexdigest()
        return f"sha1:{digest}"


def first_position(function_text: str) -> str | None:
    """`file:line` of the first positioned op of an hlasm function, used to
    annotate patch ops that carry none (debug info makes that mandatory)."""
    match = _FIRST_POSITION.search(function_text)
    return f"{match.group(1)}:{match.group(2)}" if match else None


def annotate_positions(body: str, position: str | None) -> str:
    """Append ` @file:line` to every op line of `body` lacking one."""
    if position is None:
        return body
    out, in_ops = [], False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped == ".ops":
            in_ops = True
        elif in_ops and stripped and not stripped.startswith((".", "#")) and not _FIRST_POSITION.search(line):
            line = f"{line.rstrip()}  @{position}"
        out.append(line)
    return "\n".join(out)
