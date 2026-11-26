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
import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

_log = logging.getLogger("heaps.cdb")

_FALLBACK_KEYS = ("id", "item", "name", "room", "animId")


class CdbError(ValueError):
    """Malformed CastleDB data, or an edit that cannot apply."""


class Sheet:
    """One table. A thin live view onto the sheet's parsed JSON object."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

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
        return line

    def modify(self, key_value: Any, changes: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
        """Replace the given fields of an existing line (each value replaces
        that field whole; nested sub-sheet lists are not merged)."""
        line = self.find(key_value)
        line.update(changes or {})
        line.update(fields)
        return line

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
                self._index[name] = found = Sheet(sheet)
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
            unknown = set(operations) - {"add", "modify", "remove"}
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


def apply_patches(path: str, data: bytes) -> bytes:
    """The transform installed on each patched target: parse, run every
    registered patch in order, re-serialise. Returns `data` unchanged when
    nothing patches `path`."""
    entries = _patches.get(path)
    if not entries:
        return data
    signature = (_generation, hash(data))
    cached = _cache.get(path)
    if cached is not None and cached[:2] == signature:
        return cached[2]
    db = CastleDB.loads(data)
    for _, _, patch, registration in tuple(entries):
        owner = getattr(getattr(registration, "owner", None), "id", "<unowned>")
        snapshot = db.dumps()
        try:
            patch(db)
        except Exception:
            # Roll the half-applied patch back: a failed mod must not leave
            # the game's data in a state nobody intended.
            db.data = json.loads(snapshot)
            db._index.clear()
            _log.exception("CastleDB patch from mod %s failed on %s; skipped", owner, path)
    result = db.dumps().encode("utf-8")
    _cache[path] = (*signature, result)
    return result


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

    from . import transform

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


def remove(sheet: str, key_value: Any, *, target: str = DEFAULT_TARGET):
    """Patch: delete a line."""
    return register(lambda db: db[sheet].remove(key_value), target=target)


def apply_file(path: str | Path, *, target: str = DEFAULT_TARGET):
    """Patch: apply a JSON patch document (see `CastleDB.apply`) read from
    disk when the game loads the data, so editing the file and reloading
    the mod picks up changes."""
    document = Path(path)
    return register(lambda db: db.apply(json.loads(document.read_text(encoding="utf-8"))), target=target)
