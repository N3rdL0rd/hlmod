---
sidebar_position: 1
---

# dcmod menu internals

For contributors working on `dcmod.menu`. User documentation is in [dcmod menu](../dcmod-menu.md).

## How pages and buttons are built

- The options menu has a `ui.OptionsSection` enum with a parameterised `S_Mods(...)` case that the game uses for its Steam-workshop picker. Every page (and the list) is a fresh `S_Mods` value that dcmod recognises by identity. `Options.buildCurSection` is hooked to build those instead of `showMods`, `Options.isOnAModSection` reports `false` for them (otherwise closing would apply the workshop picker's state), and `OptionsBase.onQuit` returns from a page to the list.
- Pause buttons are built by converting a dynamic object to the record type of `pause.options`, inserting it with its `botMenu` text, then asking the pause menu to re-layout.

## Option builders the game offers

`ui.Options` fills `scrollerFlow` through these `ui.OptionsBase` methods (every `flow` argument is `scrollerFlow`).

| builder | callback |
|---|---|
| `addSimpleWidget(title, subtitle, onValidate, textOffset, flow)` | `() -> Void` on Enter/click |
| `addToggleWidget(title, subtitle, onVal, current, flow)` | `() -> Bool`: flips the state itself and returns the new one |
| `addRadioWidget(title, subtitle, onVal, current, flow)` | `() -> Void`; the game then applies the options and rebuilds the section |
| `addListWidget(title, subtitle, onUpdate, curEntry, entryCount, texts, offsetX, flow)` | `(Int) -> Void` with the new index; left/right arrows, wraps around |
| `addSliderWidget(title, onUpdate, default, step, flow, showPercent, showRawValue, min, max, buttonSprite, paddingLeft)` | `(Float) -> Void` after clamping and snapping; `onUpdate` must not be null |
| `addHSVColorWidget(title, subtitle, onVal, enabled, onUpdate, default, flow)` | `onVal: () -> Bool` (the checkbox), `onUpdate: (Int) -> Void` with `0xRRGGBB` |
| `addKeyboardWidget` / `addGamepadWidget` | rebinding rows tied to the game's 38 fixed actions by index; a mod cannot add an action through them |
| `addSeparator(title, flow)` | none |

No builder takes free text, which is why `dcmod.menu` has no text or number input.

## Keybind rows

`setKeyMapping` maps an action index to a field of the game's options object with a fixed `switch`, so a new action cannot be introduced without patching the game, and writing a mod's key into the game's options would put it in the game's options file. dcmod therefore builds the row from `addSimpleWidget` and captures the key itself: it polls the same key list as the game, Escape cancels, Backspace/Delete unbind, and the options screen is held still with the game's own cooldown flag (`285212672`), released one frame after the capture ends so the Escape or chosen key cannot also reach the options screen.
