"""Hooks that publish the richer game events (see `dcmod.events`)."""
from __future__ import annotations

from typing import Any

from modcore import HookContext, hook
from . import events


def _same(a: Any, b: Any) -> bool:
    # Every native value arrives wrapped in a fresh Python proxy, so `==`
    # compares proxies; the native address is the identity.
    return a._hlmod_ptr.ptr == b._hlmod_ptr.ptr


# -- hero ---------------------------------------------------------------------

_placing: Any = None          # hero waiting for its first `hero_update`
_placing_sub: Any = None      # the one-shot `hero_update` subscription


def _stop_placing() -> None:
    global _placing, _placing_sub
    _placing = None
    if _placing_sub is not None:
        _placing_sub.close()
        _placing_sub = None


def _on_update_placing(hero: Any) -> None:
    if _same(hero, _placing):
        placed = _placing
        _stop_placing()
        events.hero_placed.emit(placed)


@events.hero_ready.listen()
def _hero_awake(hero: Any) -> None:
    # Subscribe to `hero_update` only until the hero is placed, so a finished
    # level costs nothing per frame.
    global _placing, _placing_sub
    _placing = hero
    if _placing_sub is None:
        _placing_sub = events.hero_update.subscribe(_on_update_placing)


@events.hero_dispose.listen()
def _hero_gone(hero: Any) -> None:
    if _placing is not None and _same(hero, _placing):
        _stop_placing()


@hook("en.Hero.onDamage", optional=True, safe=True)
def hook_hero_on_damage(context: HookContext[[Any, Any], None], this: Any, attack: Any) -> None:
    context.call_next(this, attack)
    events.hero_damaged.emit(this, attack.inflictedDmg, attack.source)


@hook("en.Hero.heal", optional=True, safe=True)
def hook_hero_heal(context: HookContext[[Any, int], None], this: Any, amount: int) -> None:
    before = this.life
    context.call_next(this, amount)
    gained = this.life - before
    if gained > 0:
        events.hero_healed.emit(this, gained)


@hook("en.Hero.onDie", optional=True, safe=True)
def hook_hero_on_die(context: HookContext[[Any], None], this: Any) -> None:
    if not this.onDieDone:
        events.hero_died.emit(this)
    context.call_next(this)


# -- mobs ---------------------------------------------------------------------

@hook("en.Mob.init", optional=True, safe=True)
def hook_mob_init(context: HookContext[[Any], None], this: Any) -> None:
    first = not this.initDone
    context.call_next(this)
    if first and this.initDone:
        events.mob_spawned.emit(this)


@hook("en.Mob.onDamage", optional=True, safe=True)
def hook_mob_on_damage(context: HookContext[[Any, Any], None], this: Any, attack: Any) -> None:
    context.call_next(this, attack)
    events.mob_damaged.emit(this, attack.inflictedDmg, attack.source)


@hook("en.Mob.onDie", optional=True, safe=True)
def hook_mob_on_die(context: HookContext[[Any], None], this: Any) -> None:
    if not this.onDieDone:
        attack = this.lastAtkData
        events.mob_killed.emit(this, attack.source if attack is not None else None)
    context.call_next(this)


# -- items and loot -----------------------------------------------------------

_picking = 0   # `applyItemPickEffect` re-enters itself; report only the outermost call


@hook("en.Hero.applyItemPickEffect", optional=True, safe=True)
def hook_hero_apply_item_pick(context: HookContext[[Any, Any, Any], None], this: Any, source: Any,
                              item: Any) -> None:
    global _picking
    _picking += 1
    try:
        context.call_next(this, source, item)
    finally:
        _picking -= 1
    if _picking == 0:
        events.item_picked_up.emit(this, item, source)


@hook("en.Loot.pickUp", optional=True, safe=True)
def hook_loot_pick_up(context: HookContext[[Any, Any], None], this: Any, hero: Any) -> None:
    events.loot_picked_up.emit(hero, this)
    context.call_next(this, hero)


@hook("en.inter.ItemDrop.init", optional=True, safe=True)
def hook_item_drop_init(context: HookContext[[Any], None], this: Any) -> None:
    first = not this.initDone
    context.call_next(this)
    if first and this.initDone:
        events.item_dropped.emit(this)


@hook("en.$Loot.create", optional=True, safe=True)
def hook_loot_create(context: HookContext[[Any, Any, int, int], Any], kind: Any, level: Any, cx: int,
                     cy: int) -> Any:
    loot = context.call_next(kind, level, cx, cy)
    if loot is not None:
        events.loot_spawned.emit(loot)
    return loot


# -- levels -------------------------------------------------------------------

_active_level: Any = None   # the level `level_entered` last announced


def _level_id(level: Any) -> str:
    return level.map.id


def _leave(level: Any) -> None:
    global _active_level
    if _active_level is not None and _same(level, _active_level):
        _active_level = None
        events.level_left.emit(level, _level_id(level))


@hook("pr.Level.resume", optional=True, safe=True)
def hook_level_resume(context: HookContext[[Any], None], this: Any) -> None:
    global _active_level
    context.call_next(this)
    if _active_level is not None:
        _leave(_active_level)
    _active_level = this
    events.level_entered.emit(this, _level_id(this))


@hook("pr.Level.hide", optional=True, safe=True)
def hook_level_hide(context: HookContext[[Any], None], this: Any) -> None:
    _leave(this)
    context.call_next(this)


@hook("pr.Level.onDispose", optional=True, safe=True)
def hook_level_dispose(context: HookContext[[Any], None], this: Any) -> None:
    _leave(this)
    context.call_next(this)
