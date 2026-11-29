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

## The game's own debug commands

The game registers cheat commands only in debug mode, which dcmod cannot switch on through the game's own debug option (that option also skips the title screen, disables the autosave on level change, changes starting equipment and shows a debug HUD). dcmod registers the commands itself instead.

Set `game_debug_commands = true` in the `[dcmod]` table of `hlmod.toml` (or the "Game debug commands" row of the dcmod options page) and restart: the commands below appear in the game's `/help` and complete with <kbd>Tab</kbd> like any other. Default **off**.

Caveats:

- The commands change real run and save state. The game keeps no "cheated" marker:
  achievements and the run statistics sent to the game's server are **not**
  gated on them (only the game's own mods, training and custom games are). While
  the setting is on, `block_score_submission` is forced on (a warning is printed
  at startup), so no leaderboard score is sent; the other two are your risk.
- The game's own `game <seed>` fails in this setup, so dcmod replaces it; see [`game [seed]`](#game-seed) below.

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

With `game_debug_commands` on, `game [seed]` starts the run that the title screen's New game starts, so the title screen, the autosave on level change, the starting equipment and the HUD are all the normal ones. A given seed applies to that one run only; a launch that fails leaves no seed behind.

```
/game            -> Starting a new run (random seed)       (the game's behaviour without a seed)
/game 31337      -> Starting a new run with seed 31337
/game abc        -> /game: seed: 'abc' is not an integer
usage: /game [seed:int]
```

The seed is a 32-bit integer. A seed gives the same level layout the way daily runs do; whatever depends on player input or real-time events still differs
from run to run.

## Mirroring logs into the console

Set `mirror_logs_to_console = true` in the `[dcmod]` table of `hlmod.toml` (default
`false`, effective immediately) to show everything logged through
`modcore.get_logger()` (the `hlmod.*` loggers) in the in-game console too,
coloured by level. The mirroring stops when `dcmod` unloads or reloads.

## How it works

The game's own console cannot express flags, variadics, `--options` or custom usage text, and has no tab completion. dcmod keeps its own command table and parser, and takes over command dispatch, help and <kbd>Tab</kbd> for the console. A line naming one of your commands is parsed and run by dcmod and added to the console's history; anything else goes to the game.
