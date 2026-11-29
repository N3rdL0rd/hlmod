"""What a mod id may be, and how a user-typed name becomes one.

The id is also the Python module name (`<id>.py` or `<id>/`), and the loader skips
modules whose names start with `_`, so an id must start with a letter.
"""
from __future__ import annotations

import keyword
import re
from typing import Any

ID_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
# `hlmod` is the runtime's own pseudo-dependency id; `stubs` is a directory the loader skips.
RESERVED_IDS = {"hlmod", "stubs"}
# Prepended when a name would start with a digit (`3cool` -> `m_3cool`).
DIGIT_PREFIX = "m_"
# Appended when a name is a Python keyword or a reserved id (`class` -> `class_mod`).
RESERVED_SUFFIX = "_mod"
_INVALID_CHARS_RE = re.compile(r"[^a-zA-Z0-9_]")


def slugify(name: str) -> str:
    """The mod id for a user-typed name. Characters outside `[A-Za-z0-9_]` become `_`, leading and
    trailing `_` are dropped, a leading digit gets the `m_` prefix, and a Python keyword or reserved
    id gets a `_mod` suffix. Raises `ValueError` when nothing usable is left."""
    slug = _INVALID_CHARS_RE.sub("_", name).strip("_")
    if not slug:
        raise ValueError(f"{name!r} does not contain a usable identifier (letters, digits or underscores)")
    if slug[0].isdigit():
        slug = DIGIT_PREFIX + slug
    if keyword.iskeyword(slug) or slug in RESERVED_IDS:
        slug += RESERVED_SUFFIX
    return slug


def id_problem(mod_id: Any) -> str | None:
    """Why the loader would not load a mod with this id, or None when it is fine."""
    if not isinstance(mod_id, str) or not mod_id:
        return "must be a non-empty string"
    if mod_id.startswith("_"):
        return "starts with an underscore, and the loader skips modules whose names start with '_'"
    if not ID_RE.fullmatch(mod_id):
        return "is not a valid id: use letters, digits and underscores, starting with a letter (it is also the Python module name)"
    if keyword.iskeyword(mod_id):
        return "is a Python keyword and cannot be a module name"
    if mod_id in RESERVED_IDS:
        return "is reserved"
    return None
