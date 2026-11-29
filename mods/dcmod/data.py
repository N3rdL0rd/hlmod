"""Editing the game's data (`data.cdb`) from a mod.

Thin Dead Cells layer over `heaps.cdb`: the same `add`/`modify`/`remove`/
`clone`/`patch` helpers, already pointed at `data.cdb`. Patches apply as the
game reads the file, so register them in `initialize()` (before the game's
`assets_ready` event). `events.data_loaded` fires once the game has parsed
the result.

    from dcmod import data

    data.modify("item", "HealthFlask", name="Bigger Flask")
    data.set("weapon", "Rapier", "strikeChain[2].power[0]", 40)   # one value, by path
    data.clone_weapon("Rapier", "MyRapier", item={"name": "My Rapier"},
                      weapon={"strikeChain": [...]})

Sheet and column names are the game's own; browse `res.pak`'s `data.cdb` with
`tools/res.py pak unpack` and the CastleDB editor, or ask a `CastleDB`
(`cdb.CastleDB.load(...)`) for `db["item"].columns`.
"""
from __future__ import annotations

import copy
import difflib
import logging
from collections.abc import Callable, Mapping
from typing import Any

from heaps import cdb
from heaps.cdb import CastleDB, CdbError, CustomType, Problem, Sheet
from modcore import Registration

_log = logging.getLogger("dcmod.data")

# `item.group` values of the weapon groups (Melee, Ranged, Shield).
WEAPON_GROUPS = (4, 5, 6)

__all__ = ["CastleDB", "CdbError", "CustomType", "Problem", "Sheet", "WEAPON_GROUPS", "CLASS_LITERALS", "add", "add_column",
           "add_sheet", "append", "apply_file", "clone", "clone_weapon", "derive_partner_id", "edit", "insert", "links_of",
           "merge_list", "modify", "patch", "plan_clone", "remove", "remove_at", "remove_column", "remove_sheet",
           "rename_column", "retype_column", "set", "unset"]


def patch(*, priority: int = 0):
    """Decorator: run `fn(db: CastleDB)` on `data.cdb` each time it loads."""
    return cdb.patch(target=cdb.DEFAULT_TARGET, priority=priority)


def add(sheet: str, line: dict[str, Any], **options: Any) -> Registration:
    """Add a line to `sheet` (`group=`, `before=`, `replace=` as `Sheet.add`)."""
    return cdb.add(sheet, line, **options)


def modify(sheet: str, key: Any, changes: dict[str, Any] | None = None, **fields: Any) -> Registration:
    return cdb.modify(sheet, key, changes, **fields)


def set(sheet: str, key: Any, path: str, value: Any, *, create: bool = False, type: Any = None,
        priority: int = 0) -> Registration:
    """Set one value inside a line by path, leaving the rest alone:
    `data.set("weapon", "Rapier", "strikeChain[2].power[0]", 40)`. Paths use
    `.` for fields, `[n]` for list items and `[field=value]` for the item whose
    field equals value; a bad path is logged with the failing segment and what
    exists. Enum columns take the constructor name, flags columns a list of
    flag names. A column the sheet does not have is an error that points at
    `add_column`; `create=True` (with `type=` unless the value is a bool, int,
    float or string) adds it as an optional column first."""
    return cdb.set(sheet, key, path, value, create=create, type=type, priority=priority)


def unset(sheet: str, key: Any, path: str, *, missing_ok: bool = False, priority: int = 0) -> Registration:
    """Delete one field inside a line by path so the game's default applies:
    `data.unset("weapon", "Rapier", "strikeChain[1].fxId")`."""
    return cdb.unset(sheet, key, path, missing_ok=missing_ok, priority=priority)


def append(sheet: str, key: Any, path: str, value: Any, *, priority: int = 0) -> Registration:
    """Add an item at the end of a nested list: `data.append("weapon", "Rapier", "strikeChain", {...})`."""
    return cdb.append(sheet, key, path, value, priority=priority)


def insert(sheet: str, key: Any, path: str, index: int, value: Any, *, priority: int = 0) -> Registration:
    """Insert an item before position `index` of a nested list."""
    return cdb.insert(sheet, key, path, index, value, priority=priority)


def remove_at(sheet: str, key: Any, path: str, *, priority: int = 0) -> Registration:
    """Remove the nested list item `path` ends in (`"strikeChain[1]"`)."""
    return cdb.remove_at(sheet, key, path, priority=priority)


def merge_list(sheet: str, key: Any, path: str, items: list[dict[str, Any]], *, key_field: str | None = None,
               priority: int = 0) -> Registration:
    """Keyed merge into a nested list: items whose `key_field` (default: the sub-sheet's id column)
    already exists are updated field by field, new ones are appended."""
    return cdb.merge_list(sheet, key, path, items, key=key_field, priority=priority)


def edit(sheet: str, key: Any, operations: list[dict[str, Any]], *, priority: int = 0) -> Registration:
    """Run several path operations (`set`/`unset`/`append`/`insert`/`remove`/`merge`, see
    `CastleDB.apply`) on one line, all or nothing."""
    return cdb.edit(sheet, key, operations, priority=priority)


def remove(sheet: str, key: Any, *, priority: int = 0) -> Registration:
    return cdb.remove(sheet, key, priority=priority)


def clone(sheet: str, source: Any, new_key: Any, changes: dict[str, Any] | None = None,
          **fields: Any) -> Registration:
    """Copy an existing line under a new key, with `changes` applied. The copy
    sits right after the original, in its group."""
    return cdb.clone(sheet, source, new_key, changes, **fields)


def apply_file(path, *, priority: int = 0) -> Registration:
    """Apply a JSON patch document (see `CastleDB.apply`) when the data loads."""
    return cdb.apply_file(path, priority=priority)


def add_column(sheet: str, name: str, type: Any, *, default: Any = cdb._MISSING, opt: bool = True,
               at: int | None = None, priority: int = 0, **options: Any) -> Registration:
    """Add a column to a sheet: `data.add_column("weapon", "rarity", "3", default=1)`. `type` is a
    CastleDB type string (`"3"` int, `"4"` float, `"2"` bool, `"1"` string, `"6:item"` reference to an
    `item` line, `"5:A,B"` enum, `"8"` list with `sub={"columns": [...]}`). Columns are optional by
    default, so the game's own code ignores them; `default` is written to every existing line (of a
    sub-sheet such as `weapon@strikeChain`, every nested item). Two mods adding the same definition is
    fine; a different definition of an existing column is logged as a warning and the first one stays."""
    return cdb.add_column(sheet, name, type, default=default, opt=opt, at=at, priority=priority, **options)


def remove_column(sheet: str, name: str, *, force: bool = False, missing_ok: bool = False,
                  priority: int = 0) -> Registration:
    """Remove a column and its values from every line. Refused while a reference column elsewhere points at
    the sheet this id column identifies, unless `force`."""
    return cdb.remove_column(sheet, name, force=force, missing_ok=missing_ok, priority=priority)


def rename_column(sheet: str, name: str, new_name: str, *, priority: int = 0) -> Registration:
    """Rename a column and its values in every line."""
    return cdb.rename_column(sheet, name, new_name, priority=priority)


def retype_column(sheet: str, name: str, type: Any = None, *, convert: Any = None, opt: bool | None = None,
                  priority: int = 0, **options: Any) -> Registration:
    """Change a column's type. `convert` is `"auto"` (default; only conversions that cannot lose a value), a
    `{"map": {...}, "default": ...}` table, `"drop"` or a function; see `Sheet.retype_column`."""
    return cdb.retype_column(sheet, name, type, convert=convert, opt=opt, priority=priority, **options)


def add_sheet(name: str, columns: Any = (), *, props: dict[str, Any] | None = None, lines: Any = (),
              priority: int = 0) -> Registration:
    """Add a sheet with `columns` (`{"name": "id", "type": "0", "opt": False}`...) and initial `lines`."""
    return cdb.add_sheet(name, columns, props=props, lines=lines, priority=priority)


def remove_sheet(name: str, *, force: bool = False, missing_ok: bool = False, priority: int = 0) -> Registration:
    """Remove a sheet. Refused while another sheet's reference column points at it, unless `force`."""
    return cdb.remove_sheet(name, force=force, missing_ok=missing_ok, priority=priority)


# -- linked weapons -------------------------------------------------------------
#
# The game pairs items through data, not names: `item.commonProps.item` is the other half of a pair
# (`InventItem.createPairedItem` builds it when the item has the `DualWeaponBase` tag; `OffHandRanged`,
# `SnakeSwordBase`, `GoldDigger.replaceItem`, `Hero.pickItem`/`transformInventoryItem` read it),
# `commonProps.legendaryForm` is the form it becomes (`ItemDrop.initItem`, `Hero.tryToApplyWishesPerk`),
# `props.item2` is a second partner (`SnakeSwordSwap.getOtherWeapon`) and `commonProps.linkedItems[].item`
# a list of them. No code derives a partner id from `id + "OffHand"`; the ids are copied from the data.
# A few `tool.weap` classes do hard-code ids, though, see `CLASS_LITERALS`.

LINK_PATHS = (("commonProps", "item"), ("commonProps", "legendaryForm"), ("props", "item2"),
              ("commonProps", "reqItem"))
# Links that mean "these items belong together" (followed from the target back to the source as well).
_PAIR_KINDS = (("commonProps", "item"), ("props", "item2"))
_PAIR_TAGS = ("DualWeaponBase", "DualWeaponOffhand")

# Source id -> what stays bound to the ORIGINAL ids in the game's code, whatever the data says
# (found by decompiling the class; the same clone of such a weapon works, but this part does not).
CLASS_LITERALS: dict[str, str] = {
    "CrossBowOffHand": 'CrossBowOffHand.onExecute refills the ammo of the weapon whose id is exactly "CrossBow"',
    "TickScytheLeft": 'CombinedTickScythe (its legendary form) builds its halves from items "TickScytheRight"/"TickScytheLeft"',
    "TickScytheRight": 'CombinedTickScythe (its legendary form) builds its halves from items "TickScytheRight"/"TickScytheLeft"',
    "CombinedTickScythe": 'its constructor builds its halves from items "TickScytheRight"/"TickScytheLeft"',
    "SnakeSwordWeapon": 'swapWeapon turns it into an item with the id "SnakeSwordWeaponAlt"',
    "SnakeSwordWeaponAlt": 'swapWeapon turns it into an item with the id "SnakeSwordWeapon"',
    "SnakeSwordSwap": 'getPerfectTiming/swapWeapon only recognise the ids "SnakeSwordWeapon"/"SnakeSwordWeaponAlt"',
    "Club": 'its constructor reads the legend affixes of item "ClubBroken"',
    "ClubBroken": 'its constructor reads the legend affixes of item "Club"',
}


def _walk(row: dict[str, Any]):
    """Yield `(path, target id)` for every item link in an `item` row; a path is a tuple of keys/indices."""
    for path in LINK_PATHS:
        section = row.get(path[0])
        value = section.get(path[1]) if isinstance(section, dict) else None
        if isinstance(value, str):
            yield path, value
    common = row.get("commonProps")
    for index, entry in enumerate((common.get("linkedItems") or []) if isinstance(common, dict) else []):
        if isinstance(entry, dict) and isinstance(entry.get("item"), str):
            yield ("commonProps", "linkedItems", index, "item"), entry["item"]


def _at(row: dict[str, Any], path: tuple) -> Any:
    for step in path:
        row = row[step]
    return row


def _set_at(row: dict[str, Any], path: tuple, value: Any) -> None:
    _at(row, path[:-1])[path[-1]] = value


def links_of(row: dict[str, Any]) -> list[str]:
    """Item ids an `item` row links to (partners, legendary form, ...), in order, without duplicates."""
    return list(dict.fromkeys(target for _, target in _walk(row)))


def derive_partner_id(source: str, new_id: str, partner: str) -> str:
    """The id for the clone of `partner`, a partner of `source` (cloned as `new_id`): the partner's name
    relative to the source's carries over (`CrossBow`->`CrossBowOffHand` gives `<new_id>OffHand`,
    `TickScytheLeft`->`TickScytheRight` gives `<stem>Right` when `new_id` ends in `Left`,
    `ExplosiveCrossBowOffHand`->`ExplosiveCrossBow` drops a trailing `OffHand` of `new_id`); a partner
    that shares no such pattern becomes `<new_id>_<partner>`."""
    common = 0
    for a, b in zip(source, partner):
        if a != b:
            break
        common += 1
    own, theirs = source[common:], partner[common:]
    if common and not own and theirs:
        return new_id + theirs
    if own and new_id.endswith(own) and len(new_id) > len(own):
        return new_id[:-len(own)] + theirs
    return f"{new_id}_{partner}"


def plan_clone(db: CastleDB, source: str, new_id: str,
               linked: str | Mapping[str, str | None] = "clone") -> dict[str, str]:
    """Which item ids `clone_weapon(source, new_id, linked=linked)` creates, as `{original id: new id}`
    (`source` first). Follows every link in `item` rows (`commonProps.item`/`legendaryForm`, `props.item2`,
    `commonProps.linkedItems`), outwards, and `item`/`item2` links backwards too, repeatedly, so a cycle
    (`CrossBow` <-> `CrossBowOffHand`) is cloned once. With a mapping, `{partner: new id}` names a partner
    explicitly and `{partner: None}` leaves it uncloned (links to it keep pointing at the original)."""
    if linked in ("keep", "none"):
        return {source: new_id}
    overrides: Mapping[str, str | None] = {} if linked == "clone" else linked  # type: ignore[assignment]
    if not isinstance(overrides, Mapping):
        raise CdbError(f"clone_weapon: linked must be 'clone', 'keep', 'none' or a mapping, not {linked!r}")
    items = db["item"]
    plan: dict[str, str] = {source: new_id}
    taken = {new_id}
    for original, replacement in overrides.items():
        if replacement is not None and replacement in items:
            raise CdbError(f"clone_weapon: linked={{{original!r}: {replacement!r}}}: item {replacement!r} already exists")

    def add(partner: str, via: str) -> None:
        if partner in plan or partner not in items or (partner in overrides and overrides[partner] is None):
            return
        chosen = overrides.get(partner) or derive_partner_id(via, plan[via], partner)
        if chosen in items or chosen in taken:
            raise CdbError(f"clone_weapon: cannot derive an id for {partner!r} (partner of {via!r}): {chosen!r} is "
                           f"taken; name it with linked={{{partner!r}: 'SomeFreeId'}}")
        plan[partner] = chosen
        taken.add(chosen)
        queue.append(partner)

    queue = [source]
    while queue:
        current = queue.pop(0)
        for target in links_of(items[current]):
            add(target, current)
        for row in items.lines:       # pairs link back to us: follow those too
            if row.get("id") not in plan and any(
                    target == current for path, target in _walk(row) if path[:2] in _PAIR_KINDS):
                add(row["id"], current)
    return plan


def clone_weapon(source: str, new_id: str, *, item: dict[str, Any] | None = None,
                 weapon: dict[str, Any] | None = None, linked: str | Mapping[str, str | None] = "clone",
                 partners: Mapping[str, Mapping[str, Any]] | None = None) -> Registration:
    """Make `new_id` a copy of weapon `source`: its `item` row and, when it has
    one, its `weapon` row (the strike chain), with `item=`/`weapon=` fields
    overriding the copies. Pair with `dcmod.weapons.register` to give it
    behaviour of its own.

    Some weapons are linked to other items: off-hand halves (`CrossBow` and
    `CrossBowOffHand`), legendary or evolved forms, the snake sword's variants. The
    game pairs them through `item.commonProps.item`/`legendaryForm`/`props.item2`
    (and `commonProps.linkedItems`) in the data, so `linked` says what the copy does with them:

    ``"clone"`` (default)
        Copy every linked item as well under a derived id (`<new_id>OffHand` for
        `CrossBow`: see `derive_partner_id`) and re-point the links of all copies at
        each other, in both directions, so the copied set only refers to itself. A
        link you set yourself through `item=`/`partners=` is left alone.
    ``"keep"``
        Copy only `source`; its links keep naming the original partners.
    ``"none"``
        Copy only `source` and remove its links and its `DualWeaponBase`/`DualWeaponOffhand`
        tags (a lone weapon: with the tag but no partner the game would fail on pickup).
    ``{partner: new id}``
        Like ``"clone"``, but name partners yourself (`{"CrossBowOffHand": "MyBowHand"}`);
        a `None` value leaves that partner uncloned and linked to the original.

    `partners={partner id: {"item": {...}, "weapon": {...}}}` overrides fields of a copied
    partner's rows, like `item=`/`weapon=` do for the main weapon (keyed by the ORIGINAL id).

    The ids actually used are `plan_clone(db, source, new_id, linked)`. Some `tool.weap`
    classes also hard-code partner ids (`CLASS_LITERALS`); those are not data and stay bound to the originals."""
    if not (linked in ("clone", "keep", "none") or isinstance(linked, Mapping)):
        raise ValueError(f"linked must be 'clone', 'keep', 'none' or a mapping of partner ids, not {linked!r}")
    return cdb.register(_clone_weapon_patch(source, new_id, item, weapon, linked, partners, None))


def _clone_weapon_patch(source: str, new_id: str, item: dict[str, Any] | None, weapon: dict[str, Any] | None,
                        linked: str | Mapping[str, str | None], partners: Mapping[str, Mapping[str, Any]] | None,
                        report: Callable[[dict[str, str]], None] | None) -> Callable[[CastleDB], None]:
    item_changes, weapon_changes = dict(item or {}), dict(weapon or {})
    partner_changes = {key: dict(value) for key, value in (partners or {}).items()}

    def apply(db: CastleDB) -> None:
        items = db["item"]
        if source not in items:
            near = difflib.get_close_matches(str(source), [str(i) for i in items.ids()], n=5)
            raise CdbError(f"clone_weapon: no item {source!r} to copy"
                           + (f"; similar ids: {', '.join(near)}" if near else ""))
        plan = plan_clone(db, source, new_id, linked)
        unknown = sorted(key for key in partner_changes if key not in plan)
        if unknown:
            _log.warning("clone_weapon: partners=%s names no copied partner of %r (copied: %s); ignored",
                         unknown, source, ", ".join(plan))
        originals = {key: copy.deepcopy(items[key]) for key in plan}
        for original, copy_id in plan.items():
            is_source = original == source
            changes = item_changes if is_source else dict(partner_changes.get(original, {}).get("item", {}))
            weapon_edit = weapon_changes if is_source else dict(partner_changes.get(original, {}).get("weapon", {}))
            group = items[original].get("group", 0)
            if is_source and group not in WEAPON_GROUPS and original not in db["weapon"]:
                titles = items.groups
                name = titles[group] if isinstance(group, int) and 0 <= group < len(titles) else group
                _log.warning("clone_weapon: %r is in item group %r (%s), not a weapon group (%s); "
                             "the copy may not behave as a weapon", original, group, name, WEAPON_GROUPS)
            items.clone(original, copy_id, changes)
            if original in db["weapon"]:
                db["weapon"].clone(original, copy_id, weapon_edit)
            elif weapon_edit:
                _log.warning("clone_weapon: %r has no `weapon` row, so weapon=%r is ignored", original, weapon_edit)
        if linked == "none":
            row = items[new_id]
            for path in LINK_PATHS:
                if path[0] in row and isinstance(row[path[0]], dict):
                    row[path[0]].pop(path[1], None)
            if isinstance(row.get("commonProps"), dict):
                row["commonProps"].pop("linkedItems", None)
            # `InventItem.createPairedItem` builds the partner of every `DualWeaponBase` item from
            # `commonProps.item`: without a link the tag would make the game fail on pickup.
            row["tags"] = [tag for tag in row.get("tags", [])
                           if (tag.get("tag") if isinstance(tag, dict) else tag) not in _PAIR_TAGS]
        elif linked != "keep":
            for original, copy_id in plan.items():
                row = items[copy_id]
                for path, target in _walk(originals[original]):
                    # `_walk` of the untouched source row: only re-point what the overrides did not change
                    if target in plan and _safe_at(row, path) == target:
                        _set_at(row, path, plan[target])
        if report is not None:
            report(plan)
        if len(plan) > 1:
            _log.info("clone_weapon: %r also copied linked items: %s", source,
                      ", ".join(f"{a} -> {b}" for a, b in plan.items() if a != source))
        if linked in ("keep", "none"):
            return
        notes = [f"{key}: {text}" for key, text in CLASS_LITERALS.items() if key in plan]
        if notes:
            _log.info("clone_weapon: the game's classes for %s hard-code original ids (%s); see docs/dcmod-data.md",
                      ", ".join(plan), "; ".join(dict.fromkeys(notes)))

    return apply


def _safe_at(row: dict[str, Any], path: tuple) -> Any:
    try:
        return _at(row, path)
    except (KeyError, IndexError, TypeError):
        return None
