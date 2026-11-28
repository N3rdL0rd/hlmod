"""Adding and using localised strings.

The game keys its text by message id (`Lang.t.get("OPTIONS")`) and reloads the
whole table whenever the language changes. `add` registers strings that are
merged into every table load, so they survive language switches:

    from dcmod import lang

    lang.add({"MYMOD_HELLO": "Hello!"})                    # every language
    lang.add({"MYMOD_HELLO": "Bonjour !"}, language="fr")  # just French
    lang.add_file(Path(__file__).parent / "fr.po", language="fr")   # gettext .po / .mo
    lang.t("MYMOD_HELLO")

Menu and console APIs take `lang.key(...)` wherever they take a label: it is
looked up when the widget is built, so it always follows the current language
(see "Localising your mod" in `docs/dcmod.md`):

    menu.button(lang.key("MYMOD_RESET", default="Reset stats"), reset_stats)

A string for the exact language wins, then one for its base language
(`zh-tw` -> `zh`), then the language-less fallback, then whatever the game
itself has. Registrations belong to the calling mod and disappear on unload
(at the next language load).
"""
from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Any

from modcore import Registration

_tables: list[tuple[str | None, dict[str, str]]] = []


def add(texts: dict[str, str], language: str | None = None) -> Registration:
    """Register `texts` for `language` (or for all languages, as a fallback)."""
    entry = (language, dict(texts))
    _tables.append(entry)

    def remove() -> None:
        _tables.remove(entry)

    return Registration(remove)


class LangFileError(ValueError):
    """A `.po`/`.mo` file that cannot be read."""


def add_file(path: str | Path, language: str | None = None) -> Registration:
    """Register the strings of a gettext file (`.po` text or `.mo` binary, the
    format the game's own `lang/main.<id>.mo` files use) like `add`. The file
    is read now, so a missing or malformed file fails right here with an
    error naming it. Untranslated (empty) and fuzzy entries are skipped, the
    header is ignored, and `msgctxt`/plural entries are not supported (a
    context is dropped; plural entries are skipped)."""
    return add(load_file(path), language)


def load_file(path: str | Path) -> dict[str, str]:
    """The msgid -> msgstr table of a `.po` or `.mo` file."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in (".po", ".mo"):
        raise LangFileError(f"{path}: expected a .po or .mo file")
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise LangFileError(f"{path}: cannot read ({error.strerror or error})") from error
    try:
        return parse_mo(raw) if suffix == ".mo" else parse_po(raw)
    except LangFileError as error:
        raise LangFileError(f"{path}: {error}") from None


def _charset(header: str) -> str:
    match = re.search(r"charset=([\w.-]+)", header, re.I)
    charset = match.group(1) if match else "utf-8"
    return "utf-8" if charset.lower() in ("charset", "utf8") else charset


def parse_mo(data: bytes) -> dict[str, str]:
    """Parse a binary gettext catalogue (either byte order)."""
    if len(data) < 28:
        raise LangFileError("too short to be a .mo file")
    magic = struct.unpack_from("<I", data)[0]
    if magic == 0x950412DE:
        order = "<"
    elif magic == 0xDE120495:
        order = ">"
    else:
        raise LangFileError("not a .mo file (bad magic number)")
    _, _, count, originals, translations = struct.unpack_from(order + "5I", data, 0)
    if max(originals, translations) + count * 8 > len(data):
        raise LangFileError("truncated .mo file")
    pairs: list[tuple[bytes, bytes]] = []
    for index in range(count):
        length, offset = struct.unpack_from(order + "2I", data, originals + index * 8)
        t_length, t_offset = struct.unpack_from(order + "2I", data, translations + index * 8)
        if offset + length > len(data) or t_offset + t_length > len(data):
            raise LangFileError(f"entry {index} points outside the file")
        pairs.append((data[offset:offset + length], data[t_offset:t_offset + t_length]))
    charset = "utf-8"
    for key, value in pairs:
        if key == b"":
            charset = _charset(value.decode("ascii", "replace"))
    table: dict[str, str] = {}
    for key, value in pairs:
        if key == b"" or b"\0" in key:          # header / plural entry
            continue
        text = value.decode(charset, "replace")
        key_text = key.decode(charset, "replace").split("\x04", 1)[-1]
        if text:
            table[key_text] = text
    return table


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}


def _unquote(text: str, line: int) -> str:
    text = text.strip()
    if len(text) < 2 or text[0] != '"' or text[-1] != '"':
        raise LangFileError(f"line {line}: expected a quoted string, found {text!r}")
    out: list[str] = []
    body = text[1:-1]
    i = 0
    while i < len(body):
        char = body[i]
        if char != "\\":
            out.append(char)
            i += 1
            continue
        i += 1
        if i >= len(body):
            raise LangFileError(f"line {line}: dangling backslash")
        code = body[i]
        if code in _ESCAPES:
            out.append(_ESCAPES[code])
            i += 1
        elif code in "01234567":
            digits = re.match(r"[0-7]{1,3}", body[i:])[0]
            out.append(chr(int(digits, 8)))
            i += len(digits)
        elif code == "x":
            digits = re.match(r"[0-9a-fA-F]{1,2}", body[i + 1:])
            if not digits:
                raise LangFileError(f"line {line}: bad \\x escape")
            out.append(chr(int(digits[0], 16)))
            i += 1 + len(digits[0])
        else:
            out.append("\\" + code)          # unknown escape: keep as written
            i += 1
    return "".join(out)


def parse_po(source: str | bytes) -> dict[str, str]:
    """Parse a text gettext catalogue (UTF-8 unless its header says otherwise)."""
    if isinstance(source, bytes):
        head = source[:2000].decode("ascii", "ignore")
        match = re.search(r"charset=([\w.-]+)", head, re.I)
        encoding = _charset(match.group(0)) if match else "utf-8"
        try:
            source = source.decode(encoding)
        except (UnicodeDecodeError, LookupError) as error:
            raise LangFileError(f"cannot decode as {encoding}: {error}") from None
        source = source.lstrip("\ufeff")
    table: dict[str, str] = {}
    entry: dict[str, str] = {}
    field: str | None = None
    fuzzy = False
    plural = False
    started = False

    def finish() -> None:
        nonlocal entry, field, fuzzy, plural, started
        msgid, msgstr = entry.get("msgid"), entry.get("msgstr")
        if started and msgid and msgstr and not fuzzy and not plural:
            table[msgid] = msgstr
        entry, field, fuzzy, plural, started = {}, None, False, False, False

    for number, raw in enumerate(source.splitlines(), 1):
        line = raw.strip()
        if not line:
            finish()
        elif line.startswith("#~"):
            continue                              # obsolete entry
        elif line.startswith("#"):
            if field in ("msgstr", "msgstr_plural"):   # a comment after a finished entry starts the next
                finish()
            if line.startswith("#,") and "fuzzy" in line:
                fuzzy = True
        elif line.startswith('"'):
            if field is None:
                raise LangFileError(f"line {number}: string continuation with no keyword before it")
            entry[field] = entry.get(field, "") + _unquote(line, number)
        else:
            keyword, _, rest = line.partition(" ")
            if keyword == "msgctxt":
                if field in ("msgstr", "msgstr_plural"):
                    finish()
                field = "msgctxt"
                started = True
                entry[field] = _unquote(rest, number)
            elif keyword == "msgid":
                if field in ("msgstr", "msgstr_plural"):
                    finish()
                field = "msgid"
                started = True
                entry[field] = _unquote(rest, number)
            elif keyword == "msgid_plural":
                plural = True
                field = "msgid_plural"
                entry[field] = _unquote(rest, number)
            elif keyword == "msgstr" or keyword.startswith("msgstr["):
                if keyword != "msgstr":
                    plural = True
                field = "msgstr" if keyword == "msgstr" else "msgstr_plural"
                entry[field] = entry.get(field, "") + _unquote(rest, number) if field != "msgstr" else _unquote(rest, number)
            else:
                raise LangFileError(f"line {number}: unexpected {keyword!r}")
    finish()
    return table


def current() -> str:
    """The id of the language the game is using (``"en"``, ``"fr"``...)."""
    from stubs import Lang

    return str(Lang.LANG)


def t(key: str, **params: Any) -> str:
    """Translate `key` with the game's own lookup; `params` fill `::name::`
    placeholders in the text."""
    from stubs import Lang
    from hlobj import HlDynObject

    table = Lang.t
    if table is None:
        return key
    dynamic = HlDynObject()
    for name, value in params.items():
        dynamic[name] = value
    return str(table.get(key, dynamic))


_PLACEHOLDER = re.compile(r"::(\w+)::|\{(\w+)\}")


def _fill(text: str, params: dict[str, Any]) -> str:
    """Substitute `{name}` and `::name::` (the game's own syntax) in one pass,
    so a substituted value is never scanned again; unknown names stay as written."""
    if not params:
        return text

    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        return str(params[name]) if name in params else match.group(0)

    return _PLACEHOLDER.sub(replace, text)


def _game_text(key: str) -> str | None:
    """The game's own text for `key` in the current language, `None` if it has none."""
    try:
        from stubs import Lang

        table = Lang.t
        if table is None or not table.texts.exists(key):
            return None
        from hlobj import HlDynObject

        return str(table.get(key, HlDynObject()))
    except Exception:
        return None


def text(key: str, default: str | None = None, /, **params: Any) -> str:
    """The text for `key` in the current language, with `params` filled in
    (`{name}` or `::name::`). Looks, in order, at: mod tables for the current
    language (exact, then base language, then language-less), the game's own
    table, mod tables for English, `default`, and finally `key` itself. Never
    raises; the language is read on every call, so a language change is
    picked up at once."""
    try:
        language = current()
    except Exception:
        language = "en"
    found = resolve(language).get(key)
    if found is None:
        found = _game_text(key)
    if found is None:
        found = resolve("en").get(key)
    if found is None:
        found = default if default is not None else key
    return _fill(found, params)


class LazyText:
    """A translatable string, resolved with `text` each time it is shown.

    Create it with `key`. Menu and console APIs accept it anywhere they accept
    a `str`; elsewhere use `str(value)` (or an f-string) to resolve it now.
    """

    __slots__ = ("key", "default", "params")

    def __init__(self, key: str, default: str | None = None, params: dict[str, Any] | None = None) -> None:
        self.key = key
        self.default = default
        self.params = dict(params or {})

    def format(self, **params: Any) -> LazyText:
        """A copy with more `{name}` parameters."""
        return LazyText(self.key, self.default, {**self.params, **params})

    def __str__(self) -> str:
        return text(self.key, self.default, **self.params)

    def __repr__(self) -> str:
        return f"lang.key({self.key!r}, default={self.default!r})"

    def __format__(self, spec: str) -> str:
        return format(str(self), spec)

    def __add__(self, other: Any) -> str:
        return str(self) + str(other)

    def __radd__(self, other: Any) -> str:
        return str(other) + str(self)

    def __eq__(self, other: object) -> bool:
        return (isinstance(other, LazyText) and (self.key, self.default, self.params)
                == (other.key, other.default, other.params))

    def __hash__(self) -> int:
        return hash((self.key, self.default))


Text = str | LazyText      # what menu and console APIs accept wherever they show text


def key(key: str, /, default: str | None = None, **params: Any) -> LazyText:
    """A translatable reference to `key`. `default` is shown when no table has
    the key (it is the English text, normally); with no default the key itself
    is shown. Extra keyword arguments fill `{name}` placeholders."""
    return LazyText(key, default, params)


def render(value: Any) -> Any:
    """`str(value)` for a `LazyText`; anything else (a `str`, `None`) unchanged."""
    return str(value) if isinstance(value, LazyText) else value


def resolve(language: str) -> dict[str, str]:
    """The merged strings mods registered for `language`."""
    base = language.split("-")[0]
    merged: dict[str, str] = {}
    for scope in (None, base, language):
        for table_language, texts in _tables:
            if table_language == scope:
                merged.update(texts)
    return merged


def apply(game_texts: Any, language: str) -> None:
    """Merge registered strings into a freshly built `GetText`."""
    strings = game_texts.texts
    for key, value in resolve(language).items():
        strings.set(key, value)
