"""Hooks behind weapons, data, language and save helpers (see `dcmod.weapons`, `.data`, `.lang`, `.saves`)."""
from __future__ import annotations

from . import console, events, weapons


@events.data_loaded.listen()
def _verify_defined_weapons() -> None:
    weapons.verify()


@console.command("giveweapon", "Drop a weapon by item id at your feet: /giveweapon <id>")
def _give_weapon(item_id: str = "") -> None:
    if not item_id:
        console.log("usage: /giveweapon <item id>")
        return
    weapons.drop(item_id)
    console.log(f"Dropped {item_id}")
