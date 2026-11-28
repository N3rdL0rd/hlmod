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
| `page.color(label, get, set, description=None, enabled=None)` | the game's colour row: hue, saturation and value sliders (see below) |
| `page.label(text)` | a line of plain text |
| `page.separator(title="")` | a heading, or just a gap |

There is no text or number input: the game's options have no such widget
(see "How the game builds options" below), and dcmod does not fake one.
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

### `menu.button` and `menu.toggle`

The older one-row calls still work. Their rows now go on a page named after the
calling mod (its `MOD_INFO["name"]`, else its id) instead of the main options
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
| `choices=[...]` (values, `(value, label)` pairs or a dict), any type | selector |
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

The label is the attribute name ("remove_news" shows as "Remove news"), the
description is `.doc`, and changes are written straight to the attribute (for
dcmod that is `hlmod.toml`, saved at exit). `exclude=("name", ...)` leaves more
out.

dcmod's own page ("dcmod") is made this way. It lists its boolean settings
(`ingame_logs`, `custom_build_text`, `remove_news`, `hide_controller_warning`,
`skip_logos`, `block_score_submission`, `game_debug_commands`) and the colour of mods' debug messages
(`log_color`), and deliberately **omits `predictable_stamp`** (on the wrong game
build the game rejects its own `res.pak` and cannot start). Some settings are
read at startup, so a change may only apply after a restart.

## Pause menu

`menu.pause_button(label, on_click)` adds a button to the pause menu of the
normal hero and of Richter, just above "Retry". Mouse, keyboard and gamepad all
work (the button is one of the menu's own `{t, inter, cb}` records, so the
game's navigation code treats it like any other). `on_click()` runs with the pause
menu still open; close it yourself if the action needs the game running. The
returned `Registration` removes the button from menus built afterwards; mod
unload does so too. Pause menus that are already open keep their buttons.

## How it works (for the curious)

* The options menu has a `ui.OptionsSection` enum with a parameterised
  `S_Mods(...)` case that the game uses for its Steam-workshop picker. Every
  page (and the list) is a fresh `S_Mods` value that dcmod recognises by
  identity; `Options.buildCurSection` is hooked to build those instead of
  `showMods`, `Options.isOnAModSection` reports `false` for them (otherwise
  closing would apply the workshop picker's state), and `OptionsBase.onQuit`
  returns from a page to the list.
* The pause buttons are built by converting a dynamic object to the record
  type of `pause.options` and inserting it with its `botMenu` text, then asking
  the pause menu to re-layout.

## How the game builds options

Researched from the Steam build's bytecode (`ui.OptionsBase`, `ui.Options`).
`ui.Options` is a subclass of `ui.OptionsBase`; each section (`showVideo`,
`showAccessibility`, ...) fills `scrollerFlow` with these builders, all methods
of `OptionsBase` (every `flow` argument is `scrollerFlow`; `ref<T>` parameters
are Haxe optionals that hlmod now boxes from plain values):

| builder | signature | callback |
|---|---|---|
| `addSimpleWidget` | `(title, subtitle, onValidate, textOffset, flow)` | `() -> Void` on Enter/click |
| `addToggleWidget` | `(title, subtitle, onVal, current, flow)` | `() -> Bool`: flips the state itself and returns the new one |
| `addRadioWidget` | `(title, subtitle, onVal, current, flow)` | `() -> Void` (used for language-style single choice) |
| `addListWidget` | `(title, subtitle, onUpdate, curEntry, entryCount, texts: Array<String>, offsetX, flow)` | `(Int) -> Void` with the new index; left/right arrows, wraps around |
| `addSliderWidget` | `(title, onUpdate, default, step, flow, showPercent, showRawValue, min, max, buttonSprite, paddingLeft)` | `(Float) -> Void` after clamping to `min..max` and snapping to `step`; also followed by the game's `applyVolumes()`, harmless |
| `addHSVColorWidget` | `(title, subtitle, onVal, enabled, onUpdate, default: Int, flow)` | `onVal: () -> Bool` (the checkbox), `onUpdate: (Int) -> Void` with `0xRRGGBB` |
| `createHSVWidgetSliders` | `(default, onUpdate, titleText, flow)` | called by the colour row; three `addSliderWidget`s with `buttonSprite="sliderLine"`, `paddingLeft` 40px |
| `addKeyboardWidget` / `addGamepadWidget` | `(flow, mask, title, action)` / `(flow, title, action)` | rebinding rows tied to the game's `BindingProfiles`; not generic |
| `addSeparator` | `(title, flow)` | none |

Notes: `onUpdate` of a slider is called unconditionally (it must not be null).
The game's own sliders use `0..1` with `step=0.1` and `showPercent` (HUD and
effect opacity) or `0.5..3.0` (camera speed). Selectors for fonts, control icon
type and title screen are `addListWidget`; language is not a list but a set of
`addRadioLangWidget` rows. Toggling an `addHSVColorWidget` checkbox calls
`Main.ME.options.apply()` and rebuilds the section.

**No widget takes free text.** The only text entry in the game's UI is
`ui.TextInput` (allocated only by the custom-game screen, `ui.CustomGame`), on
top of Heaps' `h2d.TextInput`; no options builder uses either, so dcmod offers no
text or number input (use `choice` or `slider`, or a debug-console command for
free-form values).

### How DCCM does it

DCCM's `MenuModule` registers an `IModMenu` (`GetName`, `GetSubText`,
`BuildMenu(Options options)`) as an `OptionsSection` and calls it with the raw
`ui.Options`, so mods call `options.addToggleWidget` / `addSliderWidget` etc.
themselves (core's own page only uses `addSimpleWidget` and `addSeparator`).
`ModCore.Storage.Config<T>` is just a JSON-serialised POCO saved on exit with
no UI. The few community DCCM mods found (e.g. LocalWorkshop, whose menu is a
list of buttons with a settings.json) use only simple/button rows: no
community mod using `addSliderWidget`, keybinding or text input turned up in a handful
of searches.
