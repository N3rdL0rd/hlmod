# {mod_id}

A Dead Cells mod showing the three ways to react to game code, targeting
`{install_path}`. It needs `dcmod` installed in that game.

* `@hook(Hero.heal)` wraps the call: it may change the arguments, skip the
  original, or change the result. Hooks are **safe by default**: if your
  callback raises, the error is logged with the mod id and the call carries on
  as if you had not interfered. Use `safe=False` only when a failed hook must
  stop the call. An exception thrown by the *rest of the chain* (the game or
  another mod) always propagates.
* `@postfix_hook(Hero.heal, optional=True)` runs after the call with its result
  (`None` here) and the original arguments. `optional=True` turns "this game
  build has no such function" into a logged skip instead of a startup error.
* `@events.hero_damaged.listen()` subscribes to a dcmod event; a listener that
  raises is logged and never reaches the game.

Hook names come from the generated stubs (`stubs/en/Hero.pyi`); `Hero.heal` is
a method reference, so your editor type-checks the hook's signature.

{common}
