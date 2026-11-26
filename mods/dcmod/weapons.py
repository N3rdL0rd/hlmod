"""Custom weapons.

Dead Cells builds a weapon from an inventory item in one hard-coded function
(`tool.Weapon.create`, a giant `switch` on the item id) with no registry.
`register` is that registry:

    from dcmod import weapons
    from stubs.tool.weap import AdeleScythe

    @weapons.register("MyScythe")
    def make(hero, item):
        weapon = AdeleScythe(hero, item)     # or your own subclass
        return weapon

Two things must also be true for the id to work: the game needs an `item` row
with that id in a weapon group (see `dcmod.data.clone_weapon`, which copies an
existing weapon's rows), and the id must be unique. Ids you do not register
fall through to the game's own `switch`, untouched.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, overload

from modcore import Registration

Factory = Callable[[Any, Any], Any]
_factories: dict[str, Factory] = {}


@overload
def register(item_id: str) -> Callable[[Factory], Factory]: ...
@overload
def register(item_id: str, factory: Factory) -> Registration: ...
def register(item_id: str, factory: Factory | None = None):
    """Register `factory(hero, item) -> Weapon` for an item id. Used directly
    it returns a `Registration`; used as a decorator it returns the function."""
    def add(function: Factory) -> Registration:
        if item_id in _factories:
            raise ValueError(f"A weapon factory for {item_id!r} is already registered")
        _factories[item_id] = function

        def remove() -> None:
            if _factories.get(item_id) is function:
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
    if data is not None and data.id is not None:
        return str(data.id)
    kind = item.kind
    parameters = getattr(kind, "parameters", ())
    return str(parameters[0]) if parameters else None


def create(hero: Any, item: Any) -> Any | None:
    """A registered weapon for `item`, or None if its id is not registered."""
    factory = _factories.get(item_id(item) or "")
    return None if factory is None else factory(hero, item)
