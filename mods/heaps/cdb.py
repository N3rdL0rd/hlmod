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
_PATH_TOKEN = re.compile(r"(?:(?P<dot>\.)?(?P<field>[A-Za-z_][\w-]*))|\[(?P<index>-?\d+)\]")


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
                           "use 'field', 'field.sub', 'list[0]', 'list[-1].field'")
        segments.append(("field", match["field"]) if match["field"] else ("index", int(match["index"])))
        position = match.end()
    if segments[0][0] != "field":
        raise CdbError(f"{context}: path {path!r} must start with a field name")
    return segments


@dataclass(frozen=True)
class Problem:
    """One thing `CastleDB.validate` found wrong. `str(problem)` is the human
    readable form. `key` is the top-level line's key and `path` locates the
    value inside it; `mod` is the mod that last changed that line, when known."""

    kind: str
    sheet: str
    key: Any
    path: str
    message: str
    mod: str | None = None
    target: tuple[str, Any] | None = None   # (sheet, key) a dangling reference pointed at

    def __str__(self) -> str:
        where = f"{self.sheet} {self.key!r}" if self.key is not None else self.sheet
        if self.path:
            where += f" at {self.path}"
        return f"{where}: {self.message}" + (f" (last changed by mod {self.mod})" if self.mod else "")


_PRIMITIVE_TYPES = {
    "0": (str, "a string"), "1": (str, "a string"), "13": (str, "a string"), "6": (str, "a key string"),
    "2": (bool, "true/false"), "3": (int, "an integer"), "4": ((int, float), "a number"),
    "10": (int, "an integer"), "11": (int, "an integer color"), "8": (list, "a list"), "17": (dict, "an object"),
}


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
        that field whole; nested sub-sheet lists are not merged)."""
        line = self.find(key_value)
        line.update(changes or {})
        line.update(fields)
        return line

    # -- path access ------------------------------------------------------

    def get(self, key_value: Any, path: str, default: Any = _MISSING) -> Any:
        """Read inside a line: `sheet.get("RapierBase", "strikeChain[2].power[0]")`.
        Paths use `.` for object fields and `[n]` (negative counts from the
        end) for list items. A path that does not exist raises `CdbError`
        naming the failing segment and what is there, unless `default` is given."""
        try:
            container, last, _ = self._descend(key_value, path)
            return self._read(container, last, key_value, path)
        except CdbError:
            if default is _MISSING:
                raise
            return default

    def set(self, key_value: Any, path: str, value: Any) -> dict[str, Any]:
        """Replace one value inside a line, leaving everything around it alone:
        `sheet.set("RapierBase", "strikeChain[2].power[0]", 40)`. The last
        segment may name a field the line does not have yet, as long as the
        sheet has such a column. Returns the line."""
        container, last, columns = self._descend(key_value, path)
        kind, where = last[0], last[1]
        if kind == "field":
            if not isinstance(container, dict):
                raise self._error(key_value, path, f"cannot set field {where!r}: the value before it is not an object")
            if where not in container and columns is not None:
                names = [column["name"] for column in columns]
                if where not in names and where not in self._implicit():
                    raise self._error(key_value, path, f"no column {where!r}; columns: {_show(names)}")
            container[where] = value
        else:
            self._index(container, where, key_value, path)[0][where] = value
        return self.find(key_value)

    def _implicit(self) -> set[str]:
        props = self.data.get("props", {})
        return {name for name, flag in (("group", "hasGroup"), ("index", "hasIndex")) if props.get(flag)}

    def _error(self, key_value: Any, path: str, message: str) -> CdbError:
        return CdbError(f"{self.name} {key_value!r}, path {path!r}: {message}")

    def _index(self, container: Any, index: int, key_value: Any, path: str) -> tuple[list, int]:
        if not isinstance(container, list):
            raise self._error(key_value, path, f"[{index}] needs a list, found {_kind(container)}")
        if not -len(container) <= index < len(container):
            valid = f"0..{len(container) - 1}" if container else "it is empty"
            raise self._error(key_value, path, f"index [{index}] is out of range ({len(container)} items; {valid})")
        return container, index

    def _read(self, container: Any, segment: tuple[str, Any], key_value: Any, path: str) -> Any:
        kind, where = segment
        if kind == "index":
            container, where = self._index(container, where, key_value, path)
            return container[where]
        if not isinstance(container, dict):
            raise self._error(key_value, path, f"cannot read field {where!r}: the value before it is {_kind(container)}, not an object")
        if where not in container:
            raise self._error(key_value, path, f"no field {where!r}; has: {_show(container)}")
        return container[where]

    def _descend(self, key_value: Any, path: str) -> tuple[Any, tuple[str, Any], list | None]:
        """Walk all but the last segment. Returns (container, last segment,
        the container's schema columns when known)."""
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
                container, where = self._index(current, where, key_value, path)
                current = container[where]
        return current, segments[-1], columns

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

    # -- patch documents --------------------------------------------------

    def apply(self, patch: dict[str, Any]) -> None:
        """Apply a patch document, as produced by `diff` or written by hand:

            {"item": {"add":    [{...line...}],
                      "modify": {"HealthFlask": {"name": "Bigger Flask"}},
                      "remove": ["Junk"]}}

        `add` replaces a line with the same key; `modify` replaces only the
        listed fields. Sheets and keys that do not exist raise `CdbError`
        naming the culprit, instead of silently doing nothing."""
        for sheet_name, operations in patch.items():
            if sheet_name not in self:
                raise CdbError(f"Patch names unknown sheet {sheet_name!r}")
            sheet = self[sheet_name]
            unknown = _set(operations) - {"add", "modify", "remove"}
            if unknown:
                raise CdbError(f"Patch for {sheet_name!r} has unknown operations {sorted(unknown)}")
            for key_value in operations.get("remove", ()):
                try:
                    sheet.remove(key_value)
                except KeyError:
                    raise CdbError(f"{sheet_name}: cannot remove unknown line {key_value!r}") from None
            for key_value, changes in operations.get("modify", {}).items():
                try:
                    sheet.modify(key_value, changes)
                except KeyError:
                    raise CdbError(f"{sheet_name}: cannot modify unknown line {key_value!r}") from None
            for line in operations.get("add", ()):
                sheet.add(copy.deepcopy(line), replace=True)

    def diff(self, modified: "CastleDB") -> dict[str, Any]:
        """The patch that turns this document into `modified` (sheets with
        an id column only; structural column changes are not representable
        and are ignored). Applying it to a copy of `self` reproduces the
        changed, added and removed lines."""
        patch: dict[str, Any] = {}
        for new_sheet in modified:
            if new_sheet.name not in self or new_sheet.key is None:
                continue
            old_sheet = self[new_sheet.name]
            key = new_sheet.key
            old = {line.get(key): line for line in old_sheet.lines}
            new = {line.get(key): line for line in new_sheet.lines}
            operations: dict[str, Any] = {}
            added = [line for k, line in new.items() if k not in old]
            removed = [k for k in old if k not in new]
            changed = {}
            for k, line in new.items():
                if k in old and line != old[k]:
                    fields = {name: value for name, value in line.items() if old[k].get(name) != value}
                    for name in old[k]:
                        if name not in line:
                            fields[name] = None
                    changed[k] = fields
            if added:
                operations["add"] = added
            if changed:
                operations["modify"] = changed
            if removed:
                operations["remove"] = removed
            if operations:
                patch[new_sheet.name] = operations
        return patch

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


def _changed_lines(before: dict[str, dict[Any, str]], after: dict[str, dict[Any, str]]) -> tuple[set, set]:
    """(changed-or-added (sheet, key) pairs, removed pairs)."""
    changed: set[tuple[str, Any]] = _set()
    removed: set[tuple[str, Any]] = _set()
    for name, lines in after.items():
        old = before.get(name, {})
        changed.update((name, key) for key, text in lines.items() if old.get(key) != text)
        removed.update((name, key) for key in old if key not in lines)
    for name, old in before.items():
        if name not in after:
            removed.update((name, key) for key in old)
    return changed, removed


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
    warned: set[tuple] = _set()
    for _, _, patch, registration in tuple(entries):
        owner = getattr(getattr(registration, "owner", None), "id", "<unowned>")
        snapshot, cloned = db.dumps(), dict(db._cloned)
        try:
            patch(db)
        except Exception:
            # Roll the half-applied patch back: a failed mod must not leave
            # the game's data in a state nobody intended.
            db.data = json.loads(snapshot)
            db._index.clear()
            db._cloned = cloned
            _log.exception("CastleDB patch from mod %s failed on %s; skipped", owner, path)
            continue
        if prints is None:
            continue
        try:
            after = _fingerprints(db)
            changed, removed = _changed_lines(prints, after)
            prints = after
            for ident in sorted(changed, key=repr):
                earlier = touched.get(ident)
                if earlier is not None and earlier != owner and (ident, earlier, owner) not in warned:
                    warned.add((ident, earlier, owner))
                    _log.warning("CastleDB %s: mods %s and %s both change %s line %r; the later patch (%s) "
                                 "applies on top of the earlier one", path, earlier, owner, ident[0], ident[1], owner)
                touched[ident] = owner
            for ident in removed:
                removed_by[ident] = owner
                touched.pop(ident, None)
        except Exception:
            _log.exception("CastleDB overlap check failed on %s", path)
            prints = None
    if baseline is not None:
        _report_problems(path, db, baseline, touched, removed_by)
    result = db.dumps().encode("utf-8")
    _cache[path] = (*signature, result)
    return result


def _report_problems(path: str, db: CastleDB, baseline: set[Problem], touched: dict, removed_by: dict) -> None:
    """Log (as warnings) the problems the patches introduced. Problems already
    in the unpatched data are the game's own and not reported."""
    try:
        for problem in db.new_problems(baseline):
            owner = touched.get((problem.sheet, problem.key))
            note = ""
            if problem.target is not None and problem.target in removed_by:
                note = f" ({problem.target[0]} {problem.target[1]!r} was removed by mod {removed_by[problem.target]})"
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


def set(sheet: str, key_value: Any, path: str, value: Any, *, target: str = DEFAULT_TARGET):
    """Patch: set one value inside a line by path (see `Sheet.set`), e.g.
    `cdb.set("weapon", "RapierBase", "strikeChain[2].power[0]", 40)`. The rest
    of the line, including the other strikes, is left alone."""
    value = copy.deepcopy(value)
    return register(lambda db: db[sheet].set(key_value, path, copy.deepcopy(value)), target=target)


def remove(sheet: str, key_value: Any, *, target: str = DEFAULT_TARGET):
    """Patch: delete a line."""
    return register(lambda db: db[sheet].remove(key_value), target=target)


def apply_file(path: str | Path, *, target: str = DEFAULT_TARGET):
    """Patch: apply a JSON patch document (see `CastleDB.apply`) read from
    disk when the game loads the data, so editing the file and reloading
    the mod picks up changes."""
    document = Path(path)
    return register(lambda db: db.apply(json.loads(document.read_text(encoding="utf-8"))), target=target)
