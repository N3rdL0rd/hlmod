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
| `page.label(text)` | a line of plain text |
| `page.separator(title="")` | a heading, or just a gap |

There are no sliders and no text/number inputs yet. The game's slider widget
takes 12 arguments, which hlmod can now pass (dynamic calls accept up to 64);
the menu simply has not been taught to build one. Callbacks that
raise are logged and never reach the game's UI code; a page function that
raises shows "This page failed to build". Labels, descriptions and titles are
plain strings (shown as given) or `lang.key("KEY", default="English")`, resolved
in the game's current language each time the page is built; see "Localising your
mod" in [dcmod](./dcmod.md). `settings_page(..., key_prefix="MY_SETTING_")` makes
toggle labels and descriptions translatable (dcmod's own page does).

Pages belong to the mod that registered them and disappear when it unloads.
`menu.add_page(title, function, description=None)` is the non-decorator form and
returns the `Registration`.

### `menu.button` and `menu.toggle`

The older one-row calls still work. Their rows now go on a page named after the
calling mod (its `MOD_INFO["name"]`, else its id) instead of the main options
page. Each returns a `Registration` that removes the row.

### Settings pages

```python
menu.settings_page("My Mod", my_settings)
```

adds a page with one toggle per **boolean** setting of an object built like
`dcmod.settings.Settings` (class attributes with a `default` and a `doc`).
The label is the attribute name ("remove_news" shows as "Remove news"), the
description is `.doc`, and flips are written straight to the attribute (for
dcmod that is `hlmod.toml`, saved at exit). Non-boolean settings are left out:
there is no text or number input. `exclude=("name", ...)` leaves more out.

dcmod's own page ("dcmod") is made this way. It lists its boolean settings
(`ingame_logs`, `custom_build_text`, `remove_news`, `hide_controller_warning`,
`skip_logos`, `block_score_submission`) and deliberately **omits
`predictable_stamp`** (on the wrong game build the game rejects its own
`res.pak` and cannot start) and `log_color` (an integer). Some settings are read
at startup, so a change may only apply after a restart.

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
