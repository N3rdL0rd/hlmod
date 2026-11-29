"""Custom weapons.

Dead Cells builds a weapon from an inventory item in one hard-coded function
(`tool.Weapon.create`, a giant `switch` on the item id) with no registry.
This module is that registry, and `define` is the one-call way to use it.

A re-skinned or re-balanced weapon needs no Python class at all:

    from dcmod import weapons

    weapons.define("SlowPan", base="NunchuckPan", name="Slow Pan",
                   description="A heavier frying pan.",
                   weapon={"strikeChain": ...})          # CastleDB `weapon` row fields

`define` copies the base weapon's data rows, makes the new weapon appear in
the game's normal loot pools (see `unlocked=`/`drops=`/`blueprint_from=`) and
registers a factory that builds the base weapon's own class for the new id.
For behaviour of your own, subclass the base's stub class and pass that:

    from stubs.tool.weap import DashSword

    class OtherDashSword(DashSword):
        def fixedUpdate(self):
            super().fixedUpdate()
            self.owner.addCells(10, None)

    weapons.define("OtherDashSword", base=OtherDashSword, data_from="DashSword",
                   name="Other Dash Sword")

`weapons.drop("OtherDashSword")` puts one at the hero's feet (also the
`/giveweapon <id>` console command), which is the quick way to try a weapon
without waiting for loot. The lower-level `register(item_id, factory)` is
still there when you want to supply the whole `factory(hero, item) -> Weapon`.

The id -> class table behind `base="Id"` is read from `weapon_classes.json`,
generated per game build by `tools/gen_weapon_classes.py` (see
`docs/dcmod-weapons.md`). Ids you do not define or register fall through to
the game's own `switch`, untouched.
"""
from __future__ import annotations

import importlib
import json
import logging
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, overload

from heaps import cdb
from heaps.cdb import CastleDB
from modcore import Registration, current_mod, persist as _persist

from . import builds as _builds
from . import data as _data

__all__ = ["WeaponTableError", "build_sha", "classes", "create", "define", "drop", "item_id", "register",
           "resolve_class"]

_log = logging.getLogger("dcmod.weapons")

Factory = Callable[[Any, Any], Any]
_factories: dict[str, tuple[Factory, str | None]] = {}
_TABLE_FILE = Path(__file__).with_name("weapon_classes.json")
_table_cache: dict[str, list] | None = None
_defined: dict[str, str | None] = {}   # ids made by `define` -> owning mod id


class WeaponTableError(RuntimeError):
    """The id -> class table does not cover the running game build."""


# -- registry -----------------------------------------------------------------

@overload
def register(item_id: str) -> Callable[[Factory], Factory]: ...
@overload
def register(item_id: str, factory: Factory) -> Registration: ...
def register(item_id: str, factory: Factory | None = None):
    """Register `factory(hero, item) -> Weapon` for an item id. Used directly
    it returns a `Registration`; used as a decorator it returns the function.
    Unloading the owning mod unregisters it."""
    def add(function: Factory) -> Registration:
        mod = current_mod()
        owner = mod.id if mod is not None else None
        if item_id in _factories:
            other = _factories[item_id][1]
            raise ValueError(f"A weapon factory for {item_id!r} is already registered"
                             + (f" by mod {other!r}" if other else "") + "; choose another item id")
        _factories[item_id] = (function, owner)

        def remove() -> None:
            current = _factories.get(item_id)
            if current is not None and current[0] is function:
                del _factories[item_id]

        return Registration(remove)

    if factory is not None:
        return add(factory)

    def decorator(function: Factory) -> Factory:
        add(function)
        return function

    return decorator


def item_id(item: Any) -> str | None:
    """The id of an `InventItem` (resolved from its data row or its kind)."""
    data = item._itemData
    if data is not None:
        weapon_id = data["id"] if hasattr(data, "keys") else data.id
        if weapon_id is not None:
            return str(weapon_id)
    kind = item.kind
    parameters = getattr(kind, "parameters", ())
    return str(parameters[0]) if parameters else None


def create(hero: Any, item: Any) -> Any | None:
    """A registered weapon for `item`, or None if its id is not registered. A weapon whose class
    is registered with `dcmod.persist` gets its stored state back."""
    entry = _factories.get(item_id(item) or "")
    if entry is None:
        return None
    weapon = entry[0](hero, item)
    if weapon is not None:
        _persist.restore_if_registered(weapon)
    return weapon


# -- the game's id -> class table ----------------------------------------------

def build_sha() -> str:
    """SHA-256 of the running game's original `hlboot.dat` (see `dcmod.builds.sha`)."""
    try:
        return _builds.sha()
    except _builds.BuildError as error:
        raise WeaponTableError(str(error)) from error


def _regenerate_hint() -> str:
    return ("Regenerate the table with `PYTHONPATH=vendor/crashlink python3 tools/gen_weapon_classes.py "
            "<path to this game's hlboot.dat>` (about a minute), or pass a stub class as `base=` "
            "(and `data_from=` for the data rows) instead of an id.")


def classes() -> dict[str, list]:
    """The running build's table: weapon item id -> `["tool.weap.Class", *extra constructor args]`."""
    global _table_cache
    if _table_cache is None:
        try:
            document = json.loads(_TABLE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise WeaponTableError(f"cannot read {_TABLE_FILE.name}: {error}. {_regenerate_hint()}") from error
        sha = build_sha()
        build = document.get("builds", {}).get(sha)
        if build is None:
            raise WeaponTableError(f"{_TABLE_FILE.name} has no weapon table for this game build "
                                   f"(bytecode sha256 {sha[:12]}...). {_regenerate_hint()}")
        _table_cache = build["weapons"]
    return _table_cache


def resolve_class(name: str) -> type:
    """The generated stub class for a Haxe class name such as `tool.weap.DashSword`."""
    module_name, _, class_name = name.rpartition(".")
    try:
        return getattr(importlib.import_module("stubs." + name), class_name)
    except (ImportError, AttributeError):
        try:
            return getattr(importlib.import_module("stubs." + module_name), class_name)
        except (ImportError, AttributeError) as error:
            raise WeaponTableError(f"no stub class for {name!r}") from error


def _native_name(cls: type) -> str | None:
    """`tool.weap.DashSword` for a generated stub class, None for anything else."""
    if "_hl_generated" in vars(cls) and cls.__module__.startswith("stubs."):
        return cls.__module__[len("stubs."):]
    return None


def _entry_for(base: str | type, data_from: str | None) -> tuple[type, str, list]:
    """(class to construct, id of the data rows to copy, extra constructor args)."""
    if isinstance(base, str):
        table = classes()
        if base not in table:
            raise ValueError(f"{base!r} is not a weapon id of this game build "
                             f"(`weapons.classes()` lists them); if it is a new weapon of your own, "
                             f"pass its class instead")
        name, *extra = table[base]
        return resolve_class(name), base, extra
    if not isinstance(base, type):
        raise TypeError(f"base must be a weapon id or a stub class, not {base!r}")
    native = next((name for klass in base.__mro__ if (name := _native_name(klass))), None)
    if native is None:
        raise TypeError(f"{base!r} is not a Dead Cells weapon class (a stub class under `stubs.tool.weap`, "
                        f"or a Python subclass of one)")
    try:
        table = classes()
    except WeaponTableError:
        if data_from is None:
            raise
        table = {}
    if data_from is not None:
        entry = table.get(data_from)
        extra = entry[1:] if entry and entry[0] == native else []
        return base, data_from, extra
    candidates = [(key, value) for key, value in table.items() if value[0] == native]
    if not candidates:
        raise ValueError(f"no weapon id of this game build uses {native}; give `data_from=` (the id whose "
                         f"item/weapon rows to copy)")
    key, value = next(((k, v) for k, v in candidates if k == native.rpartition(".")[2]), candidates[0])
    return base, key, value[1:]


# -- define --------------------------------------------------------------------

def define(new_id: str, base: str | type, *, name: str | None = None, description: str | None = None,
           flavor: str | None = None, icon: str | tuple | Mapping[str, Any] | None = None,
           item: Mapping[str, Any] | None = None, weapon: Mapping[str, Any] | None = None,
           data_from: str | None = None, unlocked: bool = True, drops: bool | None = None,
           blueprint_from: Iterable[str] | Mapping[str, str] = (), blueprint_rarity: str = "Common",
           linked: str | Mapping[str, str | None] = "clone",
           partner_texts: Mapping[str, Mapping[str, str]] | None = None,
           partner_base: Mapping[str, str | type] | None = None) -> Registration:
    """Define a new weapon `new_id` as a variant of `base`, in one call.

    `base` is an existing weapon id (`"NunchuckPan"`) or a stub class
    (`stubs.tool.weap.NunchuckPan`, or your Python subclass of one). The new
    weapon is built from that class, and its data is a copy of the `item` and
    `weapon` CastleDB rows of the base id (for a class: `data_from=` or the id
    that maps to it).

    name, description, flavor
        Display texts, registered with `dcmod.lang` under `<ID>_NAME`,
        `<ID>_GAMEPLAYDESC` and `<ID>_AMBIANTDESC` (all languages).
    icon
        `(file, x, y)` or `(file, x, y, size)` or a CastleDB icon dict: where
        the item's picture lies. Put a new atlas in a `dcmod.assets` directory.
    item, weapon
        Field overrides for the copied `item` / `weapon` rows (`item={"cellCost": 8}`).
    unlocked
        True (default): usable and lootable from the start (`cellCost` 0 and no
        `NeedManualUnlock` tag, which is how the game decides an item needs no
        blueprint/forge). False: the base's unlock rules stay; the player must
        find a blueprint and pay cells at the Collector.
    drops
        None keeps the base's `droppable` flag; False hides it from loot pools.
    blueprint_from, blueprint_rarity
        Mob ids (or `{mob: rarity}`) whose kills can drop this weapon's
        blueprint (rarities: Always, Common, Uncommon, Rare, Legendary,
        OverrideLimit). Only meaningful with `unlocked=False`.

    linked, partner_texts, partner_base
        Some weapons come in sets: off-hand halves (`CrossBow` + `CrossBowOffHand`),
        evolved or legendary forms (`GoldDigger` -> `GoldDiggerEvolved`), the snake
        sword's variants. `linked="clone"` (default) copies the whole set under derived ids
        (`<new_id>OffHand`, ...: see `dcmod.data.clone_weapon`), re-points the links at the
        copies and registers a factory for every copied partner that the game builds
        through `tool.Weapon.create` (the partner's own class, with its constructor
        arguments, e.g. `GoldDigger(hero, item, True)` for the evolved form).
        `"keep"` copies only the weapon (its links still name the originals), `"none"`
        removes the links, a mapping `{partner id: new id or None}` names partners yourself.
        `partner_texts={"CrossBowOffHand": {"name": "...", "description": "...", "flavor": "..."}}`
        sets the display texts of a copied partner (keyed by its ORIGINAL id; registered as
        `<NEW_ID>_<PARTNER_ID>_NAME` ...); without it the partner shares the original's texts.
        `partner_base={"CrossBowOffHand": MyOffHand}` builds that partner from your class
        instead (a stub class or an id, as `base`; with a class the constructor arguments of
        the same partner in the game's table are used).
        Where the game's code hard-codes partner ids a copy still talks to the originals; a
        warning names those cases (`dcmod.data.CLASS_LITERALS`).

    The weapon joins the base's loot group, so the game's normal loot
    generation (chests, mobs, shops) picks it up like any other weapon.
    Returns a `Registration`; unloading the mod undoes everything.
    """
    if not isinstance(new_id, str) or not new_id:
        raise ValueError("new_id must be a non-empty string")
    klass, source_id, extra = _entry_for(base, data_from)
    if new_id in _factories:
        raise ValueError(f"A weapon factory for {new_id!r} is already registered by mod "
                         f"{_factories[new_id][1]!r}; choose another item id")
    try:
        if new_id in classes():
            raise ValueError(f"{new_id!r} is a built-in weapon id; choose a new one (use `weapons.register` "
                             f"to replace a built-in weapon's class)")
    except WeaponTableError:
        pass

    texts = {}
    item_changes: dict[str, Any] = {}
    for field, suffix, text in (("name", "NAME", name), ("gameplayDesc", "GAMEPLAYDESC", description),
                                ("ambiantDesc", "AMBIANTDESC", flavor)):
        if text is not None:
            key = f"{new_id.upper()}_{suffix}"
            texts[key] = text
            item_changes[field] = key
    if icon is not None:
        item_changes["icon"] = _icon(icon)
    if unlocked:
        item_changes["cellCost"] = 0
    item_changes.update(item or {})
    mobs = dict.fromkeys(blueprint_from, blueprint_rarity) if not isinstance(blueprint_from, Mapping) \
        else dict(blueprint_from)

    if not (linked in ("clone", "keep", "none") or isinstance(linked, Mapping)):
        raise ValueError(f"linked must be 'clone', 'keep', 'none' or a mapping of partner ids, not {linked!r}")
    partner_entries = {key: _entry_for(value, key) for key, value in (partner_base or {}).items()}
    partner_item_changes: dict[str, dict[str, Any]] = {}
    for partner, partner_text in (partner_texts or {}).items():
        changes = {}
        for field, suffix, key in (("name", "NAME", "name"), ("gameplayDesc", "GAMEPLAYDESC", "description"),
                                   ("ambiantDesc", "AMBIANTDESC", "flavor")):
            if key in partner_text:
                lang_key = f"{new_id.upper()}_{partner.upper()}_{suffix}"
                texts[lang_key] = partner_text[key]
                changes[field] = lang_key
        unknown = set(partner_text) - {"name", "description", "flavor"}
        if unknown:
            raise ValueError(f"partner_texts[{partner!r}] has unknown keys {sorted(unknown)}; "
                             f"use name, description, flavor")
        partner_item_changes[partner] = changes

    parts: list[Registration] = []
    if texts:
        from . import lang
        parts.append(lang.add(texts))
    mod = current_mod()
    owner = mod.id if mod is not None else None
    partner_ids: list[str] = []    # copied partners given a factory (they follow the data patch)
    cloned: dict[str, str] = {}    # original id -> new id, once the data patch ran

    def on_plan(plan: dict[str, str]) -> None:
        cloned.clear()
        cloned.update(plan)
        for original, copy_id in plan.items():
            if original == source_id:
                continue
            if copy_id not in partner_ids:
                _register_partner(original, copy_id, partner_entries.get(original), partner_ids, owner)
        notes = [f"{key}: {text}" for key, text in _data.CLASS_LITERALS.items() if key in plan]
        if notes and linked not in ("keep", "none"):
            _log.warning("weapon %r: the game's code hard-codes ids in %s; the copy still talks to the originals "
                         "there (docs/dcmod-data.md)", new_id, "; ".join(dict.fromkeys(notes)))

    partner_changes = {key: {"item": value} for key, value in partner_item_changes.items() if value}
    patch = _data._clone_weapon_patch(source_id, new_id, item_changes, dict(weapon or {}), linked,
                                      partner_changes or None, on_plan)
    parts.append(cdb.register(patch))

    def finish(db: CastleDB) -> None:
        for original, copy_id in cloned.items():
            row = db["item"].find(copy_id)
            if unlocked:
                row["tags"] = [tag for tag in row.get("tags", []) if _tag_name(tag) != "NeedManualUnlock"]
                if original != source_id:
                    row["cellCost"] = 0
            if original == source_id:
                if drops is not None:
                    row["droppable"] = drops
            elif drops is False and row.get("droppable"):
                row["droppable"] = False      # partners stay as hidden as the original made them
        for mob, rarity in mobs.items():
            db["mob"].find(mob).setdefault("blueprints", []).append(
                {"item": new_id, "rarity": rarity, "minDifficulty": 0})

    parts.append(cdb.register(finish))

    def make(hero: Any, inventory_item: Any) -> Any:
        return klass(hero, inventory_item, *extra)

    parts.append(register(new_id, make))
    parts.append(Registration(lambda: [_factories.pop(key, None) for key in list(partner_ids)]))
    _defined[new_id] = owner

    def remove() -> None:
        _defined.pop(new_id, None)
        for part in reversed(parts):
            part.close()

    return Registration(remove)


def _register_partner(original: str, copy_id: str, entry: tuple[type, str, list] | None, owned: list[str],
                      owner: str | None) -> None:
    """Give the copy `copy_id` of linked weapon `original` a factory: the game's class for `original`
    with its constructor arguments (`GoldDiggerEvolved` -> `GoldDigger(hero, item, True)`), or `entry`.
    Ids the game never builds through `Weapon.create` (`FlyingSwordCallback`) need none."""
    if entry is None:
        try:
            table = classes()
        except WeaponTableError:
            return
        if original not in table:
            return
        name, *extra = table[original]
        klass = resolve_class(name)
    else:
        klass, _, extra = entry
    if copy_id in _factories:
        _log.warning("a weapon factory for the copied partner %r of %r is already registered; keeping it",
                     copy_id, original)
        return

    def make(hero: Any, inventory_item: Any) -> Any:
        return klass(hero, inventory_item, *extra)

    _factories[copy_id] = (make, owner)
    owned.append(copy_id)


def _tag_name(tag: Any) -> Any:
    return tag.get("tag") if isinstance(tag, dict) else tag


def _icon(icon: str | tuple | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(icon, Mapping):
        return dict(icon)
    if isinstance(icon, str):
        raise ValueError("icon needs the tile position too: (file, x, y[, size])")
    file, x, y, *size = icon
    return {"file": file, "x": x, "y": y, "size": size[0] if size else 24}


def verify() -> list[str]:
    """Check, once the game has parsed `data.cdb`, that every weapon made by
    `define` has its `item` row; logs and returns a message per missing one
    (a data patch of another mod, or a malformed override, can drop it)."""
    from stubs import Data

    problems = []
    for weapon_id, owner in _defined.items():
        row = Data.item.byId.get(weapon_id)
        if row is None:
            problems.append(f"weapon {weapon_id!r} (mod {owner!r}) has no item row in data.cdb; "
                            f"it cannot be created")
        elif row["group"] not in (4, 5, 6):
            problems.append(f"weapon {weapon_id!r} (mod {owner!r}) is in item group {row['group']}, not a "
                            f"weapon group (4-6): it will not be lootable as a weapon")
    for problem in problems:
        _log.warning(problem)
    return problems


# -- trying a weapon ---------------------------------------------------------------

def drop(item_id: str, hero: Any = None) -> Any:
    """Drop an item (a weapon id) at the hero's feet, like loot. `hero`
    defaults to the current run's hero. Returns the drop entity."""
    import hlmod
    from hlobj import HlEnum
    from stubs.en.inter import ItemDrop
    from stubs.pr import Game
    from stubs.tool import InventItem

    if hero is None:
        game = Game.ME
        hero = game.hero if game is not None else None
    if hero is None:
        raise RuntimeError("no hero: start a run first")
    from stubs import Data
    if Data.item.byId.get(item_id) is None:
        raise ValueError(f"no item {item_id!r} in the game data (a weapon needs an `item` row; "
                         f"see weapons.define / data.clone_weapon)")
    kind = HlEnum.create(hlmod.type_index_for_name("tool.InventItemKind"), "Weapon", item_id)
    entity = ItemDrop(hero._level, hero.cx, hero.cy, InventItem(kind), True, None)
    entity.init()           # the game crashes on an uninitialised drop
    entity.onDropAsLoot()
    entity.dx = hero.dx
    return entity
