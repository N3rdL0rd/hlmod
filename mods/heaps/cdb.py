"""CastleDB (`.cdb`) editing, diffing and runtime patching.

CastleDB is the JSON "spreadsheet" format most Motion Twin / Shiro games keep
their game data in (items, mobs, levels...). It is plain JSON, so this module
is pure Python and works on a file, a string, or live inside a running game:

    from heaps import cdb

    cdb.add("item", {"id": "MyPotion", "name": "My Potion", "tier1": 1})
    cdb.modify("item", "HealthFlask", name="Bigger Flask")
    cdb.remove("item", "SomeUnusedThing")

    @cdb.patch()                                  # full access, any logic
    def rebalance(db: cdb.CastleDB) -> None:
        for line in db["weapon"]:
            line["strikeChain"][0]["coolDown"] *= 0.5

Patches are applied *as the game reads the file* (through the
`heaps.transform` hook on the resource filesystem), in priority then
registration order, on top of any loose `data.cdb` another mod overlaid. They
are owned by the registering mod, so unloading it removes them from the next
load. A patch that raises is logged and skipped; it never stops the game
from loading or other mods' patches from applying. Patches only affect
reads that happen after they are registered - register them from your mod's
`initialize()`, before the game loads its data.

Offline (no game, `tools/res.py`) the same model edits files:

    db = cdb.CastleDB.load("data.cdb")
    db["item"].add({...})
    db.save("patched.cdb")
    patch = base.diff(modified)           # a plain JSON-able dict
    base.apply(patch)                     # ...applied back

Lines are the *live* parsed JSON dicts: edit them in place or use the
helpers. The "key" of a line is its CastleDB unique-id column (type `0`),
falling back to a column named `id`/`item`/`name`.

Part of a line is edited by path, without replacing the surrounding list, so
mods touching different strikes compose:

    cdb.set("weapon", "Rapier", "strikeChain[1].power[0]", 40)
    cdb.unset("weapon", "Rapier", "strikeChain[0].fxId")         # field removal
    cdb.append("weapon", "Rapier", "strikeChain", {...})         # also insert, remove_at, merge_list

Patch documents add `"edit"` operations and the `{"$remove": true}` marker for
field removal; enum, flags and custom-type columns accept names and tuples on
`set`. See docs/heaps.md.

The schema changes too: a mod can give a sheet a new column (optional by
default, so code that does not know it ignores it), remove, rename or retype
one, and add or remove whole sheets:

    cdb.add_column("weapon", "rarity", "3", default=1)
    cdb.rename_column("item", "note", "memo")
    cdb.add_sheet("quest", [{"name": "id", "type": "0", "opt": False}])

`diff` and `apply` carry these as `columns`, `props`, `create`, `drop` and
`separators` sections of a patch document.
"""

from __future__ import annotations

import copy
import difflib
import json
import logging
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from dataclasses import dataclass, replace
from typing import Any

_log = logging.getLogger("heaps.cdb")
_set = set   # the module defines a `set` patch helper, which shadows the builtin

_FALLBACK_KEYS = ("id", "item", "name", "room", "animId")


class CdbError(ValueError):
    """Malformed CastleDB data, or an edit that cannot apply."""


_MISSING: Any = object()
_PATH_TOKEN = re.compile(r"(?:(?P<dot>\.)?(?P<field>[A-Za-z_][\w-]*))|\[(?P<index>-?\d+)\]"
                        r"|\[(?P<kfield>[A-Za-z_][\w-]*)=(?P<kvalue>[^\]]*)\]")
_SAFE_FIELD = re.compile(r"[A-Za-z_][\w-]*\Z")
REMOVE_KEY = "$remove"


def _show(names: Any, limit: int = 14) -> str:
    names = list(names)
    text = ", ".join(str(name) for name in names[:limit])
    return text + (f", ... ({len(names)} total)" if len(names) > limit else "") if names else "(nothing)"


def _kind(value: Any) -> str:
    return {dict: "an object", list: "a list", str: "a string", bool: "a bool", int: "a number", float: "a number",
            type(None): "null"}.get(type(value), type(value).__name__)


def _parse_path(path: str, context: str = "") -> list[tuple[str, Any]]:
    """`strikeChain[2].power[0]` -> [("field", "strikeChain"), ("index", 2), ...]."""
    if not isinstance(path, str) or not path:
        raise CdbError(f"{context}: path must be a non-empty string like 'strikeChain[0].power[0]'")
    segments: list[tuple[str, Any]] = []
    position = 0
    while position < len(path):
        match = _PATH_TOKEN.match(path, position)
        bad_dot = match is not None and match["dot"] and not segments
        if match is None or bad_dot or (match["field"] and segments and not match["dot"]):
            raise CdbError(f"{context}: bad path {path!r} at offset {position} ({path[position:]!r}); "
                           "use 'field', 'field.sub', 'list[0]', 'list[-1].field', 'list[id=Name].field'")
        if match["field"]:
            segments.append(("field", match["field"]))
        elif match["kfield"]:
            segments.append(("select", (match["kfield"], match["kvalue"])))
        else:
            segments.append(("index", int(match["index"])))
        position = match.end()
    if segments[0][0] != "field":
        raise CdbError(f"{context}: path {path!r} must start with a field name")
    return segments


@dataclass(frozen=True, eq=False)
class Problem:
    """One thing `CastleDB.validate` found wrong. `str(problem)` is the human
    readable form. `key` is the top-level line's key and `path` locates the
    value inside it; `mod` is the mod that last changed that line, when known.
    Two problems are equal when they concern the same value; an unknown-column
    message lists the sheet's columns, which does not make it a different problem."""

    kind: str
    sheet: str
    key: Any
    path: str
    message: str
    mod: str | None = None
    target: tuple[str, Any] | None = None   # (sheet, key) a dangling reference pointed at

    def _identity(self) -> tuple:
        return (self.kind, self.sheet, self.key, self.path, "" if self.kind == "unknown-column" else self.message,
                self.mod, self.target)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Problem) and self._identity() == other._identity()

    def __hash__(self) -> int:
        return hash(self._identity())

    def __str__(self) -> str:
        where = f"{self.sheet} {self.key!r}" if self.key is not None else self.sheet
        if self.path:
            where += f" at {self.path}"
        return f"{where}: {self.message}" + (f" (last changed by mod {self.mod})" if self.mod else "")


_PRIMITIVE_TYPES = {
    "0": (str, "a string"), "1": (str, "a string"), "13": (str, "a string"), "6": (str, "a key string"),
    "2": (bool, "true/false"), "3": (int, "an integer"), "4": ((int, float), "a number"),
    "10": (int, "an integer"), "11": (int, "an integer color"), "8": (list, "a list"), "17": (dict, "an object"),
    "7": (str, "an image hash string"),
}

# CastleDB column type codes (`typeStr` is "<code>" or "<code>:<argument>"). 12 (layer) and 15 (tile layer)
# are known but their values are not inspected; anything else is passed through with a one-time note.
_TYPE_NAMES = {
    "0": "id", "1": "string", "2": "bool", "3": "int", "4": "float", "5": "enum", "6": "ref", "7": "image",
    "8": "list", "9": "custom", "10": "flags", "11": "color", "12": "layer", "13": "file", "14": "tilepos",
    "15": "tile layer", "16": "dynamic", "17": "properties", "18": "x/y vector",
}
_TILEPOS_KEYS = {"file": str, "size": int, "x": int, "y": int, "width": int, "height": int}
_TILEPOS_REQUIRED = ("file", "size", "x", "y")

_noted: set[str] = _set()


def _note(message: str) -> None:
    """Log `message` at INFO, once per process."""
    if message not in _noted:
        _noted.add(message)
        _log.info(message)


def is_remove_marker(value: Any) -> bool:
    """True for the patch-document marker `{"$remove": true}`: as a field value in `modify` (or a keyed
    merge) it removes the field instead of setting it."""
    return isinstance(value, dict) and len(value) == 1 and value.get(REMOVE_KEY) is True


def _values(argument: str) -> list[str]:
    return argument.split(",") if argument else []


def _near(word: Any, options: Any) -> str:
    close = difflib.get_close_matches(str(word), [str(o) for o in options], n=3)
    return f"; did you mean {', '.join(repr(n) for n in close)}?" if close else ""


def _plain(value: Any) -> Any:
    """Tuples -> lists, recursively (JSON has no tuples)."""
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {name: _plain(item) for name, item in value.items()}
    return value


@dataclass(frozen=True)
class CustomType:
    """A CastleDB custom type (`customTypes` in the document): an enum whose constructors may take
    arguments. A value is the constructor name (a string, when it takes no arguments) or a list
    `["Name", arg1, arg2...]`; a trailing optional argument may be left out."""

    name: str
    cases: dict[str, list[dict[str, Any]]]   # constructor name -> its argument columns (name, typeStr, opt)

    def signature(self, case: str) -> str:
        """`Case(x: 3, y: 4?)`: the constructor with its argument names and `typeStr`s (`?` = optional)."""
        parts = [f"{arg['name']}: {arg['typeStr']}{'?' if arg.get('opt') else ''}" for arg in self.cases[case]]
        return f"{case}({', '.join(parts)})"


def _coerce_value(db: "CastleDB | None", column: dict[str, Any], value: Any, where: str) -> Any:
    """Convert a Python-friendly `value` to what a `column` stores: an enum constructor name -> its
    index, a list of flag names -> the bit mask, a tuple `("Case", arg...)` -> the list a custom type
    stores (enum/flags arguments converted too). Anything else is returned unchanged; wrong shapes are
    left for `validate`/`_check_value` to report precisely. Raises `CdbError` for an unknown name."""
    code, _, argument = str(column.get("typeStr", "")).partition(":")
    if value is None:
        return value
    if code == "5" and isinstance(value, str):
        names = _values(argument)
        if value not in names:
            raise CdbError(f"{where}: {value!r} is not a value of this enum ({_show(names)}){_near(value, names)}")
        return names.index(value)
    if code == "10" and isinstance(value, (str, list, tuple, frozenset, _set)):
        names = _values(argument)
        mask = 0
        for flag in ([value] if isinstance(value, str) else value):
            if not isinstance(flag, str) or flag not in names:
                raise CdbError(f"{where}: {flag!r} is not a flag of this column ({_show(names)}){_near(flag, names)}")
            mask |= 1 << names.index(flag)
        return mask
    if code == "9":
        return _coerce_custom(db, argument, value, where)
    return value


def _coerce_custom(db: "CastleDB | None", name: str, value: Any, where: str) -> Any:
    ctype = db.custom_type(name) if db is not None else None
    if isinstance(value, str):
        parts, as_text = [value], True
    elif isinstance(value, (list, tuple)) and value:
        parts, as_text = list(value), False
    else:
        return _plain(value)
    if ctype is None or not isinstance(parts[0], str) or parts[0] not in ctype.cases:
        return _plain(value) if not as_text else value        # `_check_custom` reports what is wrong
    specs = ctype.cases[parts[0]]
    out = [parts[0]]
    for position, argument in enumerate(parts[1:]):
        if position < len(specs):
            argument = _coerce_value(db, specs[position], argument, f"{where}, argument {position + 1} {specs[position].get('name')!r}")
        out.append(_plain(argument))
    return value if as_text else out


def _decode_value(db: "CastleDB | None", column: dict[str, Any], value: Any) -> Any:
    """The inverse of `_coerce_value` for reading: enum index -> name, flags mask -> list of names,
    custom value -> `"Case"` or `("Case", args...)`. Values that do not fit are returned as stored."""
    code, _, argument = str(column.get("typeStr", "")).partition(":")
    names = _values(argument)
    if code == "5" and isinstance(value, int) and not isinstance(value, bool) and 0 <= value < len(names):
        return names[value]
    if code == "10" and isinstance(value, int) and not isinstance(value, bool) and 0 <= value < (1 << len(names)):
        return [name for bit, name in enumerate(names) if value >> bit & 1]
    if code == "9" and db is not None and (ctype := db.custom_type(argument)) is not None:
        if isinstance(value, str):
            return value
        if isinstance(value, list) and value and isinstance(value[0], str) and value[0] in ctype.cases:
            specs = ctype.cases[value[0]]
            return (value[0], *(_decode_value(db, specs[i], item) if i < len(specs) else item
                               for i, item in enumerate(value[1:])))
    return value


def _merge_object(target: dict[str, Any], changes: dict[str, Any]) -> None:
    """Merge `changes` into `target`: objects merge recursively, `{"$remove": true}` removes the field,
    everything else (lists included) replaces."""
    for name, value in changes.items():
        if is_remove_marker(value):
            target.pop(name, None)
        elif isinstance(value, dict) and isinstance(target.get(name), dict):
            _merge_object(target[name], value)
        else:
            target[name] = copy.deepcopy(value)


def _set_op(path: str, value: Any) -> dict[str, Any]:
    return {"op": "set", "path": path, "value": copy.deepcopy(value)}


def _diff_line(old: dict[str, Any], new: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(`modify` fields, `edit` operations) turning line `old` into `new`."""
    fields: dict[str, Any] = {name: {REMOVE_KEY: True} for name in old if name not in new}
    steps: list[dict[str, Any]] = []
    for name, value in new.items():
        before = old.get(name, _MISSING)
        if before is not _MISSING and before == value:
            continue
        if before is _MISSING or not _SAFE_FIELD.match(name):
            fields[name] = copy.deepcopy(value)
            continue
        sub: list[dict[str, Any]] = []
        if _diff_into(name, before, value, sub) and not (len(sub) == 1 and sub[0]["op"] == "set" and sub[0]["path"] == name):
            steps.extend(sub)
        else:
            fields[name] = copy.deepcopy(value)
    return fields, steps


def _diff_into(path: str, old: Any, new: Any, ops: list[dict[str, Any]]) -> bool:
    """Append to `ops` the path edits turning `old` into `new` at `path`. False when that cannot be
    expressed (a key that is not path-safe): the caller then replaces the whole value."""
    if old == new:
        return True
    if isinstance(old, dict) and isinstance(new, dict):
        local: list[dict[str, Any]] = []
        for name in old:
            if name not in new:
                if not _SAFE_FIELD.match(name):
                    return False
                local.append({"op": "unset", "path": f"{path}.{name}"})
        for name, value in new.items():
            if not _SAFE_FIELD.match(name):
                return False
            child = f"{path}.{name}"
            if name not in old:
                local.append(_set_op(child, value))
            else:
                _diff_element(child, old[name], value, local)
        ops.extend(local)
        return True
    if isinstance(old, list) and isinstance(new, list) and all(isinstance(item, dict) for item in old + new):
        ops.extend(_diff_list(path, old, new))
        return True
    ops.append(_set_op(path, new))
    return True


def _diff_element(path: str, old: Any, new: Any, ops: list[dict[str, Any]]) -> None:
    sub: list[dict[str, Any]] = []
    if _diff_into(path, old, new, sub):
        ops.extend(sub)
    else:
        ops.append(_set_op(path, new))


def _diff_list(path: str, old: list[Any], new: list[Any]) -> list[dict[str, Any]]:
    """Operations turning list `old` into `new`, back to front so that the positions each operation
    names are still valid when it runs. Items are aligned by content, so an inserted strike does not
    turn every later one into an edit."""
    matcher = difflib.SequenceMatcher(None, [json.dumps(item, sort_keys=True) for item in old],
                                      [json.dumps(item, sort_keys=True) for item in new], autojunk=False)
    ops: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in reversed(matcher.get_opcodes()):
        if tag == "equal":
            continue
        pair = min(i2 - i1, j2 - j1)
        for offset in range(pair):
            _diff_element(f"{path}[{i1 + offset}]", old[i1 + offset], new[j1 + offset], ops)
        ops.extend({"op": "remove", "path": f"{path}[{index}]"} for index in range(i2 - 1, i1 + pair - 1, -1))
        for extra, item in enumerate(new[j1 + pair:j2]):
            if i2 == len(old):
                ops.append({"op": "append", "path": path, "value": copy.deepcopy(item)})
            else:
                ops.append({"op": "insert", "path": path, "at": i2 + extra, "value": copy.deepcopy(item)})
    return ops


# -- schema (columns and sheets) -------------------------------------------

_IDENT = re.compile(r"[A-Za-z_]\w*\Z")
_SUB_CODES = ("8", "17")                      # list and properties columns own a `sheet@column` sub-sheet
_COLUMN_FIELDS = {"name", "type", "typeStr", "opt", "default", "at", "display", "kind", "sub"}
_COLUMN_OPS = {"add": {"name", "type", "typeStr", "opt", "default", "at", "display", "kind", "sub"},
               "remove": {"name", "force"}, "rename": {"name", "to"},
               "retype": {"name", "type", "typeStr", "convert", "opt", "display", "kind"}, "move": {"name", "at"}}
_LOSSLESS = {("3", "4"), ("0", "1"), ("1", "0"), ("1", "13"), ("13", "1"), ("11", "3"), ("3", "11"),
             ("6", "1"), ("1", "6"), ("6", "6")}
_PROP_FLAGS = ("hasGroup", "hasIndex", "hide", "isProps")


def _infer_type(value: Any) -> str | None:
    """The CastleDB type string a plain Python value is stored as, None when it cannot be told."""
    for kind, code in ((bool, "2"), (int, "3"), (float, "4"), (str, "1")):
        if isinstance(value, kind):
            return code
    return None


def _check_name(name: Any, what: str) -> None:
    if not isinstance(name, str) or not _IDENT.match(name):
        raise CdbError(f"{what} name {name!r} must start with a letter or underscore and continue with letters, digits or underscores")


def _code(type_str: Any) -> str:
    return str(type_str).partition(":")[0]


def _norm_type(type_str: Any, where: str) -> str:
    if isinstance(type_str, int) and not isinstance(type_str, bool):
        type_str = str(type_str)
    if not isinstance(type_str, str) or not type_str:
        raise CdbError(f"{where}: a column type is a CastleDB type string such as \"4\" or \"6:item\", not {type_str!r}")
    return type_str


def _describe(column: dict[str, Any]) -> str:
    return f"type {column.get('typeStr')} ({_TYPE_NAMES.get(_code(column.get('typeStr')), 'unknown')}{', optional' if column.get('opt') else ''})"


def _make_column(name: str, type_str: str, opt: Any, display: Any, kind: Any) -> dict[str, Any]:
    column: dict[str, Any] = {"name": name, "typeStr": type_str}
    if opt:
        column["opt"] = True
    if display is not _MISSING:
        column["display"] = display
    if kind is not _MISSING:
        column["kind"] = kind
    return column


def _same_definition(existing: dict[str, Any], wanted: dict[str, Any], attrs: list[str]) -> bool:
    return (existing.get("typeStr") == wanted["typeStr"] and bool(existing.get("opt")) == bool(wanted.get("opt"))
            and all(existing.get(attr, _MISSING) == wanted[attr] for attr in attrs))


def _column_signature(column: dict[str, Any]) -> dict[str, Any]:
    """A column without its name and with `opt: false` written as absent, for comparing definitions."""
    out = {key: value for key, value in column.items() if key != "name"}
    if not out.get("opt"):
        out.pop("opt", None)
    return out


def _column_spec(spec: Any, where: str) -> dict[str, Any]:
    """A column definition of a patch document or `add_sheet`, normalised."""
    if not isinstance(spec, dict):
        raise CdbError(f"{where}: a column definition is an object, not {_kind(spec)}")
    extra = _set(spec) - _COLUMN_FIELDS
    if extra:
        raise CdbError(f"{where}: a column definition does not take {sorted(extra)}; it takes {sorted(_COLUMN_FIELDS - {'typeStr'})}")
    if "name" not in spec:
        raise CdbError(f"{where}: a column definition needs a 'name'")
    if "type" in spec and "typeStr" in spec:
        raise CdbError(f"{where}: column {spec['name']!r} has both 'type' and 'typeStr'")
    type_str = spec.get("type", spec.get("typeStr"))
    if type_str is None:
        raise CdbError(f"{where}: column {spec['name']!r} needs a 'type'")
    return {"name": spec["name"], "type": type_str, "opt": spec.get("opt", True), "default": spec.get("default", _MISSING),
            "at": spec.get("at"), "display": spec.get("display", _MISSING), "kind": spec.get("kind", _MISSING),
            "sub": spec.get("sub")}


def _attr_values(source: dict[str, Any]) -> dict[str, Any]:
    return {attr: source.get(attr, _MISSING) for attr in ("display", "kind")}


def _apply_attrs(column: dict[str, Any], display: Any, kind: Any) -> None:
    for attr, value in (("display", display), ("kind", kind)):
        if value is _MISSING:
            continue
        if is_remove_marker(value):
            column.pop(attr, None)
        else:
            column[attr] = value


def _index(value: Any, size: int, what: str, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= size:
        raise CdbError(f"{where}: {what} must be a position 0..{size}, not {value!r}")
    return value


def _map_converter(rule: dict[str, Any], where: str) -> Callable[[Any], Any]:
    extra = _set(rule) - {"map", "default"}
    if extra or not isinstance(rule.get("map", {}), dict):
        raise CdbError(f"{where}: convert takes {{\"map\": {{old: new}}, \"default\": value}}, not {rule!r}")
    mapping = rule.get("map", {})

    def convert(value: Any) -> Any:
        key = value if isinstance(value, str) else json.dumps(value)
        if key in mapping:
            return copy.deepcopy(mapping[key])
        if "default" in rule:
            return copy.deepcopy(rule["default"])
        raise CdbError(f"{where}: convert has no entry for {value!r}; add it to 'map' or give a 'default'")
    return convert


def _auto_converter(old: dict[str, Any], new: dict[str, Any], where: str) -> Callable[[Any], Any]:
    """The conversion between two column types that cannot lose a value silently, else `CdbError`."""
    (oc, _, oa), (nc, _, na) = str(old["typeStr"]).partition(":"), str(new["typeStr"]).partition(":")
    hint = "; give convert={'map': {...}} for an explicit rule, or convert='drop' to discard the values"

    def refuse(reason: str = "") -> CdbError:
        return CdbError(f"{where}: no lossless conversion from {_describe(old)} to {_describe(new)}{reason}{hint}")

    if oc == nc and oc in ("5", "10"):
        old_names, new_names = _values(oa), _values(na)

        def remap(value: Any) -> Any:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise CdbError(f"{where}: {value!r} is not a {_TYPE_NAMES[oc]} value of the old type")
            bits = [value] if oc == "5" else [bit for bit in range(value.bit_length()) if value >> bit & 1]
            result = [] if oc == "10" else None
            for bit in bits:
                if bit >= len(old_names):
                    raise CdbError(f"{where}: {value!r} is outside the old type's {len(old_names)} names")
                name = old_names[bit]
                if name not in new_names:
                    raise refuse(f" ({name!r} does not exist in the new type)")
                result = new_names.index(name) if oc == "5" else result + [new_names.index(name)]
            return result if oc == "5" else sum(1 << bit for bit in result)
        return remap
    if oc == nc and oc not in ("6",):
        raise refuse()
    if (oc, nc) in _LOSSLESS:
        return lambda value: value
    if (oc, nc) in (("4", "3"), ("2", "3")):
        def to_int(value: Any) -> Any:
            if isinstance(value, float) and not value.is_integer():
                raise refuse(f" ({value!r} is not a whole number)")
            return int(value)
        return to_int
    if (oc, nc) == ("3", "1") or (oc, nc) == ("4", "1"):
        return lambda value: str(value)
    if (oc, nc) == ("2", "1"):
        return lambda value: "true" if value else "false"
    if (oc, nc) == ("5", "1"):
        names = _values(oa)

        def enum_name(value: Any) -> Any:
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < len(names):
                raise CdbError(f"{where}: {value!r} is not a valid enum index of the old type")
            return names[value]
        return enum_name
    if (oc, nc) == ("1", "5"):
        names = _values(na)

        def enum_index(value: Any) -> Any:
            if value not in names:
                raise refuse(f" ({value!r} is not one of {_show(names)})")
            return value
        return enum_index
    raise refuse()


class Sheet:
    """One table. A thin live view onto the sheet's parsed JSON object."""

    def __init__(self, data: dict[str, Any], db: "CastleDB | None" = None) -> None:
        self.data = data
        self.db = db

    @property
    def name(self) -> str:
        return self.data["name"]

    @property
    def columns(self) -> list[dict[str, Any]]:
        return self.data["columns"]

    @property
    def lines(self) -> list[dict[str, Any]]:
        return self.data["lines"]

    @property
    def key(self) -> str | None:
        """The column whose value identifies a line, or None if the sheet
        has none (sub-sheets of list columns usually do not)."""
        names = [column["name"] for column in self.columns]
        for column in self.columns:
            if column.get("typeStr") == "0":
                return column["name"]
        display = self.data.get("props", {}).get("displayColumn")
        if display in names:
            return display
        return next((name for name in _FALLBACK_KEYS if name in names), None)

    def _key(self) -> str:
        key = self.key
        if key is None:
            raise CdbError(f"Sheet {self.name!r} has no id column")
        return key

    def ids(self) -> list[Any]:
        key = self._key()
        return [line.get(key) for line in self.lines]

    def index_of(self, key_value: Any) -> int:
        key = self._key()
        for index, line in enumerate(self.lines):
            if line.get(key) == key_value:
                return index
        raise KeyError(f"{self.name}: no line with {key}={key_value!r}")

    def find(self, key_value: Any) -> dict[str, Any]:
        return self.lines[self.index_of(key_value)]

    def __getitem__(self, key_value: Any) -> dict[str, Any]:
        return self.find(key_value)

    def __contains__(self, key_value: object) -> bool:
        try:
            self.index_of(key_value)
        except (KeyError, CdbError):
            return False
        return True

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(self.lines)

    def __len__(self) -> int:
        return len(self.lines)

    # -- separators (the group headings CastleDB draws between lines) -----

    @property
    def groups(self) -> list[str]:
        return list(self.data.get("props", {}).get("separatorTitles", []))

    def _insert(self, index: int, line: dict[str, Any], *, group_end: bool = False) -> None:
        self.lines.insert(index, line)
        separators = self.data.get("separators")
        if separators:
            self.data["separators"] = [
                value + 1 if (value >= index if group_end else value > index) else value
                for value in separators
            ]

    def add(self, line: dict[str, Any], *, group: str | None = None, before: Any = None,
            replace: bool = False) -> dict[str, Any]:
        """Append a line (or insert it at the end of `group`, or before the
        line whose key is `before`). A line whose key already exists raises
        unless `replace=True`, which swaps it in place. Returns the stored
        line."""
        key = self.key
        if key is not None and line.get(key) is not None and line[key] in self:
            if not replace:
                raise CdbError(f"{self.name}: a line with {key}={line[key]!r} already exists")
            self.lines[self.index_of(line[key])] = line
            return line
        if before is not None:
            self._insert(self.index_of(before), line)
        elif group is not None:
            titles = self.groups
            if group not in titles:
                raise CdbError(f"{self.name}: no group named {group!r}; have {titles}")
            separators = self.data.get("separators") or []
            position = titles.index(group)
            start = separators[position]
            later = [value for value in separators if value > start]
            self._insert(min(later) if later else len(self.lines), line, group_end=True)
        else:
            self._insert(len(self.lines), line)
        return line

    def clone(self, source_key: Any, new_key: Any, changes: dict[str, Any] | None = None,
              **fields: Any) -> dict[str, Any]:
        """Deep-copy a line under a new key, apply `changes`, and insert it
        right after the original, inside the original's group. The usual way
        to make a new thing: copy a similar one and tweak it."""
        index = self.index_of(source_key)
        key = self._key()
        if new_key in self:
            raise CdbError(f"{self.name}: a line with {key}={new_key!r} already exists")
        line = copy.deepcopy(self.lines[index])
        line[key] = new_key
        line.update(copy.deepcopy(changes or {}))
        line.update(copy.deepcopy(fields))
        self._insert(index + 1, line, group_end=True)
        if self.db is not None:
            self.db._cloned[(self.name, new_key)] = source_key
        return line

    def modify(self, key_value: Any, changes: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
        """Replace the given fields of an existing line (each value replaces
        that field whole; nested sub-sheet lists are not merged - use `set`,
        `append`, `insert`, `remove_at` or `merge_list` to touch part of one).
        A value of `{"$remove": true}` removes the field instead, so the game's
        default applies. Values for enum, flags and custom-type columns are
        converted as `set` does; a bad one raises before anything changes."""
        line = self.find(key_value)
        updates = {**(changes or {}), **fields}
        columns = {column["name"]: column for column in self.columns}
        converted = {name: self._coerce(columns.get(name), value, key_value, name)
                     for name, value in updates.items() if not is_remove_marker(value)}
        for name, value in updates.items():
            if is_remove_marker(value):
                line.pop(name, None)
            else:
                line[name] = converted[name]
        return line

    # -- path access ------------------------------------------------------

    def get(self, key_value: Any, path: str, default: Any = _MISSING, *, decode: bool = False) -> Any:
        """Read inside a line: `sheet.get("RapierBase", "strikeChain[2].power[0]")`.
        Paths use `.` for object fields, `[n]` (negative counts from the
        end) for list items and `[field=value]` for the list item whose
        `field` equals `value`. A path that does not exist raises `CdbError`
        naming the failing segment and what is there, unless `default` is given.
        `decode=True` turns an enum index into its name, a flags mask into the
        list of flag names and a custom-type value into `"Case"` /
        `("Case", args...)` - the forms `set` accepts."""
        try:
            container, last, columns, _ = self._descend(key_value, path)
            value = self._read(container, last, key_value, path)
            if decode and last[0] == "field":
                column = next((c for c in columns or () if c["name"] == last[1]), None)
                if column is not None:
                    value = _decode_value(self.db, column, value)
            return value
        except CdbError:
            if default is _MISSING:
                raise
            return default

    def set(self, key_value: Any, path: str, value: Any, *, create: bool = False, type: Any = None) -> dict[str, Any]:
        """Replace one value inside a line, leaving everything around it alone:
        `sheet.set("RapierBase", "strikeChain[2].power[0]", 40)`. The last
        segment may name a field the line does not have yet, as long as the
        sheet has such a column; a column the sheet lacks raises `CdbError`
        pointing at `add_column`, or with `create=True` is added first (optional,
        of `type`, which defaults to the CastleDB type of a bool/int/float/string
        `value`). Into an enum column you may set the
        constructor name, into a flags column a list of flag names, into a
        custom-type column a tuple `("Case", arg...)`; they are converted to
        what the file stores and an invalid one raises `CdbError` saying
        precisely what is wrong. Returns the line."""
        container, last, columns, owner = self._descend(key_value, path)
        kind, where = last[0], last[1]
        if kind == "field":
            if not isinstance(container, dict):
                raise self._error(key_value, path, f"cannot set field {where!r}: the value before it is not an object")
            column = next((c for c in columns or () if c["name"] == where), None)
            added: Sheet | None = None
            if where not in container and columns is not None:
                names = [column["name"] for column in columns]
                if where not in names and where not in self._implicit():
                    if not create or self.db is None or owner not in self.db:
                        raise self._error(key_value, path, f"no column {where!r}; columns: {_show(names)}; "
                                                           f"add it with add_column({where!r}, <type>) or pass create=True")
                    type_str = type if type is not None else _infer_type(value)
                    if type_str is None:
                        raise self._error(key_value, path, f"cannot infer the column type of {_kind(value)}; pass type=")
                    added = self.db[owner]
                    added.add_column(where, type_str)
                    column = added.column(where)
            try:
                container[where] = self._coerce(column, value, key_value, path)
            except Exception:
                if added is not None:
                    added.remove_column(where, force=True)
                raise
        else:
            items, index = self._position(container, last, key_value, path)
            items[index] = value
        return self.find(key_value)

    def remove_field(self, key_value: Any, path: str, *, missing_ok: bool = False) -> dict[str, Any]:
        """Delete one field inside a line, so the game's default applies:
        `sheet.remove_field("RapierBase", "strikeChain[1].fxId")`. The path
        must end in a field (list items go through `remove_at`); a field the
        line does not have raises `CdbError` unless `missing_ok`. A line's own
        key cannot be removed. Returns the line."""
        container, last, _, _ = self._descend(key_value, path)
        if last[0] != "field":
            raise self._error(key_value, path, "remove_field needs a path ending in a field; use remove_at for list items")
        if not isinstance(container, dict):
            raise self._error(key_value, path, f"cannot remove field {last[1]!r}: the value before it is {_kind(container)}, not an object")
        if last[1] not in container:
            if missing_ok:
                return self.find(key_value)
            raise self._error(key_value, path, f"no field {last[1]!r} to remove; has: {_show(container)}")
        if container is self.find(key_value) and last[1] == self.key:
            raise self._error(key_value, path, f"cannot remove {last[1]!r}: it is the line's key")
        del container[last[1]]
        return self.find(key_value)

    def append(self, key_value: Any, path: str, value: Any) -> dict[str, Any]:
        """Add `value` at the end of the list at `path` (a list column with no
        value yet becomes `[value]`): `sheet.append("Rapier", "strikeChain", {...})`."""
        items, _ = self._list_at(key_value, path)
        items.append(value)
        return self.find(key_value)

    def insert(self, key_value: Any, path: str, index: int, value: Any) -> dict[str, Any]:
        """Insert `value` before position `index` of the list at `path`
        (`0..len`; negative counts from the end like `list.insert`)."""
        items, _ = self._list_at(key_value, path)
        if isinstance(index, bool) or not isinstance(index, int) or not -len(items) <= index <= len(items):
            raise self._error(key_value, path, f"cannot insert at {index!r}: the list has {len(items)} items (valid positions 0..{len(items)})")
        items.insert(index, value)
        return self.find(key_value)

    def remove_at(self, key_value: Any, path: str) -> Any:
        """Remove the list item `path` ends in (`strikeChain[1]`, `list[-1]`,
        `list[id=Name]`) and return it."""
        container, last, _, _ = self._descend(key_value, path)
        if last[0] == "field":
            raise self._error(key_value, path, "remove_at needs a path ending in [n] or [field=value]; use remove_field for object fields")
        items, index = self._position(container, last, key_value, path)
        return items.pop(index)

    def list_key(self, key_value: Any, path: str) -> str | None:
        """The field that identifies the items of the list at `path`: the
        unique-id column of its sub-sheet (`sheet@column`), else that
        sub-sheet's display column, else a column named like `id`/`item`/`name`;
        None if the sheet declares none (pass `key=` to `merge_list`)."""
        _, sub = self._list_at(key_value, path, create=False)
        return self._sub_key(sub)

    def merge_list(self, key_value: Any, path: str, items: list[dict[str, Any]], *, key: str | None = None) -> dict[str, Any]:
        """Keyed merge into the list at `path`: for each object in `items`,
        the existing item with the same `key` field is updated (objects merge
        recursively, everything else is replaced, `{"$remove": true}` removes a
        field); an item with a new key is appended. Other items and the order
        of existing ones are untouched, so two mods merging different keys
        compose. `key` defaults to `list_key`. Nothing changes if any item is
        invalid."""
        current, sub = self._list_at(key_value, path)
        name = key or self._sub_key(sub)
        if name is None:
            raise self._error(key_value, path, f"the items of {sub!r} have no identifying column; pass key=")
        work = copy.deepcopy(current)
        positions: dict[Any, int] = {}
        for index, item in enumerate(work):
            if isinstance(item, dict) and name in item:
                positions.setdefault(json.dumps(item[name]), index)
        for item in items:
            if not isinstance(item, dict) or name not in item:
                raise self._error(key_value, path, f"merge item {item!r} needs a {name!r} field")
            ident = json.dumps(item[name])
            if ident in positions:
                _merge_object(work[positions[ident]], item)
            else:
                positions[ident] = len(work)
                work.append(copy.deepcopy(item))
        current[:] = work
        return self.find(key_value)

    def edit(self, key_value: Any, operations: list[dict[str, Any]]) -> dict[str, Any]:
        """Run a list of path operations on one line, as a patch document's
        `"edit"` does: `{"op": "set", "path": ..., "value": ...}` (with
        `"create": true` and optionally `"type"` to add a missing column),
        `unset` (`path`), `append` (`path`, `value`), `insert` (`path`, `at`, `value`),
        `remove` (`path` ending in `[n]`/`[field=value]`) and `merge` (`path`,
        `value`: list, optional `key`). All or nothing: a failing operation
        restores the line (and any column a `create` added) and names the operation."""
        line = self.find(key_value)
        backup = copy.deepcopy(line)
        creates = self.db is not None and any(isinstance(op, dict) and op.get("create") for op in operations)
        schema = copy.deepcopy(self.db.data["sheets"]) if creates else None
        try:
            for number, operation in enumerate(operations):
                try:
                    self._run(key_value, operation)
                except CdbError as error:
                    raise CdbError(f"edit #{number} {operation!r}: {error}") from None
        except Exception:
            if schema is not None:
                self.db.data["sheets"][:] = schema
                self.db._index.clear()
                line = self.db[self.name].find(key_value)
            line.clear()
            line.update(backup)
            raise
        return line

    _OPERATIONS = {"set": {"value", "create", "type"}, "unset": _set(), "append": {"value"}, "insert": {"at", "value"},
                   "remove": _set(), "merge": {"value", "key"}}

    def _run(self, key_value: Any, operation: Any) -> None:
        if not isinstance(operation, dict) or operation.get("op") not in self._OPERATIONS:
            raise CdbError(f"an operation is an object with 'op' one of {_show(self._OPERATIONS)}")
        verb, path = operation["op"], operation.get("path")
        if not isinstance(path, str):
            raise CdbError(f"{verb} needs a 'path' string")
        extra = _set(operation) - {"op", "path"} - self._OPERATIONS[verb]
        if extra:
            raise CdbError(f"{verb} does not take {sorted(extra)}")
        required = self._OPERATIONS[verb] - {"key", "create", "type"}
        missing = required - _set(operation)
        if missing:
            raise CdbError(f"{verb} needs {sorted(missing)}")
        value = copy.deepcopy(operation.get("value"))
        if verb == "set":
            self.set(key_value, path, value, create=bool(operation.get("create", False)), type=operation.get("type"))
        elif verb == "unset":
            self.remove_field(key_value, path)
        elif verb == "append":
            self.append(key_value, path, value)
        elif verb == "insert":
            self.insert(key_value, path, operation["at"], value)
        elif verb == "remove":
            self.remove_at(key_value, path)
        else:
            if not isinstance(value, list):
                raise CdbError(f"merge needs 'value' to be a list of objects, not {_kind(value)}")
            self.merge_list(key_value, path, value, key=operation.get("key"))

    def _coerce(self, column: dict[str, Any] | None, value: Any, key_value: Any, path: str) -> Any:
        """`value` converted for `column` (see `set`), checked when the column is an enum, flags or custom
        type; `CdbError` otherwise untouched."""
        if column is None:
            return value
        where = f"{self.name} {key_value!r}, path {path!r}" if key_value is not None else path
        value = _coerce_value(self.db, column, value, where)
        code = str(column.get("typeStr", "")).partition(":")[0]
        if code in ("5", "9", "10") and value is not None:
            problems: list[Problem] = []
            db = self.db if self.db is not None else CastleDB({"sheets": []})
            db._check_value(self, column, value, key_value, self.name, path, problems, {})
            problems = [p for p in problems if p.kind != "dangling-ref"]
            if problems:
                raise CdbError(f"{where}: " + "; ".join(p.message for p in problems))
        return value

    def _sub_key(self, sub_name: str) -> str | None:
        if self.db is None or sub_name not in self.db:
            return None
        return self.db[sub_name].key

    def _list_at(self, key_value: Any, path: str, *, create: bool = True) -> tuple[list, str]:
        """The list `path` names and the name of its sub-sheet. A list column the line has no value for
        is created empty when `create`."""
        container, last, columns, sheet_name = self._descend(key_value, path)
        if last[0] == "field":
            if not isinstance(container, dict):
                raise self._error(key_value, path, f"cannot read field {last[1]!r}: the value before it is {_kind(container)}, not an object")
            if last[1] not in container:
                column = next((c for c in columns or () if c["name"] == last[1]), None)
                if create and column is not None and str(column.get("typeStr")) == "8":
                    container[last[1]] = []
                else:
                    raise self._error(key_value, path, f"no field {last[1]!r}; has: {_show(container)}")
            current, sheet_name = container[last[1]], f"{sheet_name}@{last[1]}"
        else:
            items, index = self._position(container, last, key_value, path)
            current = items[index]
        if not isinstance(current, list):
            raise self._error(key_value, path, f"{path!r} is {_kind(current)}, not a list")
        return current, sheet_name

    def _implicit(self) -> set[str]:
        props = self.data.get("props", {})
        return {name for name, flag in (("group", "hasGroup"), ("index", "hasIndex")) if props.get(flag)}

    def _error(self, key_value: Any, path: str, message: str) -> CdbError:
        return CdbError(f"{self.name} {key_value!r}, path {path!r}: {message}")

    def _position(self, container: Any, segment: tuple[str, Any], key_value: Any, path: str) -> tuple[list, int]:
        """(list, index) for an `index` or `select` segment applied to `container`."""
        kind, where = segment
        if not isinstance(container, list):
            shown = f"[{where}]" if kind == "index" else "[{}={}]".format(*where)
            raise self._error(key_value, path, f"{shown} needs a list, found {_kind(container)}")
        if kind == "index":
            if not -len(container) <= where < len(container):
                valid = f"0..{len(container) - 1}" if container else "it is empty"
                raise self._error(key_value, path, f"index [{where}] is out of range ({len(container)} items; {valid})")
            return container, where
        field, text = where
        found = [i for i, item in enumerate(container)
                 if isinstance(item, dict) and field in item and (item[field] == text or str(item[field]) == text)]
        if not found:
            have = [str(item[field]) for item in container if isinstance(item, dict) and field in item]
            raise self._error(key_value, path, f"no list item with {field}={text!r}; has: {_show(have)}")
        if len(found) > 1:
            raise self._error(key_value, path, f"[{field}={text}] is ambiguous: items {_show(found)} all match")
        return container, found[0]

    def _read(self, container: Any, segment: tuple[str, Any], key_value: Any, path: str) -> Any:
        kind, where = segment
        if kind != "field":
            items, index = self._position(container, segment, key_value, path)
            return items[index]
        if not isinstance(container, dict):
            raise self._error(key_value, path, f"cannot read field {where!r}: the value before it is {_kind(container)}, not an object")
        if where not in container:
            raise self._error(key_value, path, f"no field {where!r}; has: {_show(container)}")
        return container[where]

    def _descend(self, key_value: Any, path: str) -> tuple[Any, tuple[str, Any], list | None, str]:
        """Walk all but the last segment. Returns (container, last segment, the
        container's schema columns when known, the sheet name that schema is
        from - `weapon@strikeChain` for items of that list)."""
        segments = _parse_path(path, f"{self.name} {key_value!r}")
        current: Any = self.find(key_value)
        columns: list | None = self.columns
        sheet_name = self.name
        for segment in segments[:-1]:
            kind, where = segment
            if kind == "field":
                if not isinstance(current, dict):
                    raise self._error(key_value, path, f"cannot read field {where!r}: the value before it is {_kind(current)}, not an object")
                if where not in current:
                    extra = ""
                    if columns is not None and where in [column["name"] for column in columns]:
                        extra = " (the column exists but this line has no value; set the whole field instead)"
                    raise self._error(key_value, path, f"no field {where!r}{extra}; has: {_show(current)}")
                column = next((c for c in columns or () if c["name"] == where), None)
                sheet_name += "@" + where
                columns = None
                if column is not None and column.get("typeStr") in ("8", "17") and self.db is not None and sheet_name in self.db:
                    columns = self.db[sheet_name].columns
                current = current[where]
            else:
                items, index = self._position(current, segment, key_value, path)
                current = items[index]
        return current, segments[-1], columns, sheet_name

    # -- schema: columns, properties, separators ---------------------------

    def _db(self) -> "CastleDB":
        if self.db is None:
            raise CdbError(f"{self.name}: schema changes need a sheet that belongs to a CastleDB")
        return self.db

    def column(self, name: str) -> dict[str, Any]:
        """The live column object called `name`; `CdbError` listing the columns when there is none."""
        for column in self.columns:
            if column["name"] == name:
                return column
        names = [column["name"] for column in self.columns]
        raise CdbError(f"{self.name}: no column {name!r}{_near(name, names)}; columns: {_show(names)}")

    def add_column(self, name: str, type: Any, *, opt: bool = True, default: Any = _MISSING, at: int | None = None,
                   display: Any = _MISSING, kind: Any = _MISSING, sub: dict[str, Any] | None = None,
                   conflict: str = "error") -> bool:
        """Add a column: `type` is a CastleDB type string (`"3"` int, `"4"` float, `"6:item"` reference,
        `"8"` list, `"5:A,B"` enum...). The column is optional (`opt`) by default, so a line without a
        value for it stays valid and code that does not know the column ignores it. `default`, when given,
        becomes the value of the column in every existing line that has none (for a column of a
        sub-sheet such as `weapon@strikeChain`, in every nested item). `at` is the column position
        (default: last). A list or properties column creates its `sheet@column` sub-sheet, with the
        columns and props of `sub={"columns": [...], "props": {...}}` (default: none).

        Adding a column that already exists with the same definition does nothing (False). A different
        definition raises `CdbError`, or with `conflict="keep"` keeps the existing column and records a
        note (the runtime logs it as a warning). Nothing changes when anything is invalid. Returns
        whether a column was added."""
        db = self._db()
        _check_name(name, "column")
        where = f"{self.name}.{name}"
        type_str = _norm_type(type, where)
        column = _make_column(name, type_str, opt, display, kind)
        given = [attr for attr, value in (("display", display), ("kind", kind)) if value is not _MISSING]
        existing = next((c for c in self.columns if c["name"] == name), None)
        if existing is not None:
            if _same_definition(existing, column, given):
                return False
            message = f"{where} already exists as {_describe(existing)}; it cannot be added as {_describe(column)}"
            if conflict == "keep":
                db._events.append(("note", message + "; the earlier definition stays"))
                return False
            raise CdbError(message + "; use retype_column to change it")
        if name in self._implicit():
            raise CdbError(f"{where}: {name!r} is a built-in field of this sheet and cannot be a column")
        db._check_type(type_str, where)
        code = _code(type_str)
        position = len(self.columns) if at is None else _index(at, len(self.columns), "at", where)
        rows = db._rows(self.name)
        if code == "0" and rows:
            raise CdbError(f"{where}: a unique-id column cannot be added to a sheet that has {len(rows)} lines (they would share one id)")
        if sub is not None and code not in _SUB_CODES:
            raise CdbError(f"{where}: 'sub' only applies to list (8) and properties (17) columns")
        sub_name = f"{self.name}@{name}"
        created: list[dict[str, Any]] = []
        refs: list[tuple[str, str]] = []
        if code in _SUB_CODES:
            if sub_name in db:
                if sub and sub.get("columns"):
                    raise CdbError(f"{where}: the sheet {sub_name!r} already exists")
            else:
                created = db._build_sheets(sub_name, (sub or {}).get("columns", ()), (sub or {}).get("props"), None,
                                           owner=code, refs=refs)
        size = len(db.data["sheets"])
        db.data["sheets"].extend(created)
        try:
            db._settle(refs)
            value = self._checked_default(column, default, where) if default is not _MISSING else _MISSING
        except Exception:
            del db.data["sheets"][size:]
            raise
        self.columns.insert(position, column)
        if value is not _MISSING:
            for row in rows:
                if name not in row:
                    row[name] = copy.deepcopy(value)
            db._events.append(("filled", self.name, name))
        return True

    def _checked_default(self, column: dict[str, Any], default: Any, where: str) -> Any:
        value = _coerce_value(self.db, column, copy.deepcopy(default), where)
        problems: list[Problem] = []
        self.db._check_value(self, column, value, None, self.name, column["name"], problems, {})
        if problems:
            raise CdbError(f"{where}: default {default!r}: " + "; ".join(problem.message for problem in problems))
        return value

    def remove_column(self, name: str, *, force: bool = False, missing_ok: bool = False) -> bool:
        """Remove a column and its value from every line (a list or properties column also removes its
        sub-sheets). Refused (`CdbError`) while another sheet has a reference column (`6:sheet`) to the
        sheet this unique-id column identifies or to the removed sub-sheets, unless `force`. A column
        that does not exist raises unless `missing_ok` (returns False). Returns whether one was removed."""
        db = self._db()
        if missing_ok and not any(c["name"] == name for c in self.columns):
            return False
        column = self.column(name)
        code = _code(column["typeStr"])
        owned = db._descendants(f"{self.name}@{name}") if code in _SUB_CODES else _set()
        if not force:
            targets = owned | ({self.name} if code == "0" and "@" not in self.name else _set())
            refs = db._references(targets, exclude=owned)
            if refs:
                raise CdbError(f"{self.name}.{name} cannot be removed: referenced by {_show(refs)}; pass force=True to remove it anyway")
        for row in db._rows(self.name):
            row.pop(name, None)
        self.columns.remove(column)
        if owned:
            db.data["sheets"][:] = [raw for raw in db.data["sheets"] if raw["name"] not in owned]
            db._index.clear()
        props = self.data.get("props", {})
        for prop in ("displayColumn", "displayIcon"):
            if props.get(prop) == name:
                del props[prop]
        db._events.append(("removed", self.name, name))
        return True

    def rename_column(self, name: str, new_name: str) -> None:
        """Rename a column and the value in every line (and the sub-sheets of a list or properties
        column, the `displayColumn`/`displayIcon` props and reference columns that name those
        sub-sheets)."""
        db = self._db()
        column = self.column(name)
        _check_name(new_name, "column")
        if any(c["name"] == new_name for c in self.columns):
            raise CdbError(f"{self.name}: cannot rename {name!r} to {new_name!r}: that column already exists")
        if new_name in self._implicit():
            raise CdbError(f"{self.name}: {new_name!r} is a built-in field of this sheet and cannot be a column")
        if name == new_name:
            return
        for row in db._rows(self.name):
            if name in row:
                items = [(new_name if key == name else key, value) for key, value in row.items()]
                row.clear()
                row.update(items)
        column["name"] = new_name
        props = self.data.get("props", {})
        for prop in ("displayColumn", "displayIcon"):
            if props.get(prop) == name:
                props[prop] = new_name
        if _code(column["typeStr"]) in _SUB_CODES:
            old_prefix, new_prefix = f"{self.name}@{name}", f"{self.name}@{new_name}"
            for raw in db.data["sheets"]:
                if raw["name"] == old_prefix or raw["name"].startswith(old_prefix + "@"):
                    raw["name"] = new_prefix + raw["name"][len(old_prefix):]
                for other in raw["columns"]:
                    code, _, argument = str(other.get("typeStr", "")).partition(":")
                    if code == "6" and (argument == old_prefix or argument.startswith(old_prefix + "@")):
                        other["typeStr"] = f"6:{new_prefix}{argument[len(old_prefix):]}"
            db._index.clear()
        db._events.append(("renamed", self.name, name, new_name))

    def retype_column(self, name: str, type: Any = None, *, convert: Any = None, opt: bool | None = None,
                      display: Any = _MISSING, kind: Any = _MISSING) -> bool:
        """Change a column's `type` (a CastleDB type string; None keeps it), its `opt`ionality, or its
        `display`/`kind` attributes (`{"$remove": true}` drops one). Existing values are converted by
        `convert`:

        * None / `"auto"`: only conversions that cannot lose a value silently: int -> float, int/float ->
          string, id <-> string <-> file, bool -> int/string, reference -> string and string -> reference
          (every value must name a line), enum -> string, string -> enum (every value must be a name),
          enum -> enum and flags -> flags with other or more names (every value in use must keep a
          counterpart), float -> int (only whole numbers). Anything else raises `CdbError` naming
          what to pass instead.
        * `{"map": {old: new, ...}, "default": value}`: an explicit table (keys are the old value, or its
          JSON text for non-strings; unmapped values use `default`, or raise without one).
        * `"drop"`: discard the values.
        * a function `value -> new value` (Python only).

        Converted values are checked against the new type and the unique-id rule; nothing changes unless
        all of them pass. A list or properties column cannot change type (remove it and add another).
        Returns whether anything changed."""
        db = self._db()
        column = self.column(name)
        where = f"{self.name}.{name}"
        old_type = column["typeStr"]
        new_type = old_type if type is None else _norm_type(type, where)
        new = dict(column)
        new["typeStr"] = new_type
        if opt is not None:
            new.pop("opt", None)
            if opt:
                new["opt"] = True
        _apply_attrs(new, display, kind)
        if new == column:
            return False
        rows = db._rows(self.name)
        plan: list[tuple[dict[str, Any], Any]] = []
        if new_type != old_type:
            db._check_type(new_type, where)
            if _code(old_type) in _SUB_CODES or _code(new_type) in _SUB_CODES:
                raise CdbError(f"{where}: a list or properties column cannot change type ({old_type} -> {new_type}); "
                               "remove the column and add the new one")
            plan = self._convert_plan(column, new, rows, convert, where)
        elif not new.get("opt") and column.get("opt") and _code(new_type) in ("0", "2", "3", "4", "8", "17"):
            nulls = [row for row in rows if name in row and row[name] is None]
            if nulls:
                raise CdbError(f"{where}: {len(nulls)} lines hold null, which a non-optional {_describe(new)} column cannot")
        for row, value in plan:
            if value is _MISSING:
                row.pop(name, None)
            else:
                row[name] = value
        column.clear()
        column.update(new)
        return True

    def _convert_plan(self, old: dict[str, Any], new: dict[str, Any], rows: list[dict[str, Any]], convert: Any,
                      where: str) -> list[tuple[dict[str, Any], Any]]:
        name = old["name"]
        holders = [row for row in rows if name in row]
        if convert == "drop":
            return [(row, _MISSING) for row in holders]
        if convert is None or convert == "auto":
            function = _auto_converter(old, new, where)
        elif callable(convert):
            function = convert
        elif isinstance(convert, dict):
            function = _map_converter(convert, where)
        else:
            raise CdbError(f"{where}: convert is 'auto', 'drop', {{\"map\": {{...}}}} or a function, not {convert!r}")
        plan: list[tuple[dict[str, Any], Any]] = []
        for row in holders:
            value = row[name]
            if value is None:
                plan.append((row, None))
                continue
            try:
                converted = function(copy.deepcopy(value))
            except CdbError:
                raise
            except (TypeError, ValueError, KeyError) as error:
                raise CdbError(f"{where}: cannot convert {value!r}: {error}") from None
            plan.append((row, _coerce_value(self.db, new, converted, where)))
        problems: list[Problem] = []
        cache: dict[str, set[Any] | None] = {}
        for row, value in plan:
            self.db._check_value(self, new, value, None, self.name, name, problems, cache)
        if problems:
            raise CdbError(f"{where}: converting to {_describe(new)} produces invalid values: "
                           + "; ".join(problem.message for problem in problems[:3]) + (" ..." if len(problems) > 3 else ""))
        if _code(new["typeStr"]) == "0":
            values = [value for _, value in plan]
            if any(not isinstance(v, str) or v == "" for v in values) or len(_set(values)) != len(values):
                raise CdbError(f"{where}: a unique-id column needs non-empty values that differ from each other")
        return plan

    def move_column(self, name: str, at: int) -> None:
        """Move a column to position `at` (0 is first)."""
        column = self.column(name)
        _index(at, len(self.columns) - 1, "at", f"{self.name}.{name}")
        self.columns.remove(column)
        self.columns.insert(at, column)

    def edit_props(self, changes: dict[str, Any]) -> None:
        """Change the sheet's `props`: each key is replaced, an object merges, `{"$remove": true}`
        removes a key. `displayColumn`/`displayIcon` must name a column, `separatorTitles` is a list of
        strings and `hasGroup`/`hasIndex`/`hide`/`isProps` are true/false."""
        if not isinstance(changes, dict):
            raise CdbError(f"{self.name}: props changes are an object, not {_kind(changes)}")
        merged = copy.deepcopy(self.data.get("props", {}))
        _merge_object(merged, changes)
        names = [column["name"] for column in self.columns]
        for prop in ("displayColumn", "displayIcon"):
            if prop in merged and merged[prop] not in names:
                raise CdbError(f"{self.name}: props {prop} {merged[prop]!r} is not a column{_near(merged[prop], names)}; columns: {_show(names)}")
        titles = merged.get("separatorTitles", [])
        if not isinstance(titles, list) or not all(isinstance(title, str) for title in titles):
            raise CdbError(f"{self.name}: props separatorTitles must be a list of strings")
        for prop in _PROP_FLAGS:
            if prop in merged and not isinstance(merged[prop], bool):
                raise CdbError(f"{self.name}: props {prop} must be true or false, not {merged[prop]!r}")
        self.data["props"] = merged

    def set_separators(self, positions: list[int]) -> None:
        """Replace the separator positions (the index of the line each group starts at, ascending,
        `0..len(lines)`); there is one per `separatorTitles` entry."""
        if (not isinstance(positions, list) or any(isinstance(p, bool) or not isinstance(p, int) for p in positions)
                or positions != sorted(positions) or any(not 0 <= p <= len(self.lines) for p in positions)):
            raise CdbError(f"{self.name}: separators are ascending line positions 0..{len(self.lines)}, not {positions!r}")
        self.data["separators"] = list(positions)

    def _check_structure(self) -> None:
        """`CdbError` when `separators` and `props.separatorTitles` disagree."""
        titles = self.data.get("props", {}).get("separatorTitles", [])
        separators = self.data.get("separators")
        if isinstance(titles, list) and isinstance(separators, list) and len(titles) != len(separators):
            raise CdbError(f"{self.name}: {len(separators)} separators but {len(titles)} separatorTitles")

    def _column_op(self, operation: Any, conflict: str) -> None:
        """One entry of a patch document's `columns` list."""
        if not isinstance(operation, dict) or operation.get("op") not in _COLUMN_OPS:
            raise CdbError(f"a column operation is an object with 'op' one of {_show(_COLUMN_OPS)}")
        verb = operation["op"]
        extra = _set(operation) - {"op"} - _COLUMN_OPS[verb]
        if extra:
            raise CdbError(f"{verb} does not take {sorted(extra)}; it takes {sorted(_COLUMN_OPS[verb])}")
        if "name" not in operation:
            raise CdbError(f"{verb} needs a 'name'")
        name = operation["name"]
        if verb == "add":
            spec = _column_spec({key: value for key, value in operation.items() if key != "op"}, self.name)
            self.add_column(name, spec["type"], opt=spec["opt"], default=spec["default"], at=spec["at"],
                            display=spec["display"], kind=spec["kind"], sub=spec["sub"], conflict=conflict)
        elif verb == "remove":
            self.remove_column(name, force=bool(operation.get("force", False)))
        elif verb == "rename":
            if "to" not in operation:
                raise CdbError("rename needs 'to'")
            self.rename_column(name, operation["to"])
        elif verb == "move":
            if "at" not in operation:
                raise CdbError("move needs 'at'")
            self.move_column(name, operation["at"])
        else:
            if "type" in operation and "typeStr" in operation:
                raise CdbError("retype takes 'type' or 'typeStr', not both")
            self.retype_column(name, operation.get("type", operation.get("typeStr")), convert=operation.get("convert"),
                               opt=operation.get("opt"), display=operation.get("display", _MISSING),
                               kind=operation.get("kind", _MISSING))

    def remove(self, key_value: Any) -> dict[str, Any]:
        index = self.index_of(key_value)
        line = self.lines.pop(index)
        separators = self.data.get("separators")
        if separators:
            self.data["separators"] = [value - 1 if value > index else value for value in separators]
        return line

    def __repr__(self) -> str:
        return f"<Sheet {self.name!r} columns={len(self.columns)} lines={len(self.lines)}>"


class CastleDB:
    """A whole `.cdb` document."""

    def __init__(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict) or not isinstance(data.get("sheets"), list):
            raise CdbError("Not a CastleDB document: missing 'sheets'")
        self.data = data
        self._index: dict[str, Sheet] = {}
        # (sheet, new key) -> source key of lines made by `Sheet.clone`: a copy inherits its source's problems.
        self._cloned: dict[tuple[str, Any], Any] = {}
        # Schema changes made so far, for the runtime's overlap warnings: ("removed", sheet, column),
        # ("renamed", sheet, old, new), ("filled", sheet, column), ("note", message).
        self._events: list[tuple] = []
        # While not None, reference columns added by schema operations are verified together at the end
        # of `apply` (they may name sheets the same document creates).
        self._deferred: list[tuple[str, str]] | None = None

    @classmethod
    def loads(cls, text: str | bytes) -> "CastleDB":
        try:
            return cls(json.loads(text))
        except json.JSONDecodeError as error:
            raise CdbError(f"CastleDB JSON is invalid: {error}") from error

    @classmethod
    def load(cls, path: str | Path) -> "CastleDB":
        return cls.loads(Path(path).read_bytes())

    def dumps(self, *, indent: int | None = None) -> str:
        if indent is None:
            return json.dumps(self.data, ensure_ascii=False, separators=(",", ":"))
        return json.dumps(self.data, ensure_ascii=False, indent=indent)

    def save(self, path: str | Path, *, indent: int | None = None) -> None:
        Path(path).write_text(self.dumps(indent=indent), encoding="utf-8")

    @property
    def sheets(self) -> list[Sheet]:
        return [self[sheet["name"]] for sheet in self.data["sheets"]]

    def _find(self, name: str) -> Sheet:
        cached = self._index.get(name)
        if cached is not None and cached.data in self.data["sheets"]:
            return cached
        for sheet in self.data["sheets"]:
            if sheet["name"] == name:
                self._index[name] = found = Sheet(sheet, self)
                return found
        raise KeyError(f"No sheet named {name!r}")

    def __getitem__(self, name: str) -> Sheet:
        return self._find(name)

    def __contains__(self, name: object) -> bool:
        return any(sheet["name"] == name for sheet in self.data["sheets"])

    def __iter__(self) -> Iterator[Sheet]:
        return iter(self.sheets)

    # -- sheets and columns ---------------------------------------------------

    def _rows(self, name: str) -> list[dict[str, Any]]:
        """The live row objects of sheet `name`: its lines, or for `sheet@column` the items of that list (or
        object) in every line of the parent."""
        parts = name.split("@")
        if parts[0] not in self:
            return []
        containers: list[Any] = [line for line in self[parts[0]].lines if isinstance(line, dict)]
        for part in parts[1:]:
            nested: list[Any] = []
            for container in containers:
                value = container.get(part)
                if isinstance(value, list):
                    nested.extend(item for item in value if isinstance(item, dict))
                elif isinstance(value, dict):
                    nested.append(value)
            containers = nested
        return containers

    def _descendants(self, name: str) -> set[str]:
        """`name` and the sub-sheets below it, as far as they exist."""
        return {raw["name"] for raw in self.data["sheets"] if raw["name"] == name or raw["name"].startswith(name + "@")}

    def _references(self, targets: set[str], exclude: Any = ()) -> list[str]:
        """`sheet.column` of every reference column (`6:target`) to one of `targets`, outside `exclude`."""
        found = []
        for raw in self.data["sheets"]:
            if raw["name"] in exclude:
                continue
            for column in raw["columns"]:
                code, _, argument = str(column.get("typeStr", "")).partition(":")
                if code == "6" and argument in targets:
                    found.append(f"{raw['name']}.{column['name']}")
        return found

    def _check_type(self, type_str: str, where: str, refs: list[tuple[str, str]] | None = None) -> None:
        """`CdbError` when `type_str` cannot be a column type. A reference's target sheet is verified
        straight away, or by `_settle` once the sheets it may name exist (`refs` collects them)."""
        code, _, argument = type_str.partition(":")
        if code not in _TYPE_NAMES:
            known = ", ".join(f"{c} {n}" for c, n in _TYPE_NAMES.items())
            raise CdbError(f"{where}: unknown column type {type_str!r}; the codes are {known}")
        if code in ("5", "10"):
            names = _values(argument)
            if not names or "" in names or len(_set(names)) != len(names):
                raise CdbError(f"{where}: type {type_str!r} needs distinct names, as in \"{code}:A,B\"")
        elif code == "6":
            if not argument:
                raise CdbError(f"{where}: a reference column names its sheet, as in \"6:item\"")
            if refs is None:
                self._settle([(argument, where)])
            else:
                refs.append((argument, where))
        elif code == "9" and argument not in self.custom_types():
            raise CdbError(f"{where}: custom type {argument!r} is not declared in the document's customTypes{_near(argument, self.custom_types())}")

    def _settle(self, refs: list[tuple[str, str]] | None) -> None:
        """Verify reference targets now, or leave them for the end of `apply` while one is running."""
        for argument, where in refs or ():
            if self._deferred is not None:
                self._deferred.append((argument, where))
            elif argument not in self:
                names = [raw["name"] for raw in self.data["sheets"]]
                raise CdbError(f"{where}: refers to sheet {argument!r}, which does not exist{_near(argument, names)}")

    @staticmethod
    def _base_props(owner: str | None) -> dict[str, Any]:
        """The props a new sheet starts with: sub-sheets are hidden, and a properties sub-sheet says so."""
        props: dict[str, Any] = {"separatorTitles": []}
        if owner is not None:
            props["hide"] = True
            if owner == "17":
                props["isProps"] = True
        return props

    @staticmethod
    def _props_delta(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
        delta = {key: copy.deepcopy(value) for key, value in new.items() if old.get(key, _MISSING) != value}
        delta.update({key: {REMOVE_KEY: True} for key in old if key not in new})
        return delta

    def _build_sheets(self, name: str, specs: Any, props: Any, separators: Any, *, owner: str | None = None,
                      refs: list[tuple[str, str]]) -> list[dict[str, Any]]:
        """The data of a new sheet and, below it, the sub-sheets of its list and properties columns; nothing
        is added to the document."""
        where = f"sheet {name!r}"
        if not isinstance(specs, (list, tuple)):
            raise CdbError(f"{where}: 'columns' is a list of column definitions, not {_kind(specs)}")
        columns: list[dict[str, Any]] = []
        nested: list[dict[str, Any]] = []
        seen: set[str] = _set()
        for raw in specs:
            spec = _column_spec(raw, where)
            if spec["default"] is not _MISSING or spec["at"] is not None:
                raise CdbError(f"{where}: column {spec['name']!r}: 'default' and 'at' only apply when adding a column to an existing sheet")
            column_name = spec["name"]
            _check_name(column_name, "column")
            if column_name in seen:
                raise CdbError(f"{where}: column {column_name!r} is defined twice")
            seen.add(column_name)
            type_str = _norm_type(spec["type"], f"{name}.{column_name}")
            self._check_type(type_str, f"{name}.{column_name}", refs)
            columns.append(_make_column(column_name, type_str, spec["opt"], spec["display"], spec["kind"]))
            code = _code(type_str)
            sub = spec["sub"]
            if code in _SUB_CODES:
                sub = {} if sub is None else sub
                if not isinstance(sub, dict) or _set(sub) - {"columns", "props"}:
                    raise CdbError(f"{where}: column {column_name!r}: 'sub' is {{\"columns\": [...], \"props\": {{...}}}}")
                nested.extend(self._build_sheets(f"{name}@{column_name}", sub.get("columns", ()), sub.get("props"), None,
                                                 owner=code, refs=refs))
            elif sub is not None:
                raise CdbError(f"{where}: column {column_name!r}: 'sub' only applies to list (8) and properties (17) columns")
        base = self._base_props(owner)
        if props is not None:
            if not isinstance(props, dict):
                raise CdbError(f"{where}: props is an object, not {_kind(props)}")
            _merge_object(base, copy.deepcopy(props))
        return [{"name": name, "columns": columns, "lines": [], "separators": list(separators or []), "props": base}, *nested]

    def add_sheet(self, name: str, columns: Any = (), *, props: dict[str, Any] | None = None,
                  separators: list[int] | None = None, lines: Any = (), conflict: str = "error") -> Sheet:
        """Add a sheet. `columns` are column definitions `{"name": ..., "type": "3", "opt": true}` (as
        `Sheet.add_column`, without `default`/`at`; a list or properties column carries its sub-sheet as
        `"sub": {"columns": [...]}`); `lines` are its initial lines, checked like `validate`; `props` and
        `separators` as in the file. The sheet goes last. A sheet that already exists with the same
        columns and props is returned as it is (`lines` are ignored); a different one raises `CdbError`, or
        with `conflict="keep"` stays and records a note. Nothing changes when anything is invalid."""
        if isinstance(name, str) and "@" in name:
            raise CdbError(f"{name!r}: a sub-sheet is created by the list or properties column that owns it")
        _check_name(name, "sheet")
        outer = self._deferred
        refs: list[tuple[str, str]] = []
        built = self._build_sheets(name, columns, props, None, refs=refs)
        if name in self:
            same = all(raw["name"] in self and [(c["name"], _column_signature(c)) for c in raw["columns"]]
                       == [(c["name"], _column_signature(c)) for c in self[raw["name"]].columns]
                       and raw["props"] == self[raw["name"]].data.get("props") for raw in built)
            if same:
                return self[name]
            message = f"sheet {name!r} already exists with other columns or props"
            if conflict == "keep":
                self._events.append(("note", message + "; the earlier definition stays"))
                return self[name]
            raise CdbError(message)
        taken = [raw["name"] for raw in built if raw["name"] in self]
        if taken:
            raise CdbError(f"{name!r}: sheet {taken[0]!r} already exists")
        size = len(self.data["sheets"])
        self.data["sheets"].extend(built)
        try:
            self._settle(refs)
            sheet = self[name]
            sheet.edit_props({})
            for line in lines:
                sheet.add(copy.deepcopy(line))
            if separators is not None:
                sheet.set_separators(list(separators))
            if outer is None:
                sheet._check_structure()
            problems: list[Problem] = []
            self._check_sheet(sheet, problems, {})
            problems = [p for p in problems if p.kind != "dangling-ref"]
            if problems:
                raise CdbError(f"sheet {name!r}: " + "; ".join(str(p) for p in problems[:3]))
        except Exception:
            del self.data["sheets"][size:]
            self._index.clear()
            raise
        return sheet

    def remove_sheet(self, name: str, *, force: bool = False, missing_ok: bool = False) -> bool:
        """Remove a sheet with its lines and sub-sheets. Refused (`CdbError`) while another sheet has a
        reference column (`6:name`) to it, unless `force`. An unknown sheet raises unless `missing_ok`
        (returns False); a sub-sheet is removed with `Sheet.remove_column` of its owning column."""
        if name not in self:
            if missing_ok:
                return False
            names = [raw["name"] for raw in self.data["sheets"]]
            raise CdbError(f"No sheet named {name!r}{_near(name, names)}")
        if "@" in name:
            raise CdbError(f"{name!r} is a sub-sheet; remove the list or properties column that owns it")
        owned = self._descendants(name)
        if not force:
            refs = self._references(owned, exclude=owned)
            if refs:
                raise CdbError(f"sheet {name!r} cannot be removed: referenced by {_show(refs)}; pass force=True to remove it anyway")
        self.data["sheets"][:] = [raw for raw in self.data["sheets"] if raw["name"] not in owned]
        self._index.clear()
        self._events.append(("sheet-removed", name))
        return True

    # -- patch documents --------------------------------------------------

    _SHEET_KEYS = {"create", "drop", "props", "columns", "remove", "modify", "edit", "add", "separators"}
    _SCHEMA_KEYS = {"create", "drop", "props", "columns", "separators"}

    def apply(self, patch: dict[str, Any], *, conflict: str = "error") -> None:
        """Apply a patch document, as produced by `diff` or written by hand:

            {"item": {"add":    [{...line...}],
                      "modify": {"HealthFlask": {"name": "Bigger Flask",
                                                 "legacy": {"$remove": true}}},
                      "edit":   {"Rapier": [{"op": "set", "path": "strikeChain[1].power[0]", "value": 40},
                                            {"op": "unset", "path": "strikeChain[0].fxId"},
                                            {"op": "append", "path": "strikeChain", "value": {...}},
                                            {"op": "insert", "path": "strikeChain", "at": 1, "value": {...}},
                                            {"op": "remove", "path": "strikeChain[2]"},
                                            {"op": "merge", "path": "affixes", "key": "affix", "value": [...]}]},
                      "remove": ["Junk"],
                      "columns": [{"op": "add", "name": "rarity", "type": "3", "default": 1},
                                  {"op": "rename", "name": "old", "to": "new"}],
                      "props": {"displayColumn": "name"}},
             "newSheet": {"create": {"columns": [{"name": "id", "type": "0", "opt": false}]},
                          "add": [{"id": "A"}]},
             "oldSheet": {"drop": true}}

        Order: sheets are created, then each sheet's `columns` and `props` are applied, then its
        `remove`, `modify`, `edit`, `add` and `separators`, and finally sheets are dropped. `add` replaces
        a line with the same key; `modify` replaces only the listed fields (a value of
        `{"$remove": true}` deletes the field instead); `edit` runs path
        operations (see `Sheet.edit`) so nested lists are changed in place,
        not replaced. Column operations are `add`, `remove`, `rename`, `retype` and `move` (see
        `Sheet.add_column` and the other `Sheet` methods); `create` takes `columns` and `props`,
        `drop` is `true` or `{"force": true}`. Sheets, keys and paths that do not exist raise `CdbError`
        naming the culprit. The whole patch is all-or-nothing: on any error
        the document is left as it was. `conflict="keep"` keeps an existing column or sheet whose
        definition differs from an added one (and records a note) instead of raising."""
        if not isinstance(patch, dict):
            raise CdbError(f"A patch document is an object keyed by sheet name, not {_kind(patch)}")
        schema = False
        for sheet_name, operations in patch.items():
            if not isinstance(operations, dict):
                raise CdbError(f"Patch for {sheet_name!r} must be an object, not {_kind(operations)}")
            unknown = _set(operations) - self._SHEET_KEYS
            if unknown:
                raise CdbError(f"Patch for {sheet_name!r} has unknown operations {sorted(unknown)}")
            if "create" in operations:
                if "@" in sheet_name:
                    raise CdbError(f"{sheet_name!r}: a sub-sheet is created by the list or properties column that owns it")
                if not isinstance(operations["create"], dict) or _set(operations["create"]) - {"columns", "props"}:
                    raise CdbError(f"{sheet_name!r}: create is {{\"columns\": [...], \"props\": {{...}}}}")
            elif sheet_name not in self:
                near = _near(sheet_name, [s["name"] for s in self.data["sheets"]])
                raise CdbError(f"Patch names unknown sheet {sheet_name!r}{near}; a new sheet needs 'create'")
            if "drop" in operations:
                drop = operations["drop"]
                if _set(operations) != {"drop"}:
                    raise CdbError(f"{sheet_name!r}: drop cannot be combined with other operations")
                if not (drop is True or (isinstance(drop, dict) and _set(drop) <= {"force"})):
                    raise CdbError(f"{sheet_name!r}: drop is true or {{\"force\": true}}, not {drop!r}")
            if "columns" in operations and not isinstance(operations["columns"], list):
                raise CdbError(f"{sheet_name!r}: columns is a list of column operations, not {_kind(operations['columns'])}")
            edits = operations.get("edit")
            schema = schema or bool(_set(operations) & self._SCHEMA_KEYS) or (
                isinstance(edits, dict) and any(isinstance(op, dict) and op.get("create")
                                                for steps in edits.values() if isinstance(steps, list) for op in steps))
        everything = copy.deepcopy(self.data["sheets"]) if schema else None
        backup = {} if schema else {name: copy.deepcopy(self[name].data) for name in patch}
        cloned, mark = dict(self._cloned), len(self._events)
        self._deferred = []
        try:
            for name, operations in patch.items():
                if "create" in operations:
                    spec = operations["create"]
                    self.add_sheet(name, spec.get("columns", ()), props=spec.get("props"), conflict=conflict)
            for name, operations in patch.items():
                if "drop" in operations:
                    continue
                for number, step in enumerate(operations.get("columns", ())):
                    try:
                        self[name]._column_op(step, conflict)
                    except CdbError as error:
                        raise CdbError(f"{name}: columns #{number} {step!r}: {error}") from None
                if "props" in operations:
                    self[name].edit_props(operations["props"])
            for name, operations in patch.items():
                if "drop" in operations:
                    continue
                self._apply_sheet(self[name], operations)
                if "separators" in operations:
                    self[name].set_separators(operations["separators"])
            drops = {name: operations["drop"] for name, operations in patch.items() if "drop" in operations}
            going = _set().union(*(self._descendants(name) for name in drops))
            for name, drop in drops.items():
                if drop is not True and drop.get("force"):
                    continue
                refs = self._references(self._descendants(name), exclude=going)
                if refs:
                    raise CdbError(f"sheet {name!r} cannot be removed: referenced by {_show(refs)}; pass force=True to remove it anyway")
            for name in drops:
                self.remove_sheet(name, force=True)
            deferred, self._deferred = self._deferred, None
            self._settle(deferred)
            for name, operations in patch.items():
                if name in self and _set(operations) & {"create", "props", "separators"}:
                    self[name]._check_structure()
        except Exception:
            if everything is not None:
                self.data["sheets"][:] = everything
                self._index.clear()
            for name, saved in backup.items():
                data = self[name].data
                data.clear()
                data.update(saved)
            self._cloned = cloned
            del self._events[mark:]
            raise
        finally:
            self._deferred = None

    @staticmethod
    def _apply_sheet(sheet: Sheet, operations: dict[str, Any]) -> None:
        name = sheet.name
        for key_value in operations.get("remove", ()):
            try:
                sheet.remove(key_value)
            except KeyError:
                raise CdbError(f"{name}: cannot remove unknown line {key_value!r}") from None
        for key_value, changes in operations.get("modify", {}).items():
            try:
                sheet.modify(key_value, copy.deepcopy(changes))
            except KeyError:
                raise CdbError(f"{name}: cannot modify unknown line {key_value!r}") from None
        for key_value, steps in operations.get("edit", {}).items():
            try:
                sheet.find(key_value)
            except KeyError:
                raise CdbError(f"{name}: cannot edit unknown line {key_value!r}") from None
            sheet.edit(key_value, steps)
        for line in operations.get("add", ()):
            sheet.add(copy.deepcopy(line), replace=True)

    def diff(self, modified: "CastleDB") -> dict[str, Any]:
        """The patch that turns this document into `modified`. Applying it to a copy of `self`
        reproduces the changed, added and removed lines and the changed structure.

        Lines are compared in sheets with an id column (and in sheets `modified` adds): added lines are
        `add`, removed ones `remove`; fields that disappeared become `{"$remove": true}`; changes
        inside nested objects and lists of objects (`strikeChain`, `props`...) become path `edit` operations
        (set/unset/append/insert/remove) instead of replacing the whole field, so patches from different
        mods touching different strikes compose.

        Structure changes become `create`/`drop` (sheets), `columns` (add, remove, rename, retype, move),
        `props` and `separators`. A column that disappeared while another of the same definition
        appeared and every line holds the same values under the new name is a `rename`; a changed type
        is a `retype` that converts losslessly where it can and otherwise discards the old values (the
        lines' new values then come as `modify`). Sheets are added at the end, in order; the order of
        existing sheets and of lines is not part of the patch."""
        work = CastleDB(copy.deepcopy(self.data))
        work._deferred = []
        patch: dict[str, dict[str, Any]] = {}
        order = ("create", "drop", "props", "columns", "remove", "modify", "edit", "add", "separators")
        b_names = [raw["name"] for raw in modified.data["sheets"]]
        new_tops = [name for name in b_names if "@" not in name and name not in self]
        for name in new_tops:
            spec: dict[str, Any] = {"columns": [modified._spec_of(name, column) for column in modified[name].columns]}
            delta = self._props_delta(self._base_props(None), modified[name].data.get("props", {}))
            if delta:
                spec["props"] = delta
            patch.setdefault(name, {})["create"] = spec
            work.add_sheet(name, spec["columns"], props=spec.get("props"))
        by_depth = sorted((name for name in b_names if name in work), key=lambda name: name.count("@"))
        for name in by_depth:
            steps = work._diff_columns(name, modified)
            if steps:
                patch.setdefault(name, {})["columns"] = steps
        for name in by_depth:
            delta = self._props_delta(work[name].data.get("props", {}), modified[name].data.get("props", {}))
            if delta:
                patch.setdefault(name, {})["props"] = delta
                work[name].edit_props(delta)
        for new_sheet in modified:
            if new_sheet.name not in work:
                continue
            old_sheet = work[new_sheet.name]
            key = new_sheet.key
            operations: dict[str, Any] = {}
            if key is None:
                if new_sheet.name in new_tops and new_sheet.lines:
                    operations["add"] = copy.deepcopy(new_sheet.lines)
            else:
                old = {line.get(key): line for line in old_sheet.lines}
                new = {line.get(key): line for line in new_sheet.lines}
                added = [line for k, line in new.items() if k not in old]
                removed = [k for k in old if k not in new]
                changed: dict[Any, Any] = {}
                edits: dict[Any, Any] = {}
                for k, line in new.items():
                    if k in old and line != old[k]:
                        fields, steps = _diff_line(old[k], line)
                        if fields:
                            changed[k] = fields
                        if steps:
                            edits[k] = steps
                if added:
                    operations["add"] = copy.deepcopy(added)
                if changed:
                    operations["modify"] = changed
                if edits:
                    operations["edit"] = edits
                if removed:
                    operations["remove"] = removed
            if operations:
                patch.setdefault(new_sheet.name, {}).update(operations)
                self._apply_sheet(old_sheet, operations)
        for new_sheet in modified:
            if new_sheet.name in work and work[new_sheet.name].data.get("separators") != new_sheet.data.get("separators"):
                patch.setdefault(new_sheet.name, {})["separators"] = list(new_sheet.data.get("separators") or [])
        for name in (name for name in (raw["name"] for raw in self.data["sheets"]) if "@" not in name and name not in modified):
            owned = self._descendants(name)
            force = bool(modified._references(owned, exclude=owned))
            patch[name] = {"drop": {"force": True} if force else True}
        return {name: {key: sections[key] for key in order if key in sections} for name, sections in patch.items()}

    def _spec_of(self, sheet_name: str, column: dict[str, Any]) -> dict[str, Any]:
        """The column definition of a patch document for `column`, with its sub-sheet when it owns one."""
        spec: dict[str, Any] = {"name": column["name"], "type": column["typeStr"], "opt": bool(column.get("opt"))}
        for attr in ("display", "kind"):
            if attr in column:
                spec[attr] = copy.deepcopy(column[attr])
        code = _code(column["typeStr"])
        sub_name = f"{sheet_name}@{column['name']}"
        if code in _SUB_CODES and sub_name in self:
            sub = self[sub_name]
            definition: dict[str, Any] = {"columns": [self._spec_of(sub_name, c) for c in sub.columns]}
            delta = self._props_delta(self._base_props(code), sub.data.get("props", {}))
            if delta:
                definition["props"] = delta
            if definition["columns"] or delta:
                spec["sub"] = definition
        return spec

    def _paired_rows(self, name: str, modified: "CastleDB") -> list[tuple[dict[str, Any], dict[str, Any]]] | None:
        """Lines of sheet `name` here and in `modified` that are the same line (by key, else by position),
        or None when they cannot be matched."""
        mine, theirs = self._rows(name), modified._rows(name)
        key = self[name].key if "@" not in name else None
        if key is not None:
            by_key = {row.get(key): row for row in theirs}
            pairs = [(row, by_key[row.get(key)]) for row in mine if row.get(key) in by_key]
            if len(pairs) == len(mine) == len(theirs):
                return pairs
        return list(zip(mine, theirs)) if len(mine) == len(theirs) else None

    def _diff_columns(self, name: str, modified: "CastleDB") -> list[dict[str, Any]]:
        """Column operations turning this document's sheet `name` into `modified`'s, applied here as they
        are produced."""
        sheet, target = self[name], modified[name]
        mine = {column["name"]: column for column in sheet.columns}
        theirs = {column["name"]: column for column in target.columns}
        steps: list[dict[str, Any]] = []
        removed = [n for n in mine if n not in theirs]
        added = [n for n in theirs if n not in mine]
        retyped = []
        for n in [n for n in mine if n in theirs]:
            if _column_signature(mine[n]) == _column_signature(theirs[n]):
                continue
            if mine[n]["typeStr"] != theirs[n]["typeStr"] and (_code(mine[n]["typeStr"]) in _SUB_CODES
                                                              or _code(theirs[n]["typeStr"]) in _SUB_CODES):
                removed.append(n)
                added.append(n)
            else:
                retyped.append(n)
        renamed: list[tuple[str, str]] = []
        if removed and added:
            pairs = self._paired_rows(name, modified)
            for old in [n for n in removed if n not in theirs]:
                for new in [n for n in added if n not in mine and n not in (b for _, b in renamed)]:
                    if (_column_signature(mine[old]) != _column_signature(theirs[new])
                            or _code(mine[old]["typeStr"]) in _SUB_CODES or pairs is None):
                        continue
                    if all(a.get(old, _MISSING) == b.get(new, _MISSING) for a, b in pairs) \
                            and (not pairs or any(old in a for a, _ in pairs)):
                        renamed.append((old, new))
                        break
        gone = {old for old, _ in renamed}
        for n in removed:
            if n in gone:
                continue
            step: dict[str, Any] = {"op": "remove", "name": n}
            try:
                sheet.remove_column(n)
            except CdbError:
                sheet.remove_column(n, force=True)
                step["force"] = True
            steps.append(step)
        for old, new in renamed:
            sheet.rename_column(old, new)
            steps.append({"op": "rename", "name": old, "to": new})
        for n in retyped:
            before, after = mine[n], theirs[n]
            step = {"op": "retype", "name": n}
            if before["typeStr"] != after["typeStr"]:
                step["type"] = after["typeStr"]
            if bool(before.get("opt")) != bool(after.get("opt")):
                step["opt"] = bool(after.get("opt"))
            for attr in ("display", "kind"):
                if before.get(attr, _MISSING) != after.get(attr, _MISSING):
                    step[attr] = after[attr] if attr in after else {REMOVE_KEY: True}
            arguments = {key: value for key, value in step.items() if key not in ("op", "name")}
            try:
                sheet.retype_column(n, **arguments)
            except CdbError:
                step["convert"] = "drop"
                sheet.retype_column(n, **{**arguments, "convert": "drop"})
            steps.append(step)
        wanted = list(theirs)
        renamed_to = {new for _, new in renamed}
        for n in [n for n in wanted if n in added and n not in renamed_to]:
            position = wanted.index(n)
            spec = modified._spec_of(name, theirs[n])
            if position < len(sheet.columns):
                spec["at"] = position
            step = {"op": "add", **spec}
            sheet._column_op(step, "error")
            steps.append(step)
        current = [column["name"] for column in sheet.columns]
        for position, n in enumerate(wanted):
            if current[position] != n:
                sheet.move_column(n, position)
                current.remove(n)
                current.insert(position, n)
                steps.append({"op": "move", "name": n, "at": position})
        return steps

    # -- custom types -------------------------------------------------------

    def custom_types(self) -> dict[str, CustomType]:
        """The document's `customTypes`, by name."""
        found: dict[str, CustomType] = {}
        for raw in self.data.get("customTypes") or ():
            if isinstance(raw, dict) and isinstance(raw.get("name"), str):
                found[raw["name"]] = CustomType(raw["name"], {
                    case["name"]: [a for a in case.get("args") or () if isinstance(a, dict)]
                    for case in raw.get("cases") or () if isinstance(case, dict) and isinstance(case.get("name"), str)})
        return found

    def custom_type(self, name: str) -> CustomType | None:
        return self.custom_types().get(name)

    def coerce(self, type_str: str, value: Any) -> Any:
        """`value` converted to what a column of `type_str` stores (enum constructor name -> index, flag
        names -> mask, tuple -> custom-type list) and checked for enum, flags and custom types;
        `CdbError` with the precise reason when it is wrong. Other types come back unchanged."""
        column = {"name": "value", "typeStr": type_str}
        carrier = Sheet({"name": "<value>", "columns": [column], "lines": []}, self)
        return carrier._coerce(column, value, None, "value")

    # -- validation ---------------------------------------------------------

    def validate(self) -> list[Problem]:
        """Check the document and return what is wrong with it as `Problem`s
        (never raises for bad data). Looks for: lines with columns their sheet
        does not have, missing or duplicate unique ids, references (`6:sheet`)
        to lines that do not exist, and values of the wrong type for their
        column. Sub-sheets (`sheet@column`) are checked through the lines that
        hold them. A clean document returns `[]`."""
        problems: list[Problem] = []
        key_sets: dict[str, set[Any] | None] = {}
        for sheet in self.sheets:
            if "@" in sheet.name:
                continue
            self._check_sheet(sheet, problems, key_sets)
        return problems

    def new_problems(self, baseline: "set[Problem] | frozenset[Problem]") -> list[Problem]:
        """`validate()` minus `baseline` (the problems of the unpatched data). A line made by
        `Sheet.clone` repeats whatever its source's baseline problems are (stale columns the
        game itself ships with); those are not new."""
        found = []
        for problem in self.validate():
            if problem in baseline or self._inherited(problem, baseline):
                continue
            found.append(problem)
        return found

    def _inherited(self, problem: Problem, baseline: "set[Problem] | frozenset[Problem]") -> bool:
        key, seen = problem.key, _set()
        while (problem.sheet, key) in self._cloned and (problem.sheet, key) not in seen:
            seen.add((problem.sheet, key))
            key = self._cloned[(problem.sheet, key)]
            if replace(problem, key=key) in baseline:
                return True
        return False

    def _ref_keys(self, name: str, cache: dict[str, set[Any] | None]) -> set[Any] | None:
        """The keys a `6:name` reference may use, or None when unknowable."""
        if name in cache:
            return cache[name]
        cache[name] = None
        if name not in self:
            return None
        sheet = self[name]
        if "@" not in name:
            key = sheet.key
            cache[name] = None if key is None else {line.get(key) for line in sheet.lines}
            return cache[name]
        # A sub-sheet's lines live inside its parent's lines: gather its id column from there.
        key = next((c["name"] for c in sheet.columns if c.get("typeStr") == "0"), None)
        if key is None:
            return None
        found: set[Any] = _set()
        parts = name.split("@")
        if parts[0] not in self:
            return None
        containers: list[Any] = list(self[parts[0]].lines)
        for part in parts[1:]:
            nested: list[Any] = []
            for container in containers:
                value = container.get(part) if isinstance(container, dict) else None
                if isinstance(value, list):
                    nested.extend(value)
                elif isinstance(value, dict):
                    nested.append(value)
            containers = nested
        for item in containers:
            if isinstance(item, dict) and key in item:
                found.add(item[key])
        cache[name] = found
        return found

    def _check_sheet(self, sheet: "Sheet", problems: list[Problem], cache: dict[str, set[Any] | None]) -> None:
        unique = next((c["name"] for c in sheet.columns if c.get("typeStr") == "0"), None)
        seen: dict[Any, int] = {}
        for index, line in enumerate(sheet.lines):
            if not isinstance(line, dict):
                problems.append(Problem("bad-line", sheet.name, None, f"lines[{index}]", f"line is {_kind(line)}, not an object"))
                continue
            key_value = line.get(unique) if unique else line.get(sheet.key) if sheet.key else None
            label = key_value if key_value not in (None, "") else f"#{index}"
            if unique is not None:
                if not isinstance(key_value, str) or key_value == "":
                    problems.append(Problem("missing-key", sheet.name, label, unique, f"line has no {unique!r} (its unique id)"))
                elif key_value in seen:
                    problems.append(Problem("duplicate-key", sheet.name, key_value, unique,
                                            f"{unique}={key_value!r} is used by lines {seen[key_value]} and {index}"))
                else:
                    seen[key_value] = index
            self._check_object(sheet, line, label, sheet.name, "", problems, cache)

    def _check_object(self, sheet: "Sheet", obj: dict[str, Any], label: Any, top: str, path: str,
                      problems: list[Problem], cache: dict[str, set[Any] | None]) -> None:
        columns = {column["name"]: column for column in sheet.columns}
        implicit = sheet._implicit()
        for name, value in obj.items():
            here = f"{path}.{name}" if path else name
            column = columns.get(name)
            if column is None:
                if name not in implicit:
                    problems.append(Problem("unknown-column", top, label, here,
                                            f"column {name!r} does not exist in sheet {sheet.name!r}; columns: {_show(columns)}"))
                continue
            self._check_value(sheet, column, value, label, top, here, problems, cache)

    def _check_value(self, sheet: "Sheet", column: dict[str, Any], value: Any, label: Any, top: str, path: str,
                     problems: list[Problem], cache: dict[str, set[Any] | None]) -> None:
        type_str = str(column.get("typeStr", ""))
        code, _, argument = type_str.partition(":")
        if value is None:
            if not column.get("opt", False) and code in ("0", "2", "3", "4", "8", "17"):
                problems.append(Problem("wrong-type", top, label, path, f"null in a non-optional {type_str} column"))
            return
        if code == "5":
            values = argument.split(",") if argument else []
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < len(values):
                problems.append(Problem("wrong-type", top, label, path,
                                        f"{value!r} is not a valid enum index (0..{len(values) - 1}: {', '.join(values)})"))
            return
        if code == "9":
            self._check_custom(sheet, argument, value, label, top, path, problems, cache)
            return
        if code == "14":
            self._check_tilepos(value, label, top, path, problems)
            return
        if code == "18":
            if not (isinstance(value, dict) and all(isinstance(value.get(axis), (int, float)) and not isinstance(value.get(axis), bool)
                                                    for axis in ("x", "y"))):
                problems.append(Problem("wrong-type", top, label, path,
                                        f"{value!r} is {_kind(value)}; column type {type_str} expects an object with numeric x and y"))
            return
        if code not in _TYPE_NAMES:
            _note(f"column type {type_str!r} is not known to heaps.cdb; its values are passed through unchecked")
            return
        expected = _PRIMITIVE_TYPES.get(code)
        if expected is not None:
            kinds, description = expected
            ok = isinstance(value, kinds)
            if code == "3" and isinstance(value, float):
                ok = value.is_integer()
            if code in ("3", "4", "10", "11") and isinstance(value, bool):
                ok = False
            if not ok:
                problems.append(Problem("wrong-type", top, label, path, f"{value!r} is {_kind(value)}; column type {type_str} expects {description}"))
                return
            if code == "10" and argument and value >> len(argument.split(",")):
                names = argument.split(",")
                problems.append(Problem("wrong-type", top, label, path,
                                        f"{value!r} sets flag bits beyond the {len(names)} this column has ({', '.join(names)})"))
                return
        if code == "6" and value != "" and argument:
            keys = self._ref_keys(argument, cache)
            if keys is not None and value not in keys:
                near = difflib.get_close_matches(str(value), [str(k) for k in keys], n=3)
                hint = f"; did you mean {', '.join(repr(n) for n in near)}?" if near else ""
                problems.append(Problem("dangling-ref", top, label, path, f"{value!r} refers to a line of {argument!r} that does not exist{hint}",
                                        target=(argument, value)))
        elif code in ("8", "17"):
            sub_name = f"{sheet.name}@{column['name']}"
            if sub_name not in self:
                return
            sub = self[sub_name]
            items = value if code == "8" else [value]
            for position, item in enumerate(items):
                where = f"{path}[{position}]" if code == "8" else path
                if isinstance(item, dict):
                    self._check_object(sub, item, label, top, where, problems, cache)
                else:
                    problems.append(Problem("wrong-type", top, label, where, f"{item!r} is {_kind(item)}; expected an object"))

    def _check_tilepos(self, value: Any, label: Any, top: str, path: str, problems: list[Problem]) -> None:
        if not isinstance(value, dict):
            problems.append(Problem("wrong-type", top, label, path, f"{value!r} is {_kind(value)}; a tile position is an object with file, size, x, y"))
            return
        for name in _TILEPOS_REQUIRED:
            if name not in value:
                problems.append(Problem("wrong-type", top, label, path, f"tile position has no {name!r}"))
        for name, item in value.items():
            kind = _TILEPOS_KEYS.get(name)
            if kind is None:
                problems.append(Problem("wrong-type", top, label, f"{path}.{name}", f"tile position has no field {name!r}; fields: {_show(_TILEPOS_KEYS)}"))
            elif isinstance(item, bool) or not isinstance(item, kind):
                problems.append(Problem("wrong-type", top, label, f"{path}.{name}", f"{item!r} is {_kind(item)}; tile position {name!r} expects {'a string' if kind is str else 'an integer'}"))

    def _check_custom(self, sheet: "Sheet", name: str, value: Any, label: Any, top: str, path: str,
                      problems: list[Problem], cache: dict[str, set[Any] | None]) -> None:
        """Check a value of a `9:<name>` column: a constructor name, or `["Name", arg, ...]` whose arguments
        are checked against that constructor's declared argument types. An undeclared type is passed through."""
        ctype = self.custom_type(name)
        if ctype is None:
            _note(f"custom type {name!r} is not declared in the document's customTypes; its values are passed through unchecked")
            return

        def bad(message: str, where: str = path) -> None:
            problems.append(Problem("wrong-type", top, label, where, message))

        constructors = f"constructors: {_show(ctype.signature(case) for case in ctype.cases)}"
        if isinstance(value, str):
            case, given = value, []
        elif isinstance(value, (list, tuple)) and value and isinstance(value[0], str):
            case, given = value[0], list(value[1:])
        elif isinstance(value, (list, tuple)) and value and isinstance(value[0], int) and not isinstance(value[0], bool) \
                and 0 <= value[0] < len(ctype.cases):
            case, given = list(ctype.cases)[value[0]], list(value[1:])      # older files store the constructor index
        else:
            bad(f"{value!r} is {_kind(value)}; custom type {name!r} expects a constructor name or [name, args...]; {constructors}")
            return
        if case not in ctype.cases:
            bad(f"{case!r} is not a constructor of custom type {name!r}{_near(case, ctype.cases)}; {constructors}")
            return
        specs = ctype.cases[case]
        if len(given) > len(specs):
            bad(f"constructor {ctype.signature(case)} takes {len(specs)} argument(s) but {len(given)} were given")
            return
        for position, spec in enumerate(specs):
            here = f"{path}[{position + 1}]"
            argument = given[position] if position < len(given) else None
            if argument is None:
                if not spec.get("opt"):
                    bad(f"constructor {ctype.signature(case)} needs argument {position + 1} {spec.get('name')!r} "
                        f"(type {spec.get('typeStr')}); got {'nothing' if position >= len(given) else 'null'}", here)
                continue
            self._check_value(sheet, spec, argument, label, top, here, problems, cache)

    def __repr__(self) -> str:
        return f"<CastleDB sheets={len(self.data['sheets'])}>"


# ---------------------------------------------------------------------------
# Runtime patching (inside a running game)
# ---------------------------------------------------------------------------

DEFAULT_TARGET = "data.cdb"

_patches: dict[str, list[tuple[int, int, Callable[[CastleDB], Any], Any]]] = {}
_sequence = 0
_generation = 0
_cache: dict[str, tuple[int, int, bytes]] = {}


def _fingerprints(db: CastleDB) -> dict[str, dict[Any, str]]:
    """Per top-level sheet with an id column: key -> serialised line. Cheap
    enough to take once per patch (about one `dumps`) and diffed to learn
    which lines a patch touched."""
    prints: dict[str, dict[Any, str]] = {}
    for raw in db.data["sheets"]:
        if "@" in raw["name"]:
            continue
        sheet = Sheet(raw, db)
        key = sheet.key
        if key is not None:
            prints[raw["name"]] = {line.get(key): json.dumps(line, sort_keys=True) for line in raw["lines"]
                                   if isinstance(line, dict) and isinstance(line.get(key), (str, int))}
    return prints


def _changed_paths(old: Any, new: Any, prefix: tuple = ()) -> set[tuple]:
    """Paths (tuples of field names and list indexes) of the leaves that differ between two JSON values.
    A list that grew or shrank reports its extra indexes, so appending does not touch the others."""
    if isinstance(old, dict) and isinstance(new, dict):
        found: set[tuple] = _set()
        for name in old.keys() | new.keys():
            if name not in old or name not in new:
                found.add(prefix + (name,))
            else:
                found |= _changed_paths(old[name], new[name], prefix + (name,))
        return found
    if isinstance(old, list) and isinstance(new, list):
        found = _set()
        for index in range(max(len(old), len(new))):
            if index >= len(old) or index >= len(new):
                found.add(prefix + (index,))
            else:
                found |= _changed_paths(old[index], new[index], prefix + (index,))
        return found
    return _set() if old == new and type(old) is type(new) else {prefix}


def _format_path(path: tuple) -> str:
    """`("strikeChain", 0, "power")` -> `strikeChain[0].power`."""
    text = ""
    for part in path:
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else str(part))
    return text


def _changed_lines(before: dict[str, dict[Any, str]], after: dict[str, dict[Any, str]]) -> tuple[dict, set]:
    """({(sheet, key): changed paths} for changed-or-added lines - a whole new line is the empty path,
    which overlaps everything - and the removed (sheet, key) pairs)."""
    changed: dict[tuple[str, Any], set[tuple]] = {}
    removed: set[tuple[str, Any]] = _set()
    for name, lines in after.items():
        old = before.get(name, {})
        for key, text in lines.items():
            if key not in old:
                changed[(name, key)] = {()}
            elif old[key] != text:
                changed[(name, key)] = _changed_paths(json.loads(old[key]), json.loads(text)) or {()}
        removed.update((name, key) for key in old if key not in lines)
    for name, old in before.items():
        if name not in after:
            removed.update((name, key) for key in old)
    return changed, removed


def _overlap(earlier: Any, later: Any) -> tuple | None:
    """The path of a write in `later` that collides with one in `earlier` (equal, or one contains the other)."""
    for path in later:
        for other in earlier:
            size = min(len(path), len(other))
            if path[:size] == other[:size]:
                return path
    return None


def apply_patches(path: str, data: bytes) -> bytes:
    """The transform installed on each patched target: parse, run every
    registered patch in order, re-serialise. Returns `data` unchanged when
    nothing patches `path`. Also warns (never raises) about lines two mods
    both changed and about problems the patches introduced (`validate`)."""
    entries = _patches.get(path)
    if not entries:
        return data
    signature = (_generation, hash(data))
    cached = _cache.get(path)
    if cached is not None and cached[:2] == signature:
        return cached[2]
    db = CastleDB.loads(data)
    try:
        baseline = _set(db.validate())
        prints = _fingerprints(db)
    except Exception:
        _log.exception("CastleDB diagnostics unavailable for %s", path)
        baseline, prints = None, None
    touched: dict[tuple[str, Any], str] = {}
    removed_by: dict[tuple[str, Any], str] = {}
    written: dict[tuple[str, Any], list[tuple[str, set[tuple]]]] = {}   # line -> [(mod, paths it wrote)]
    removed_columns: dict[tuple[str, str], str] = {}                     # (sheet, column) -> mod that removed it
    warned: set[tuple] = _set()
    for _, _, patch, registration in tuple(entries):
        owner = getattr(getattr(registration, "owner", None), "id", "<unowned>")
        snapshot, cloned = db.dumps(), dict(db._cloned)
        db._events = []
        try:
            patch(db)
        except Exception as error:
            # Roll the half-applied patch back: a failed mod must not leave
            # the game's data in a state nobody intended.
            db.data = json.loads(snapshot)
            db._index.clear()
            db._cloned = cloned
            db._events = []
            _log.exception("CastleDB patch from mod %s failed on %s; skipped%s", owner, path, _removal_hint(removed_columns, error))
            continue
        events, db._events = db._events, []
        schema_columns: dict[str, set[str]] = {}
        for event in events:
            if event[0] == "note":
                _log.warning("CastleDB %s: mod %s: %s", path, owner, event[1])
            elif event[0] in ("filled", "removed", "renamed"):
                schema_columns.setdefault(event[1].split("@")[0], _set()).update(event[2:])
                if event[0] == "removed":
                    removed_columns[(event[1], event[2])] = owner
        if prints is None:
            continue
        try:
            after = _fingerprints(db)
            changed, removed = _changed_lines(prints, after)
            prints = after
            for event in events:
                if event[0] == "removed":
                    _warn_removed_column(path, event[1], event[2], owner, written)
            for ident in sorted(changed, key=repr):
                # A column added with a default, renamed or removed changes every line's value; that is the
                # schema change itself, not a competing write to the line.
                columns = schema_columns.get(ident[0], _set())
                paths = {p for p in changed[ident] if not (p and p[-1] in columns)}
                if not paths:
                    continue
                for earlier, earlier_paths in written.get(ident, ()):
                    where = _overlap(earlier_paths, paths) if earlier != owner else None
                    if where is not None and (ident, earlier, owner) not in warned:
                        warned.add((ident, earlier, owner))
                        _log.warning("CastleDB %s: mods %s and %s both change %s line %r%s; the later patch (%s) "
                                     "applies on top of the earlier one", path, earlier, owner, ident[0], ident[1],
                                     f" at {_format_path(where)}" if where else "", owner)
                written.setdefault(ident, []).append((owner, paths))
                touched[ident] = owner
            for ident in removed:
                removed_by[ident] = owner
                touched.pop(ident, None)
                written.pop(ident, None)
        except Exception:
            _log.exception("CastleDB overlap check failed on %s", path)
            prints = None
    if baseline is not None:
        _report_problems(path, db, baseline, touched, removed_by, removed_columns)
    result = db.dumps().encode("utf-8")
    _cache[path] = (*signature, result)
    return result


def _removal_hint(removed_columns: dict[tuple[str, str], str], error: Exception) -> str:
    """` (column 'x' of sheet 'y' was removed by mod z)` for each removed column the error message names."""
    text = str(error)
    found = [f"column {column!r} of sheet {sheet!r} was removed by mod {owner}" for (sheet, column), owner in removed_columns.items()
             if repr(column) in text and sheet.split("@")[0] in text]
    return f" ({'; '.join(found)})" if found else ""


def _warn_removed_column(path: str, sheet: str, column: str, owner: str, written: dict) -> None:
    """Warn once per earlier mod whose writes to lines of `sheet` this removal of `column` throws away."""
    top = sheet.split("@")[0]
    writers: dict[str, int] = {}
    for ident, entries in written.items():
        if ident[0] != top:
            continue
        for earlier, paths in entries:
            if earlier != owner and any(p and p[-1] == column for p in paths):
                writers[earlier] = writers.get(earlier, 0) + 1
    for earlier, count in writers.items():
        _log.warning("CastleDB %s: mod %s removes column %r of sheet %r, which mod %s wrote on %d line(s); those values are lost",
                     path, owner, column, sheet, earlier, count)


def _report_problems(path: str, db: CastleDB, baseline: set[Problem], touched: dict, removed_by: dict,
                     removed_columns: dict[tuple[str, str], str] | None = None) -> None:
    """Log (as warnings) the problems the patches introduced. Problems already
    in the unpatched data are the game's own and not reported."""
    try:
        for problem in db.new_problems(baseline):
            owner = touched.get((problem.sheet, problem.key))
            note = ""
            if problem.target is not None and problem.target in removed_by:
                note = f" ({problem.target[0]} {problem.target[1]!r} was removed by mod {removed_by[problem.target]})"
            if problem.kind == "unknown-column" and removed_columns:
                column = re.sub(r"\[\d+\]", "", problem.path).rsplit(".", 1)[-1]
                for (sheet, name), remover in removed_columns.items():
                    if name == column and sheet.split("@")[0] == problem.sheet:
                        note += f" (column {name!r} of sheet {sheet!r} was removed by mod {remover})"
            _log.warning("CastleDB %s: %s", path, replace(problem, mod=owner, message=problem.message + note))
    except Exception:
        _log.exception("CastleDB validation failed on %s", path)


def patch(*, target: str = DEFAULT_TARGET, priority: int = 0):
    """Decorator: register `fn(db: CastleDB)` to run on `target` each time
    the game reads it. Returns the function unchanged. Use `register` when
    you need the `Registration` to cancel it later."""
    def decorator(fn: Callable[[CastleDB], Any]) -> Callable[[CastleDB], Any]:
        register(fn, target=target, priority=priority)
        return fn
    return decorator


def register(fn: Callable[[CastleDB], Any], *, target: str = DEFAULT_TARGET, priority: int = 0):
    """Like `patch`, returning a `Registration` (`.close()` removes it)."""
    global _sequence, _generation
    from modcore import Registration
    from modcore._lifecycle import _activate

    from . import invalidate_cache, transform

    _sequence += 1
    entry_id = _sequence

    def remove() -> None:
        global _generation
        remaining = [item for item in _patches.get(target, []) if item[1] != entry_id]
        if remaining:
            _patches[target] = remaining
        else:
            _patches.pop(target, None)
            _transforms.pop(target).close()
        _generation += 1
        invalidate_cache()

    registration = Registration(remove)
    entries = _patches.setdefault(target, [])
    if target not in _transforms:
        # Shared by every mod patching this file, so it must not belong to
        # whichever mod happened to patch first.
        with _activate(None):
            _transforms[target] = transform(target, apply_patches)
    index = next((i for i, item in enumerate(entries) if item[0] < priority), len(entries))
    entries.insert(index, (priority, entry_id, fn, registration))
    _generation += 1
    invalidate_cache()
    return registration


_transforms: dict[str, Any] = {}


def add(sheet: str, line: dict[str, Any], *, target: str = DEFAULT_TARGET, **options: Any):
    """Patch: add a line to `sheet` (see `Sheet.add` for `group`, `before`,
    `replace`)."""
    return register(lambda db: db[sheet].add(copy.deepcopy(line), **options), target=target)


def modify(sheet: str, key_value: Any, changes: dict[str, Any] | None = None, *,
           target: str = DEFAULT_TARGET, **fields: Any):
    """Patch: replace fields of an existing line."""
    return register(lambda db: db[sheet].modify(key_value, copy.deepcopy(changes or {}), **copy.deepcopy(fields)),
                    target=target)


def clone(sheet: str, source_key: Any, new_key: Any, changes: dict[str, Any] | None = None, *,
          target: str = DEFAULT_TARGET, **fields: Any):
    """Patch: copy a line under a new key (see `Sheet.clone`)."""
    return register(lambda db: db[sheet].clone(source_key, new_key, changes, **fields), target=target)


def set(sheet: str, key_value: Any, path: str, value: Any, *, create: bool = False, type: Any = None,
        target: str = DEFAULT_TARGET, priority: int = 0):
    """Patch: set one value inside a line by path (see `Sheet.set`), e.g.
    `cdb.set("weapon", "RapierBase", "strikeChain[2].power[0]", 40)`. The rest
    of the line, including the other strikes, is left alone. A column the sheet
    lacks is an error pointing at `add_column`; `create=True` (and optionally
    `type=`) adds it."""
    value = copy.deepcopy(value)
    return register(lambda db: db[sheet].set(key_value, path, copy.deepcopy(value), create=create, type=type),
                    target=target, priority=priority)


def unset(sheet: str, key_value: Any, path: str, *, missing_ok: bool = False, target: str = DEFAULT_TARGET,
          priority: int = 0):
    """Patch: delete one field inside a line by path (see `Sheet.remove_field`), so the game's
    default applies: `cdb.unset("weapon", "RapierBase", "strikeChain[1].fxId")`."""
    return register(lambda db: db[sheet].remove_field(key_value, path, missing_ok=missing_ok), target=target, priority=priority)


def append(sheet: str, key_value: Any, path: str, value: Any, *, target: str = DEFAULT_TARGET, priority: int = 0):
    """Patch: add an item at the end of a nested list (see `Sheet.append`), e.g. a strike:
    `cdb.append("weapon", "RapierBase", "strikeChain", {...})`."""
    value = copy.deepcopy(value)
    return register(lambda db: db[sheet].append(key_value, path, copy.deepcopy(value)), target=target, priority=priority)


def insert(sheet: str, key_value: Any, path: str, index: int, value: Any, *, target: str = DEFAULT_TARGET,
           priority: int = 0):
    """Patch: insert an item before position `index` of a nested list (see `Sheet.insert`)."""
    value = copy.deepcopy(value)
    return register(lambda db: db[sheet].insert(key_value, path, index, copy.deepcopy(value)), target=target, priority=priority)


def remove_at(sheet: str, key_value: Any, path: str, *, target: str = DEFAULT_TARGET, priority: int = 0):
    """Patch: remove the nested list item `path` ends in: `"strikeChain[1]"`, `"affixes[affix=X]"`."""
    return register(lambda db: db[sheet].remove_at(key_value, path), target=target, priority=priority)


def merge_list(sheet: str, key_value: Any, path: str, items: list[dict[str, Any]], *, key: str | None = None,
               target: str = DEFAULT_TARGET, priority: int = 0):
    """Patch: keyed merge into a nested list (see `Sheet.merge_list`)."""
    items = copy.deepcopy(items)
    return register(lambda db: db[sheet].merge_list(key_value, path, copy.deepcopy(items), key=key), target=target, priority=priority)


def edit(sheet: str, key_value: Any, operations: list[dict[str, Any]], *, target: str = DEFAULT_TARGET,
         priority: int = 0):
    """Patch: run a list of path operations on one line (see `Sheet.edit`) as one all-or-nothing step."""
    operations = copy.deepcopy(operations)
    return register(lambda db: db[sheet].edit(key_value, copy.deepcopy(operations)), target=target, priority=priority)


def remove(sheet: str, key_value: Any, *, target: str = DEFAULT_TARGET, priority: int = 0):
    """Patch: delete a line."""
    return register(lambda db: db[sheet].remove(key_value), target=target, priority=priority)


def add_column(sheet: str, name: str, type: Any, *, opt: bool = True, default: Any = _MISSING, at: int | None = None,
               sub: dict[str, Any] | None = None, target: str = DEFAULT_TARGET, priority: int = 0, **attributes: Any):
    """Patch: add a column to `sheet` (see `Sheet.add_column`): `cdb.add_column("weapon", "rarity", "3", default=1)`.
    The same definition added by two mods is added once; a different definition of an existing column is
    logged as a warning and the earlier one stays."""
    def fresh() -> Any:
        return default if default is _MISSING else copy.deepcopy(default)

    sub = copy.deepcopy(sub)
    return register(lambda db: db[sheet].add_column(name, type, opt=opt, default=fresh(), at=at,
                                                    sub=copy.deepcopy(sub), conflict="keep", **attributes),
                    target=target, priority=priority)


def remove_column(sheet: str, name: str, *, force: bool = False, missing_ok: bool = False,
                  target: str = DEFAULT_TARGET, priority: int = 0):
    """Patch: remove a column and its values (see `Sheet.remove_column`)."""
    return register(lambda db: db[sheet].remove_column(name, force=force, missing_ok=missing_ok), target=target, priority=priority)


def rename_column(sheet: str, name: str, new_name: str, *, target: str = DEFAULT_TARGET, priority: int = 0):
    """Patch: rename a column and its values (see `Sheet.rename_column`)."""
    return register(lambda db: db[sheet].rename_column(name, new_name), target=target, priority=priority)


def retype_column(sheet: str, name: str, type: Any = None, *, convert: Any = None, opt: bool | None = None,
                  target: str = DEFAULT_TARGET, priority: int = 0, **attributes: Any):
    """Patch: change a column's type with a conversion rule (see `Sheet.retype_column`)."""
    convert = copy.deepcopy(convert) if isinstance(convert, dict) else convert
    return register(lambda db: db[sheet].retype_column(name, type, convert=convert, opt=opt, **attributes),
                    target=target, priority=priority)


def add_sheet(name: str, columns: Any = (), *, props: dict[str, Any] | None = None, lines: Any = (),
              target: str = DEFAULT_TARGET, priority: int = 0):
    """Patch: add a sheet (see `CastleDB.add_sheet`). A sheet that exists with another definition is logged
    as a warning and the earlier one stays."""
    columns, props, lines = copy.deepcopy(columns), copy.deepcopy(props), copy.deepcopy(lines)
    return register(lambda db: db.add_sheet(name, copy.deepcopy(columns), props=copy.deepcopy(props),
                                            lines=copy.deepcopy(lines), conflict="keep"), target=target, priority=priority)


def remove_sheet(name: str, *, force: bool = False, missing_ok: bool = False, target: str = DEFAULT_TARGET,
                 priority: int = 0):
    """Patch: remove a sheet (see `CastleDB.remove_sheet`)."""
    return register(lambda db: db.remove_sheet(name, force=force, missing_ok=missing_ok), target=target, priority=priority)


def apply_file(path: str | Path, *, target: str = DEFAULT_TARGET, priority: int = 0):
    """Patch: apply a JSON patch document (see `CastleDB.apply`) read from
    disk when the game loads the data, so editing the file and reloading
    the mod picks up changes."""
    document = Path(path)
    return register(lambda db: db.apply(json.loads(document.read_text(encoding="utf-8")), conflict="keep"),
                    target=target, priority=priority)
