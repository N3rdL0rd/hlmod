MOD_INFO = {
    "id": "{mod_id}",
    "name": "{mod_title}",
    "version": "0.1.0",
    "description": "A custom Dead Cells weapon.",
    "dependencies": ["dcmod>=0.2", "heaps>=0.3"],
}

from pathlib import Path

import heaps
from dcmod import console, weapons
from stubs.tool.weap import DashSword

ITEM_ID = "{item_id}"

# Loose files under assets/ override the game's resources at the same path.
heaps.add_overlay_dir(Path(__file__).parent / "assets")


# 1. Behaviour: an ordinary Python subclass of the game's own weapon class.
class {item_id}(DashSword):
    def fixedUpdate(self) -> None:
        super().fixedUpdate()
        owner = self.owner
        if owner is not None:
            owner.addCells(1, None)  # a visible effect: +1 cell per fixed update


# 2. Registration: copies the Dash Sword's game data under a new id, sets the texts,
#    tells the game to build our class for that id, and adds it to the loot pools.
weapons.define(
    ITEM_ID, base={item_id}, data_from="DashSword",
    name="{mod_title}",
    description="Gives you a cell every frame. Made with hlmod.",
    flavor="Made with Python.",
    # icon=("{mod_id}.png", 0, 0),   # once assets/ holds an atlas with your icon
)


# 3. A way to get one: `/give{mod_id}` drops it at the hero's feet.
@console.command("give{mod_id}", "Drop a {mod_title} at your feet")
def give() -> None:
    weapons.drop(ITEM_ID)
    console.log(f"Dropped {ITEM_ID}")
