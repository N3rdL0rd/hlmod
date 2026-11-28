"""Tutorial mod: a custom weapon, ported from DCCM's `SampleWeapon`.

`OtherDashSword` is a Dash Sword that gives the hero 10 cells every fixed
update while it is equipped (a deliberately silly, instantly visible effect).
Open the console (`Ctrl+Shift+F1`) and type `/otherdash` to drop one at your feet.
"""

MOD_INFO = {"id": "other_dash_sword", "name": "Other Dash Sword", "version": "1.0.0",
            "dependencies": ["dcmod"]}

from dcmod import console, weapons
from stubs.tool.weap import DashSword

ITEM_ID = "OtherDashSword"


# 1. Behaviour: an ordinary Python subclass of the game's own weapon class.
class OtherDashSword(DashSword):
    def fixedUpdate(self) -> None:
        super().fixedUpdate()
        self.owner.addCells(10, None)


# 2. Registration: one call copies the Dash Sword's game data under a new id, sets the texts,
#    tells the game to build our class for that id, and puts the weapon in the normal loot pools.
weapons.define(
    ITEM_ID, base=OtherDashSword, data_from="DashSword",
    name="Other Dash Sword",
    description="Gives you 10 cells every frame. A test weapon from the hlmod tutorial.",
    flavor="Made with Python.",
)


# 3. A way to get one: the console command `/otherdash` drops it at the hero's feet.
@console.command("otherdash", "Drop an Other Dash Sword at your feet")
def drop_weapon() -> None:
    weapons.drop(ITEM_ID)
    console.log(f"Dropped {ITEM_ID}")
