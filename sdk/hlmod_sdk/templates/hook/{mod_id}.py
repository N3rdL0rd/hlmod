MOD_INFO = {
    "id": "{mod_id}",
    "name": "{mod_title}",
    "version": "0.1.0",
    "description": "Hook, postfix patch and event subscriber examples.",
    "dependencies": ["dcmod>=0.2"],
}

from dcmod import events
from modcore import HookContext, get_logger, hook, postfix_hook
from stubs import Entity
from stubs.en import Hero

log = get_logger("{mod_id}")


# Around hook. `safe` defaults to True: if this function raises, the error is
# logged and the game's own call runs as if we were not here. Pass safe=False
# to make a failure stop the call instead.
@hook(Hero.heal, safe=True)
def heal_a_bit_more(ctx: HookContext[[Hero, int], None], hero: Hero, amount: int) -> None:
    ctx.call_next(hero, amount + 1)  # call_next runs the rest of the chain, then the game


# Postfix: runs after the call; `result` is what it returned (None for heal).
# optional=True: a game build without this function disables only this hook.
@postfix_hook(Hero.heal, optional=True)
def after_heal(result: None, hero: Hero, amount: int) -> None:
    log.info("healed by %s", amount)


# Event subscriber: dcmod publishes what happens inside a run.
@events.hero_damaged.listen()
def on_damaged(hero: Hero, amount: int, source: Entity | None) -> None:
    log.info("hero took %s damage", amount)
