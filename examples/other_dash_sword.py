"""Tutorial mod: a custom weapon, ported from DCCM's `SampleWeapon`.

`OtherDashSword` is a Dash Sword that gives the hero 10 cells every fixed
update while it is equipped (a deliberately silly, instantly visible effect).
Open the console (`Ctrl+Shift+F1`) and type `/otherdash` to drop one at your feet.
"""

MOD_INFO = {"id": "other_dash_sword", "name": "Other Dash Sword", "version": "1.0.0",
            "dependencies": ["dcmod"]}

import hlmod
from dcmod import console, data, weapons
from hlobj import HlEnum
from stubs.en.inter import ItemDrop
from stubs.pr import Game
from stubs.tool import InventItem
from stubs.tool.weap import DashSword

ITEM_ID = "OtherDashSword"


# 1. Game data: a copy of the Dash Sword's `item` and `weapon` rows under a new id.
data.clone_weapon(
    "DashSword", ITEM_ID,
    item={
        "name": "Other Dash Sword",
        "gameplayDesc": "Gives you 10 cells every frame. A test weapon from the hlmod tutorial.",
        "ambiantDesc": "Made with Python.",
    },
)


# 2. Behaviour: an ordinary Python subclass of the game's own weapon class.
class OtherDashSword(DashSword):
    def fixedUpdate(self) -> None:
        super().fixedUpdate()
        self.owner.addCells(10, None)


# 3. Tell the game which class to build for our item id.
@weapons.register(ITEM_ID)
def make_weapon(hero, item):
    return OtherDashSword(hero, item)


# 4. A way to get one: the console command `/otherdash` drops it at the hero's feet.
@console.command("otherdash", "Drop an Other Dash Sword at your feet")
def drop_weapon() -> None:
    hero = Game.ME.hero
    kind = HlEnum.create(hlmod.type_index_for_name("tool.InventItemKind"), "Weapon", ITEM_ID)
    drop = ItemDrop(hero._level, hero.cx, hero.cy, InventItem(kind), True, None)
    drop.init()           # the game crashes on an uninitialised drop
    drop.onDropAsLoot()
    drop.dx = hero.dx
    console.log(f"Dropped {ITEM_ID}")
