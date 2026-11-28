"""Pure-Python half of `dcmod.console`: tokenizer, typed argument specs, usage
lines and tab-completion candidates. No game or hlmod imports, so it is unit
tested on its own (`tests/framework/test_dcmod_console.py`).
"""
from __future__ import annotations

import enum
import inspect
import types
import typing
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Union

_TRUE = ("true", "yes", "on", "1", "y", "t")
_FALSE = ("false", "no", "off", "0", "n", "f")


class ArgError(Exception):
    """A typed line the command's signature cannot accept; `str(error)` is the
    reason in English. `key`/`params` name the matching `dcmod.lang` text so
    the console can show it translated (`localised`); `label` prefixes the
    argument the error is about."""

    def __init__(self, detail: str, key: str | None = None, label: str | None = None, **params: Any) -> None:
        super().__init__(f"{label}: {detail}" if label else detail)
        self.detail, self.key, self.label, self.params = detail, key, label, params

    def localised(self, translate: Callable[..., str]) -> str:
        """The reason with `translate(key, default, **params)` applied."""
        text = translate(self.key, self.detail, **self.params) if self.key else self.detail
        return f"{self.label}: {text}" if self.label else text


# -- tokenizer ----------------------------------------------------------------

@dataclass(frozen=True)
class Token:
    text: str
    quoted: bool = False  # written with quotes: never treated as `--option`


@dataclass
class Tokens:
    items: list[Token]
    unbalanced: str | None = None  # the quote character that was never closed


def tokenize(text: str) -> Tokens:
    """Split like a shell, but forgiving.

    - Whitespace separates tokens; `"..."` or `'...'` at the start of a token (or
      right after `=`) keeps spaces. A quote only closes when followed by
      whitespace or the end of the line, so `'don't stop'` is one token.
    - An apostrophe or quote in the middle of a word is an ordinary character:
      `say don't` gives `don't`.
    - `\\x` yields `x` outside quotes; inside quotes only `\\\\` and an escaped
      quote are escapes.
    - An unclosed quote never raises: the rest of the line is one token and
      `Tokens.unbalanced` names the quote.
    """
    out: list[Token] = []
    unbalanced: str | None = None
    i, n = 0, len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        buf: list[str] = []
        quoted = False
        while i < n and not text[i].isspace():
            ch = text[i]
            if ch == "\\":
                if i + 1 < n:
                    buf.append(text[i + 1])
                    i += 2
                else:
                    buf.append("\\")
                    i += 1
            elif ch in "\"'" and (not buf or buf[-1] == "="):
                quoted = True
                value, end = _read_quoted(text, i)
                buf.append(value)
                if end < 0:
                    unbalanced = ch
                    i = n
                else:
                    i = end
            else:
                buf.append(ch)
                i += 1
        out.append(Token("".join(buf), quoted))
    return Tokens(out, unbalanced)


def _read_quoted(text: str, start: int) -> tuple[str, int]:
    """Read a quoted segment opening at `start`. Returns (value, index after the
    closing quote) or (rest of the text, -1) when never closed."""
    quote = text[start]
    n = len(text)
    buf: list[str] = []
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in (quote, "\\"):
            buf.append(text[i + 1])
            i += 2
        elif ch == quote and (i + 1 >= n or text[i + 1].isspace()):
            return "".join(buf), i + 1
        else:
            buf.append(ch)
            i += 1
    return "".join(buf), -1


# -- converters ---------------------------------------------------------------

@dataclass
class Converter:
    name: str  # shown in usage lines: `int`, `fast|slow`
    convert: Callable[[str], Any]
    choices: tuple[str, ...] = ()  # completion candidates


def _convert_int(text: str) -> int:
    try:
        return int(text, 0)
    except ValueError:
        pass
    try:
        return int(text)
    except ValueError:
        raise ArgError(f"{text!r} is not an integer", "CONSOLE_ERR_NOT_INT", value=repr(text)) from None


def _convert_float(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        raise ArgError(f"{text!r} is not a number", "CONSOLE_ERR_NOT_NUMBER", value=repr(text)) from None


def _convert_bool(text: str) -> bool:
    lowered = text.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ArgError(f"{text!r} is not a boolean (use true/false, yes/no, on/off or 1/0)",
                   "CONSOLE_ERR_NOT_BOOL", value=repr(text))


def _norm(text: str) -> str:
    return text.lower().replace("-", "_")


def _enum_converter(cls: type[enum.Enum]) -> Converter:
    names = tuple(member.name for member in cls)

    def convert(text: str) -> enum.Enum:
        for member in cls:
            if _norm(member.name) == _norm(text) or str(member.value).lower() == text.lower():
                return member
        raise ArgError(f"{text!r} is not one of: {', '.join(names)}", "CONSOLE_ERR_NOT_ONE_OF",
                       value=repr(text), choices=", ".join(names))

    return Converter("|".join(names), convert, names)


def _literal_converter(values: tuple[Any, ...]) -> Converter:
    names = tuple(str(value) for value in values)

    def convert(text: str) -> Any:
        for value in values:
            if str(value) == text:
                return value
        for value in values:
            if str(value).lower() == text.lower():
                return value
        raise ArgError(f"{text!r} is not one of: {', '.join(names)}", "CONSOLE_ERR_NOT_ONE_OF",
                       value=repr(text), choices=", ".join(names))

    return Converter("|".join(names), convert, names)


def make_converter(annotation: Any) -> Converter:
    """Build the text -> value converter for a parameter annotation."""
    if annotation is inspect.Parameter.empty or annotation is Any or annotation is str:
        return Converter("str", str)
    if annotation is bool:
        return Converter("true|false", _convert_bool, ("true", "false"))
    if annotation is int:
        return Converter("int", _convert_int)
    if annotation is float:
        return Converter("float", _convert_float)
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return _enum_converter(annotation)
    origin = typing.get_origin(annotation)
    if origin is Literal:
        return _literal_converter(typing.get_args(annotation))
    if origin is Union or origin is types.UnionType:
        members = typing.get_args(annotation)
        allow_none = type(None) in members
        inner = [make_converter(m) for m in members if m is not type(None)]
        if len(inner) == 1:
            base = inner[0]
        else:
            def first_match(text: str) -> Any:
                reasons = []
                for candidate in inner:
                    try:
                        return candidate.convert(text)
                    except ArgError as error:
                        reasons.append(str(error))
                raise ArgError(" / ".join(reasons))

            base = Converter("|".join(c.name for c in inner), first_match,
                             tuple(x for c in inner for x in c.choices))
        if not allow_none:
            return base

        def optional(text: str) -> Any:
            return None if text.lower() in ("none", "null") else base.convert(text)

        return Converter(base.name, optional, base.choices)
    raise TypeError(f"unsupported console argument type {annotation!r} "
                    "(use str, int, float, bool, Enum, Literal or Optional of those)")


# -- spec ---------------------------------------------------------------------

@dataclass
class Param:
    name: str  # python parameter name
    converter: Converter
    kind: str  # "positional" | "variadic" | "flag" | "option"
    required: bool
    default: Any = None

    @property
    def option(self) -> str:
        return "--" + self.name.replace("_", "-")


def _show_default(value: Any) -> str:
    if isinstance(value, enum.Enum):
        return value.name
    if value == "":
        return '""'
    return str(value)


@dataclass
class Spec:
    command: str
    positional: list[Param] = field(default_factory=list)
    variadic: Param | None = None
    options: list[Param] = field(default_factory=list)  # keyword-only: flags and valued

    @classmethod
    def from_function(cls, command: str, function: Callable[..., Any]) -> Spec:
        try:
            signature = inspect.signature(function)
        except (TypeError, ValueError) as error:
            raise TypeError(f"console command /{command}: cannot inspect {function!r}: {error}") from None
        try:
            hints = typing.get_type_hints(function)
        except Exception as error:
            raise TypeError(f"console command /{command}: cannot resolve the annotations of "
                            f"{getattr(function, '__qualname__', function)}: {error}") from None
        spec = cls(command)
        for parameter in signature.parameters.values():
            annotation = hints.get(parameter.name, parameter.annotation)
            has_default = parameter.default is not inspect.Parameter.empty
            if annotation is inspect.Parameter.empty and has_default and parameter.default is not None:
                annotation = type(parameter.default)
                if annotation not in (str, int, float, bool) and not issubclass(annotation, enum.Enum):
                    annotation = inspect.Parameter.empty
            try:
                converter = make_converter(annotation)
            except TypeError as error:
                raise TypeError(f"console command /{command}, parameter {parameter.name!r}: {error}") from None
            default = parameter.default if has_default else None
            kind = parameter.kind
            if kind is inspect.Parameter.VAR_KEYWORD:
                raise TypeError(f"console command /{command}: **{parameter.name} is not supported "
                                "(declare keyword-only parameters instead)")
            if kind is inspect.Parameter.VAR_POSITIONAL:
                spec.variadic = Param(parameter.name, converter, "variadic", False)
            elif kind is inspect.Parameter.KEYWORD_ONLY:
                is_flag = annotation is bool
                spec.options.append(Param(parameter.name, converter, "flag" if is_flag else "option",
                                          not has_default, default))
            else:
                spec.positional.append(Param(parameter.name, converter, "positional", not has_default, default))
        return spec

    # -- usage ----------------------------------------------------------------

    def usage(self) -> str:
        parts = [f"/{self.command}"]
        for p in self.positional:
            if p.required:
                parts.append(f"<{p.name}:{p.converter.name}>")
            else:
                default = "" if p.default is None else "=" + _show_default(p.default)
                parts.append(f"[{p.name}:{p.converter.name}{default}]")
        if self.variadic is not None:
            parts.append(f"[{self.variadic.name}:{self.variadic.converter.name}...]")
        for o in self.options:
            if o.kind == "flag":
                negated = o.option.replace("--", "--no-", 1)
                if o.required:
                    parts.append(f"{o.option}|{negated}")
                else:
                    parts.append(f"[{negated if o.default else o.option}]")
            else:
                default = "" if o.default is None else "=" + _show_default(o.default)
                body = f"{o.option} <{o.converter.name}{default}>"
                parts.append(body if o.required else f"[{body}]")
        return " ".join(parts)

    # -- parsing --------------------------------------------------------------

    def _option_for(self, text: str) -> tuple[Param, str | None] | None:
        """Match `--name`, `--no-name` (flags) or `--name=value`. Returns the
        option and an inline value (flags: "true"/"false" for the `no-` form)."""
        name, eq, inline = text[2:].partition("=")
        name = name.replace("_", "-")
        for o in self.options:
            if o.option[2:] == name:
                return o, (inline if eq else None)
            if o.kind == "flag" and name == "no-" + o.option[2:] and not eq:
                return o, "false"
        return None

    def parse(self, tokens: list[Token]) -> tuple[list[Any], dict[str, Any]]:
        """Convert typed tokens into `(args, kwargs)` for the command function."""
        raw_positional: list[str] = []
        kwargs: dict[str, Any] = {}
        only_positional = False
        i = 0
        while i < len(tokens):
            token = tokens[i]
            i += 1
            if not only_positional and not token.quoted and token.text == "--":
                only_positional = True
                continue
            if (not only_positional and not token.quoted and token.text.startswith("--")
                    and len(token.text) > 2):
                match = self._option_for(token.text)
                if match is None:
                    known = ", ".join(o.option for o in self.options) or "none"
                    raise ArgError(f"unknown option {token.text.partition('=')[0]} (options: {known}; "
                                   "put -- before an argument that starts with --)",
                                   "CONSOLE_ERR_UNKNOWN_OPTION", option=token.text.partition("=")[0], known=known)
                option, inline = match
                if option.kind == "flag":
                    kwargs[option.name] = True if inline is None else self._convert(option, inline)
                else:
                    if inline is None:
                        if i >= len(tokens):
                            raise ArgError(f"{option.option} needs a value ({option.converter.name})",
                                           "CONSOLE_ERR_NEEDS_VALUE", option=option.option,
                                           type=option.converter.name)
                        inline = tokens[i].text
                        i += 1
                    kwargs[option.name] = self._convert(option, inline)
                continue
            raw_positional.append(token.text)

        maximum = len(self.positional)
        minimum = sum(p.required for p in self.positional)
        if len(raw_positional) < minimum:
            missing = [p.name for p in self.positional if p.required][len(raw_positional):]
            names = ", ".join(f"<{m}>" for m in missing)
            raise ArgError("missing " + names, "CONSOLE_ERR_MISSING", names=names)
        if self.variadic is None and len(raw_positional) > maximum:
            extra = raw_positional[maximum:]
            takes, got, unexpected = self._count_text(minimum, maximum), len(raw_positional), " ".join(map(repr, extra))
            raise ArgError(f"too many arguments (takes {takes}, got {got}; unexpected: {unexpected})",
                           "CONSOLE_ERR_TOO_MANY", takes=takes, got=got, extra=unexpected)
        args: list[Any] = []
        for p, text in zip(self.positional, raw_positional):
            args.append(self._convert(p, text))
        if self.variadic is not None:
            for text in raw_positional[maximum:]:
                args.append(self._convert(self.variadic, text))
        missing_options = [o.option for o in self.options if o.required and o.name not in kwargs]
        if missing_options:
            names = ", ".join(missing_options)
            raise ArgError("missing " + names, "CONSOLE_ERR_MISSING", names=names)
        return args, kwargs

    @staticmethod
    def _count_text(minimum: int, maximum: int) -> str:
        noun = "argument" if maximum == 1 else "arguments"
        return f"{maximum} {noun}" if minimum == maximum else f"{minimum} to {maximum} arguments"

    @staticmethod
    def _convert(param: Param, text: str) -> Any:
        try:
            return param.converter.convert(text)
        except ArgError as error:
            label = param.option if param.kind in ("flag", "option") else param.name
            raise ArgError(error.detail, error.key, label, **error.params) from None

    # -- completion -----------------------------------------------------------

    def candidates(self, tokens: list[Token], partial: str) -> list[str]:
        """Completion candidates for the token being typed after `tokens`."""
        positional_index = 0
        i = 0
        only_positional = False
        while i < len(tokens):
            token = tokens[i]
            i += 1
            if not only_positional and not token.quoted and token.text == "--":
                only_positional = True
            elif not only_positional and not token.quoted and token.text.startswith("--") and len(token.text) > 2:
                match = self._option_for(token.text)
                if match is not None and match[0].kind == "option" and match[1] is None:
                    if i >= len(tokens):  # the partial token is this option's value
                        return list(match[0].converter.choices)
                    i += 1
            else:
                positional_index += 1
        if partial.startswith("--") and not only_positional:
            names = []
            for o in self.options:
                names.append(o.option)
                if o.kind == "flag":
                    names.append(o.option.replace("--", "--no-", 1))
            return names
        if positional_index < len(self.positional):
            return list(self.positional[positional_index].converter.choices)
        if self.variadic is not None:
            return list(self.variadic.converter.choices)
        return []


def common_prefix(words: list[str]) -> str:
    """Longest case-sensitive common prefix."""
    if not words:
        return ""
    first, last = min(words), max(words)
    n = 0
    while n < len(first) and n < len(last) and first[n] == last[n]:
        n += 1
    return first[:n]
