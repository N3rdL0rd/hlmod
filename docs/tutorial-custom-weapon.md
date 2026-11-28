---
sidebar_position: 19.6
---

# Tutorial: a custom weapon

This is hlmod's version of DCCM's `SampleWeapon` tutorial: a new weapon,
`OtherDashSword`, that is a Dash Sword with a twist (here: +10 cells every
fixed update while equipped), registered with the game and droppable on
demand. The whole mod is one file, [`examples/other_dash_sword.py`](https://github.com/N3rdL0rd/hlmod/blob/main/examples/other_dash_sword.py), with no build step.

## The mod

```python
MOD_INFO = {"id": "other_dash_sword", "dependencies": ["dcmod"]}

import hlmod
from dcmod import console, data, weapons
from hlobj import HlEnum
from stubs.en.inter import ItemDrop
from stubs.pr import Game
from stubs.tool import InventItem
from stubs.tool.weap import DashSword

ITEM_ID = "OtherDashSword"

# 1. Game data: copy the Dash Sword's `item` and `weapon` rows under a new id.
data.clone_weapon("DashSword", ITEM_ID, item={"name": "Other Dash Sword"})

# 2. Behaviour: an ordinary Python subclass of the game's weapon class.
class OtherDashSword(DashSword):
    def fixedUpdate(self) -> None:
        super().fixedUpdate()
        self.owner.addCells(10, None)

# 3. Tell the game which class to build for our id.
@weapons.register(ITEM_ID)
def make_weapon(hero, item):
    return OtherDashSword(hero, item)

# 4. A way to get one: the console command `/otherdash` drops it at your feet.
@console.command("otherdash", "Drop an Other Dash Sword at your feet")
def drop_weapon():
    hero = Game.ME.hero
    kind = HlEnum.create(hlmod.type_index_for_name("tool.InventItemKind"), "Weapon", ITEM_ID)
    drop = ItemDrop(hero._level, hero.cx, hero.cy, InventItem(kind), True, None)
    drop.init()
    drop.onDropAsLoot()
    drop.dx = hero.dx
```

## Running it

Put the file in your mods directory, or keep it in its own folder and start
the game with `HLMOD_EXTRA_MODS=/path/to/folder` (see
[Developing outside the mods directory](./external-mods.md)). `dcmod` must be
installed.

## Testing it

1. Start a run (a new save begins in the Prisoners' Quarters; get past the
   intro so you control the hero).
2. Open the game's debug console with `Ctrl+Shift+F1`, type `/otherdash` and press
   Enter. An "Other Dash Sword" drops at your feet.
3. Pick it up and equip it in a weapon slot.
4. The cell counter climbs by 10 every fixed update while it is equipped, and
   it still swings like a Dash Sword. Unequip it and the counter stops.

Edit the file and restart (or use [`just dev`](./dev-loop.md)) to iterate.

## hlmod versus DCCM for this task

| | DCCM `SampleWeapon` | hlmod |
|---|---|---|
| Toolchain | .NET 10 SDK, MDK NuGet package, `install.ps1`, a `.csproj`, a compile step per change | none; one `.py` file, hot reload |
| Files | `SimpleMod.cs`, `OtherDashSword.cs`, `Hook_WeaponCreate.cs`, `.csproj`, `data.cdb`, `res.pak` | 1 file (about 50 lines) |
| Registering the weapon | write a hook on `tool.$Weapon.create` yourself, keep a `Dictionary` of factories, and enable it | `@weapons.register("Id")` |
| Game data | ship a **complete modified `data.cdb`** (3.9 MB) inside a `res.pak` built with `DCCMTool`; two mods editing it conflict, so merging is a separate tool step | `data.clone_weapon(...)`: a patch applied as the game reads the file, so mods compose |
| Subclassing a game class | C# subclass, plus an `IHxbitSerializable<object>` stub so saves keep working | Python subclass; no serialization stub needed |
| Nullable/by-ref params | `new Ref<bool>(ref flag)` | `None` |
| Strings | `.AsHaxeString()` everywhere | plain `str` |
| Trigger | `user32.GetAsyncKeyState` P/Invoke, so Windows only | a `dcmod.console` command, any platform |
| Platform | Windows (Linux experimental) | Linux and Windows |

Where hlmod is **harder**, honestly:

- **Discoverability.** Names come from the generated stubs and from decompiling
  the game (`stubs/tool/weap/DashSword.pyi`, crashlink). DCCM's compiled
  proxies give IntelliSense with real types; hlmod's stubs type many
  parameters as opaque (`_T83 | None`), so you learn what `InventItem` takes by
  reading the stub or the game's code.
- **Optional primitives are mostly free.** Plain `None` means "use the
  default", and a plain `bool`/`int`/`float` is boxed for you when the
  parameter is a defaulted primitive or `Null<T>` (see `dcmod.menu`). Only a real
  by-reference `hl.Ref<T>` parameter still needs a hand-built `HlRef`.
- **Python subclasses of native classes are newer ground** than C# subclasses.
  Overrides of methods Haxe inlined cannot be intercepted, and a mistake in
  one surfaces as a Python traceback inside the game rather than a compile
  error.
- **Assets.** A weapon with its own art or sounds needs files in the game's
  resource tree: `heaps.add_overlay_dir` for loose files, or `heaps.pak` /
  `tools/res.py` to build a `.pak`. Easier than DCCM's whole-file `data.cdb`
  approach, but no more automatic.
