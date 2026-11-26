"""Adding and using localised strings.

The game keys its text by message id (`Lang.t.get("OPTIONS")`) and reloads the
whole table whenever the language changes. `add` registers strings that are
merged into every table load, so they survive language switches:

    from dcmod import lang

    lang.add({"MYMOD_HELLO": "Hello!"})                    # every language
    lang.add({"MYMOD_HELLO": "Bonjour !"}, language="fr")  # just French
    lang.t("MYMOD_HELLO")

A string for the exact language wins, then one for its base language
(`zh-tw` -> `zh`), then the language-less fallback, then whatever the game
itself has. Registrations belong to the calling mod and disappear on unload
(at the next language load).
"""
from __future__ import annotations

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
