---
sidebar_position: 7
---

# REPL

Setting `HLMOD_REPL_PORT` starts an interactive Python session on a TCP socket, running inside the game for as long as the game is alive, to poke at a live process without restarting it.

```sh
HLMOD_REPL_PORT=4711 hl game.hl
```

Connect with anything that speaks raw TCP - `nc 127.0.0.1 4711` - and you get a prompt:

```
$ nc 127.0.0.1 4711
hlmod REPL. Type Python, or one of: help, mods, hooks, skipped.
>>> 1 + 1
2
>>> import hlmod
>>> hlmod.gc_stats()
{'total_allocated': 41823744, 'allocation_count': 128841, 'current_memory': 52428800}
```

The server runs on its own thread, started after mods finish loading, so the prompt works while the game runs. An idle prompt costs nothing.

## The prompt

Each connection gets its own persistent namespace, which behaves like `python3 -i`:

- Expressions auto-print their `repr()`.
- Multi-line blocks (`def`, `if`, `for`, ...) buffer across lines and wait for the blank line that closes them, with a `... ` continuation prompt in the meantime.
- Uncaught exceptions print a traceback and land you back at the prompt - they don't drop the connection.
- `exit()`/`quit()` are declined; disconnecting is how you leave.

A REPL script or `scheduler.next_tick` callback never throws into the game: the REPL prints the traceback and the scheduler logs the failure and carries on. Only errors in code that Haxe itself calls (unsafe hooks, overrides, callbacks) follow the [uncaught-error policy](./known-issues.md#uncaught-python-errors-inside-the-game).

Two connections never share state: `x = 1` assigned in one is a `NameError` in another. A connection's namespace is discarded when it closes.

A handful of shorthand commands are checked before a line is handed to the interpreter, for the things you'd otherwise have to `import` modcore internals to see:

| Command | Shows |
| --- | --- |
| `help` | The list of shorthand commands |
| `mods` | Every loaded mod with its version, lifecycle state, dependencies and the versions they resolved to; then every mod skipped at startup with the reasons |
| `hooks` | Every registered native hook: function index, priority, owning mod, and the callback itself |
| `skipped` | Every `optional=True` hook that was skipped because its target is missing or unhookable: owning mod, target, reason |

```
>>> mods
modcore 0.2.0 [loaded] deps=[] resolved={}
my_weapon_mod 1.0.0 [loaded] deps=['modcore'] resolved={'modcore': '0.2.0'}
old_pack 0.1.0 [skipped]
    - needs dcmod>=0.5 but dcmod 0.2.0 is installed; update dcmod
>>> hooks
findex=1042 priority=0 owner=my_weapon_mod callback=<function on_create at 0x7f2b1c0a5da0>
```

## Security posture

The REPL binds to `127.0.0.1` only, and there is no option to expose it more broadly. It runs arbitrary Python inside the game process with no authentication beyond being able to open a TCP connection to the machine. Without `HLMOD_REPL_PORT` the listener never starts.

## Shutdown

Closing the game while a REPL client is connected does not hang: the listening and client sockets are closed during shutdown, waiting at most two seconds. An idle client left connected is disconnected.
