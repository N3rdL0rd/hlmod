---
sidebar_position: 19.64
---

# dcmod: the Mods menu and pause-menu buttons

`dcmod.menu` gives every mod a page in the game's options menu and buttons in
the pause menu, with no widget code.

```python
from dcmod import menu

@menu.page("My Mod", description="Everything My Mod can do")
def my_page(page):
    page.toggle("Cheats", lambda: cfg["cheats"], lambda on: cfg.__setitem__("cheats", on),
                description="Makes everything easy.")
    page.button("Reset stats", reset_stats)
    page.separator("Advanced")
    page.label("Changes apply on the next run.")
    page.slider("Volume", lambda: cfg["volume"], lambda v: cfg.__setitem__("volume", v), 0, 100, step=5)
    page.choice("Mode", ["easy", "hard"], lambda: cfg["mode"], lambda v: cfg.__setitem__("mode", v))
    page.color("Tint", lambda: cfg["tint"], lambda rgb: cfg.__setitem__("tint", rgb))

menu.pause_button("My Mod: say hello", say_hello)
```

## Options > Mods

`Options > Mods` (one extra entry at the bottom of the main options page; it
only appears when some mod registered a page) lists every page by title and
description. Choosing one opens it. **Back** (Escape, the gamepad's back button
or the mouse) goes from a page to the list and from the list to the main options
page; keyboard and gamepad navigation, scrolling and the slide animation are the
game's own, because the page is built from the game's own widgets inside the
game's own options screen. It works from the title screen and from the pause
menu alike.

The page function runs **every time the page is opened**, so `get()` callbacks
always show the current state. Rows:

| call | row |
|---|---|
| `page.toggle(label, get, set, description=None)` | on/off switch; `get()` is read when the page opens, `set(new_state)` runs on every flip |
| `page.button(label, on_click, description=None)` | calls `on_click()` |
| `page.slider(label, get, set, minimum, maximum, step=None, integer=None, percent=False, show_value=True, description=None)` | the game's slider (see below) |
| `page.choice(label, options, get, set, description=None)` | the game's arrow selector (see below) |
| `page.radio(label, options, get, set, description=None)` | a single-choice list, one row per option (see "Radio rows") |
| `page.color(label, get, set, description=None, enabled=None)` | the game's colour row: hue, saturation and value sliders (see below) |
| `page.keybind(label, action, default_key=None, default_pad=None, keyboard=True, gamepad=None, description=None)` | rebinding row(s) for the mod's own action (see "Keybind rows") |
| `page.label(text)` | a line of plain text |
| `page.separator(title="")` | a heading, or just a gap |

There is no text or number input: the game's options have no such widget
and dcmod does not fake one.
Callbacks that
raise are logged and never reach the game's UI code; a page function that
raises shows "This page failed to build". Labels, descriptions and titles are
plain strings (shown as given) or `lang.key("KEY", default="English")`, resolved
in the game's current language each time the page is built; see "Localising your
mod" in [dcmod](./dcmod.md). `settings_page(..., key_prefix="MY_SETTING_")` makes
toggle labels and descriptions translatable (dcmod's own page does).

Pages belong to the mod that registered them and disappear when it unloads.
`menu.add_page(title, function, description=None)` is the non-decorator form and
returns the `Registration`.

### Sliders, selectors and colours

All three are the game's own widgets (the ones Options > Accessibility and
Video use), so look, mouse dragging, left/right on keyboard and gamepad, and
selection highlighting are the game's. Every callback is guarded like the other
rows. The value `get()` returns is read when the page is built.

* **`slider`** calls `set(value)` on every move with a value inside
  `minimum..maximum`, snapped to `step` (default 1 for integer ranges, a
  twentieth of the range otherwise). `integer` defaults to "all of minimum,
  maximum, step are ints" and hands `set` an `int`; otherwise a float without
  float noise. The game counts steps from 0, so choose a `step` that divides
  `minimum`. The value is printed after the label: `percent=True` shows
  `value * 100` + "%" (for 0..1 ranges), otherwise the number
  (`show_value=False` hides it). The widget has no subtitle: `description` goes on a
  plain line below it.
* **`choice`** takes a list of values, a list of `(value, label)` pairs, or a
  dict `{value: label}`. Labels may be `lang.key`s; plain values are shown with
  `str`. `set` receives the value, never an index. A current value that is not
  among the options shows the first entry (nothing is written until the player
  changes it). This is the game's left/right arrow selector, not a popup list.
* **`color`** takes `0xRRGGBB`. The game's colour row starts with an on/off
  checkbox that shows or hides the three sliders; pass `enabled=(get_enabled,
  set_enabled)` to make it a real setting, otherwise the box is always on.
  Changing the colour also makes the game save its own options file.

Module-level `menu.slider(...)`, `menu.choice(...)` and `menu.color(...)` add
the same rows to the calling mod's page and return a `Registration`.

### Radio rows

`page.radio(label, options, get, set, description=None)` shows every option as
its own row with a filled or empty radio button, the current one filled: the game's
radio rows, as on its Video page. `options` is a list of values, a list of
`(value, label)` pairs or a dict, exactly as for `choice` (labels may be `lang.key`s);
`set` receives the value, never an index, and only when the player picks a row other than
the current one. `label` becomes a heading above the rows (leave it empty for none) and
`description` a line under it. After a pick the game rebuilds the page, so `get()` is
read again and shows the truth even if `set` refused the value. A current value that is
not among the options marks no row.

**`radio` or `choice`?** Use `radio` for a handful of options (up to about six) where the
player benefits from seeing them all, or whose labels are long, such as a difficulty or a
mode. Use `choice` (left/right arrows) for longer lists or on a crowded page: it
always costs one row, while `radio` costs one per option plus the heading. Each radio
pick makes the game re-apply its volume, display mode and language settings
(no visible effect when nothing else changed); `choice` does not.

Module-level `menu.radio(...)` adds the same rows to the calling mod's page.

### Keybind rows

```python
from dcmod import events, keys, menu

menu.keybind("Open panel", "open_panel", default_key=112, default_pad=2)   # F1 / pad button 2

@events.hero_update.listen()
def tick(hero):
    if keys.is_pressed("open_panel"):
        open_panel(hero)
```

`menu.keybind(label, action, *, default_key=None, default_pad=None, keyboard=True,
gamepad=None, description=None)` declares a mod-owned action `action` (any string,
unique within the mod) and adds a **keyboard row** and, when `default_pad` is given (or
`gamepad=True`), a **gamepad row** to the mod's page (`page.keybind(...)` inside a page
function does the same). The subtitle of each row shows the current binding
(`Keyboard: F1`, `Gamepad: Button 2`, `not bound`) and, when something else already uses
it, `(also: Jump, Dodge, othermod/action)`. Choosing the row shows `Press a key... (Esc
cancels, Backspace clears)`; the next key, or for the gamepad row the next button,
becomes the binding. **Escape cancels** and nothing changes; Backspace and Delete unbind
(an unbound action stays unbound, the default does not come back; `keys.reset(action)`
restores it). Leaving the screen or unloading the mod mid-capture cancels too.

`dcmod.keys` (everything takes `mod=` to name another mod's id; the default is the calling mod):

| call | does |
|---|---|
| `keys.register(action, *, label=None, default_key=None, default_pad=None)` | declares an action without a menu row (returns a `Registration`; `menu.keybind` does this for you) |
| `keys.is_pressed(action)` / `keys.is_down(action)` | the bound key or pad button went down this frame / is held; `False` when unbound and while the player is rebinding |
| `keys.binding(action)` | `Binding(key, pad)`, the codes now in force |
| `keys.set_binding(action, key=..., pad=...)` / `keys.reset(action)` | change from code (a code binds, `None` unbinds) / back to the defaults |
| `keys.key_name(code)` | a key's display name |

Keys are `hxd.Key` codes (letters are the upper-case ASCII code: `K` is 75; `F1`..`F12` are
112..123; arrows 37..40; Space 32; the numpad 96..111; mouse buttons 0..4). Gamepad
buttons are the game's ids (0, 1, 2, 3, 6, 7, 8, 9, 4, 5, 11, 10; the
row shows them as `Button N`, because the game gives them no text name). Call `is_pressed`
and `is_down` from `events.frame` or `events.hero_update`: they read `hxd.Key` and the
controller (`padIsPressed`/`padIsDown`) at the time they are called.

**Persistence.** The choice is saved per mod through `modcore.storage` in
`<data dir>/<mod id>/keybinds.json` (`{"keys": {action: code}, "pads": {action: code}}`;
`null` is "unbound"), written when the mod unloads or the game exits. The game's own
options file and `BindingProfiles` are never touched, so a rebind cannot break the
game's bindings or survive an uninstalled mod. A malformed value reads as the default.

**Conflicts.** The warning compares the chosen key or button with the controller's live
`BindingProfiles` (so the player's own rebinds count; the game's 38 actions in
`keys.GAME_ACTIONS`, shown as "Jump", "Map down", ...) and with every other mod's action. It
is only a warning: the row still binds it, and both actions will fire. The default
keyboard layout uses most letters (`K` is "Map down" and "Cam
down", `F` "Heal", Esc "Menu" and "Cancel", Space "Jump" and "Validate"), so pick
keys on F-keys or the numpad when in doubt. Gating on the pause menu
(`Game.ME.paused`) or on text input is up to the mod; `is_pressed` is only silenced while the
options screen is capturing a key.

Implementation notes for contributors: [dcmod menu internals](./contributing/dcmod-menu-internals.md).

Limits: one binding per keyboard and gamepad per action (the game's rows have three
keyboard slots); no modifier combinations; mouse buttons 0-4 can be chosen as "keys" because
the game's list includes them; the gamepad button is a number, not an icon; no release
events (poll `is_down`).


### `menu.button` and `menu.toggle`

The one-row calls put their rows on a page named after the
calling mod (its `MOD_INFO["name"]`, else its id) not on the main options
page. Each returns a `Registration` that removes the row.

### Settings pages

```python
menu.settings_page("My Mod", my_settings)
```

adds a page with one row per setting of an object built like
`dcmod.settings.Settings` (class attributes with a `default`, a `doc` and
optional metadata). The row follows the setting:

| setting | row |
|---|---|
| `bool` | toggle |
| `choices=[...]` (values, `(value, label)` pairs or a dict), any type | arrow selector; with `style="radio"` a single-choice list |
| `int` with `color=True` | colour row (`0xRRGGBB`) |
| `int` or `float` with `minimum=` and `maximum=` (optional `step=`) | slider; an `int` setting stays an `int` |
| anything else (free text, unbounded numbers) | left out: nothing in the game can type them |

```python
class Mine(Settings):
    cheats = _Setting(False, "Makes everything easy.")
    volume = _Setting(30, "Master volume.", minimum=0, maximum=100, step=5)
    mode = _Setting("hard", "Difficulty.", choices={"easy": "Easy", "hard": "Hard"})
    tint = _Setting(0x336699, "Accent colour.", color=True)
```

With `style="radio"` the selector becomes a single-choice list (see "Radio rows"):

```python
    mode = _Setting("hard", "Difficulty.", choices={"easy": "Easy", "hard": "Hard"}, style="radio")
```

`style` is `None`/`"arrows"` (the default) or `"radio"`; it only matters with `choices=`.

The label is the attribute name ("remove_news" shows as "Remove news"), the
description is `.doc`, and changes are written straight to the attribute (for
dcmod that is `hlmod.toml`, saved at exit). `exclude=("name", ...)` leaves more
out.

dcmod's own page ("dcmod") is made this way. It lists its boolean settings
(`ingame_logs`, `custom_build_text`, `remove_news`, `hide_controller_warning`,
`skip_logos`, `block_score_submission`, `game_debug_commands`) and the colour of mods' debug messages
(`log_color`), and omits `predictable_stamp`** (on the wrong game
build the game rejects its own `res.pak` and cannot start). Some settings are
read at startup, so a change may only apply after a restart.

## Pause menu

`menu.pause_button(label, on_click)` adds a button to the pause menu of the
normal hero and of Richter, just above "Retry". Mouse, keyboard and gamepad all
work (it is a regular menu entry). `on_click()` runs with the pause
menu still open; close it yourself if the action needs the game running. The
returned `Registration` removes the button from menus built afterwards; mod
unload does so too. Pause menus that are already open keep their buttons.
