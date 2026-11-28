---
sidebar_position: 19.81
---

# dcmod: console commands

Dead Cells has a built-in debug console (`Ctrl+Shift+F1`). `dcmod.console` lets a
mod add commands to it with almost no code: the function signature *is* the
syntax.

```python
from dcmod import console

@console.command("give", "Give the hero an item", aliases=("g",))
def give(item: str, count: int = 1, *, loud: bool = False):
    ...
```

```
/give Sword            -> give("Sword")
/g Sword 3 --loud      -> give("Sword", 3, loud=True)
/give                  -> /give: missing <item>
                          usage: /give <item:str> [count:int=1] [--loud]
```

The command is listed in the game's `/help`, completes with <kbd>Tab</kbd>, and
disappears when the mod that registered it unloads.

## Registering

| | |
|---|---|
| `@console.command(name=None, help="", *, aliases=())` | decorator. `name` defaults to the function name; `help` defaults to the first docstring line and may be a `lang.key(...)` (resolved when `/help` prints it). The function is returned unchanged. |
| `console.add_command(name, function, help="", aliases=()) -> Registration` | the same without a decorator; close the `Registration` to remove the command early. |
| `console.log(text, color=None)` | print a line to the in-game console (and the terminal). |
| `console.run(line)` | run a command line as if typed (including the game's own commands). |

A command that returns something other than `None` has `str(result)` printed.
Registering a name or alias that is already taken raises `ValueError` naming the
mod that owns it. Commands run with their owner mod active, so
`modcore.get_logger()`, `storage` and registrations inside a command attribute to
the right mod. If the command raises, the error is logged and printed to the
console; the game never sees it.

## Argument syntax from the signature

| Parameter | Typed as |
|---|---|
| `name: str`, `n: int`, `x: float` | a word. `int` also accepts `0x1F`. |
| `flag: bool` (positional) | `true/false`, `yes/no`, `on/off`, `1/0`; shown in usage as `<flag:true\|false>`, so it is not mistaken for a `--flag`. Declare it keyword-only (`*, flag: bool = False`) to get `--flag`. |
| `mode: MyEnum` | a member name (case-insensitive; `-` and `_` are equal) or its value. |
| `kind: Literal["a", "b"]` | one of the listed values. |
| `x: Optional[int] = None` | as `int`, or `none`/`null` for `None`. |
| `*names: str` | any number of trailing words, each converted. |
| `*, loud: bool = False` | the flag `--loud` (and `--no-loud`; `--loud=false` also works). |
| `*, speed: float = 1.0` | the option `--speed 2.5` (or `--speed=2.5`). No default makes it required. |

Unannotated parameters take their type from the default (`count=3` is an `int`),
otherwise `str`. Unsupported annotations raise `TypeError` when the command is
registered, not when someone types it. Options may appear anywhere; `--` ends
option parsing, and a quoted word is never an option.

Wrong input never reaches Python as a `TypeError`. The console prints the reason
and the usage line instead:

```
/give a b
/give: count: 'b' is not an integer
usage: /give <item:str> [count:int=1] [--loud]
```

Usage notation: `<name:type>` required, `[name:type=default]` optional,
`[name:type...]` variadic, `[--flag]`, `[--option <type=default>]`.

### Tokenizer

Words are split on whitespace. A word that *starts* with `"` or `'` (or follows an
`=`) is quoted and may contain spaces; a quote only closes when followed by
whitespace or the end of the line, so `/say 'don't stop'` works. Quotes and
apostrophes inside a word are ordinary characters (`/say don't`). `\x` escapes a
character (`\ `, `\"`, `\\`). An unclosed quote never raises: the rest of the
line becomes one argument and the console says so.

## Help and completion

- `/help` lists the game's commands followed by yours, as
  `/give|g <item:str> [count:int=1] [--loud] : Give the hero an item`.
  `/help give` (or `/help g`) shows one command.
- <kbd>Tab</kbd> completes command names (yours and the game's), then argument
  values for `Enum`, `Literal` and `bool` parameters, and `--option` names after
  `--`. A unique match is completed; several matches complete the common prefix
  and are listed.

Both are implemented on top of the dispatch hook on `h2d.Console`; see "How it
works" for why the game's own `addCommand` is not used.

## The game's own debug commands

The game registers only `cls`, `gpu`, `pad`, `memorydump`, `toggleUI`, `flags`,
`inv`, `gif`, `market`, `version`, `rtprofile`, `steam` and `lockItem` by default.
Its cheat commands are added by `ui.Console.activateDebug()`, which the game calls
only when its private `Options.debug` field is non-null. That field is always
reset to null on load, and setting it would also skip the title screen, disable
the autosave on level change, change starting equipment and show a debug HUD, so
dcmod calls `activateDebug()` itself instead.

Set `game_debug_commands = true` in the `[dcmod]` table of `hlmod.toml` (or the
"Game debug commands" row of the dcmod options page) and restart: the commands
below are registered through the game's own `addCommand`, so they appear in the
game's `/help` and complete with <kbd>Tab</kbd> like any other. Default **off**.

Caveats:

- The commands change real run and save state. The game keeps no "cheated" marker:
  achievements and the run statistics sent to the game's server are **not**
  gated on them (only the game's own mods, training and custom games are). While
  the setting is on, `block_score_submission` is forced on (a warning is printed
  at startup), so no leaderboard score is sent; the other two are your risk.
- The game's own `game <seed>` writes `Options.debug.seed`, which stays null, so it would fail with a
  null access; dcmod replaces it, see [`game [seed]`](#game-seed) below.

| Command (aliases) | Does |
|---|---|
| `save` | Save |
| `load` | Load |
| `goto <cx> <cy>` | Set hero position |
| `gold [n]` | Add hero money (default 10000000) |
| `debt [n]` | Add hero debt |
| `cells [n]` (`c`, `cell`) | Add cells (default 500) |
| `game [seed]` | Starts a new run, with a specific seed if given (dcmod's replacement, see below) |
| `resetBuild` (`rb`) | Reset tiers/itemLevels/affixes |
| `tiers <b> [t] [s]` (`t`, `tier`) | Set hero tiers |
| `chkTier` (`ct`, `ctier`) | Test tiers |
| `perk` (`perks`, `p`) | Open perk menu |
| `ilevel <v>` (`il`, `ilvl`) | Set equipment levels |
| `life [v]` | Set hero life |
| `curse [v]` | Add curse to hero |
| `tourist` | Hero cannot be target |
| `btts` | Back to title screen |
| `resetTutorial` | Resets the tutorial |
| `testCooldown <n> <t>` (`testCd`) | Test x numbers of cooldowns at the same time |
| `anim <n> [s] [dur]` | Play a hero animation |
| `toggleAllCursedLevels` | All next levels will be cursed |

### `game [seed]`

The game's `game` command is `Main.options.debug.seed = seed; options.save(); Main.launchGame(LaunchMode.Debug(...))`.
`Options.debug` is the only thing that carries the seed: `Main.initGame` reads
`options.debug.seed` (only for `LaunchMode.Debug`, `useDebug` true) into the local `seed` it hands to
`User.newGame(seed, level, ...)`, which builds the run's `GameData` (`gameSeed`, from which the level
generator and loot random streams are seeded). With dcmod's `options.debug == null` the original fails.

With `game_debug_commands` on, dcmod registers its own `game` command (through its console, which is
consulted before the game's table, so it wins for this name). `options.debug` stays null; the command

* starts the run the title screen's New game starts, `Main.launchGame(LaunchMode.NewGame(false, false), null, null)`
  (the arguments the game's own `game` passes for the transition), so the title screen, the autosave on level
  change, the starting equipment and the HUD are all the normal ones;
* remembers the seed for the one `User.newGame` call that follows; a hook on `User.newGame` swaps its
  random seed for the remembered one, once (`dcmod.debug.override_seed`). Nothing else in the game reads
  the seed, and a launch that fails leaves no seed behind.

```
/game            -> Starting a new run (random seed)       (the game's behaviour without a seed)
/game 31337      -> Starting a new run with seed 31337
/game abc        -> /game: seed: 'abc' is not an integer
usage: /game [seed:int]
```

Live check (real game, `game_debug_commands` on): `/game 31337` printed `Starting a new run with seed 31337`,
the game logged `New game with seed : 31337` and `Generate level PrisonStart with level seed 31337`,
`Game.ME.data.gameSeed` read back 31337 and `Main.ME.options.debug` was still null.

The seed is a 32-bit integer. A seed gives the same level layout the same way the game's own
`game <seed>` and daily runs do; whatever depends on player input or real-time events still differs
from run to run.

## Mirroring logs into the console

Set `mirror_logs_to_console = true` in the `[dcmod]` table of `hlmod.toml` (default
`false`, effective immediately) to show everything logged through
`modcore.get_logger()` (the `hlmod.*` loggers) in the in-game console too,
coloured by level. The handler is attached to the `hlmod` logger by `dcmod` and
removed when `dcmod` unloads or reloads.

## How it works

`ui.Console` (a subclass of Heaps' `h2d.Console`) has `addCommand(name, help,
args, callback)`, `showHelp` and `handleCommand`. The game parses arguments itself
from a fixed list of `{name, type, opt}` records (`AString`, `AInt`, `AFloat`,
`ABool`, `AEnum`), which cannot express flags, variadics, `--options` or custom
usage text, and it has no tab completion at all. (Registering through `addCommand` does work from Python, with a `hlmod.make_callback` closure and an `args` array borrowed from an existing command, but the game then ignores extra words and hands the callback no raw line.) So `dcmod` keeps its own table and
hooks three methods:

- `h2d.Console.handleCommand`: a line naming one of our commands is parsed and run
  by us (and added to the console's history); anything else falls through.
- `h2d.Console.showHelp`: after the game's list, or instead of it for one of our
  commands, our help lines are printed.
- `h2d.Console.handleKey`: <kbd>Tab</kbd> runs completion.

The pure-Python parts (tokenizer, signature specs, usage, completion candidates)
live in `dcmod/_console_args.py` and are unit tested in
`tests/framework/test_dcmod_console.py`.
