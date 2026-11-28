"""Key and gamepad bindings that belong to a mod, not to the game.

    from dcmod import keys, menu

    menu.keybind("Open my panel", "open_panel", default_key=112, default_pad=2)   # F1 / pad button 2

    @events.hero_update.listen()
    def tick(hero):
        if keys.is_pressed("open_panel"):
            open_panel()

`menu.keybind` (or `keys.register` for an action with no menu row) declares an
action by id. The player picks its keyboard key and gamepad button on the mod's
`Options > Mods` page; the choice is saved per mod in
`<data dir>/keybinds.json` (`modcore.storage`), never in the game's options
file or its `BindingProfiles`. `is_down` / `is_pressed` read the bound key
through `hxd.Key` and the bound button through the game's controller every time
they are called (call them from `events.frame` or `events.hero_update`).

Why the game's own rebind rows are not reused: they take an `Int` action
index into `BindingProfiles` (arrays of exactly the game's 38 actions) and
`Options.setKeyMapping` turns that index into a field name with a fixed
`switch` (an unknown index is a null dereference). `dcmod.menu` builds the row
from the game's simple widget instead and captures the key itself, with the
same rules as the game: Escape cancels, Backspace/Delete clear, and the options
screen is locked (the game's own `rebinding` cooldown) while it waits.

Key codes are `hxd.Key` codes (letters are their upper-case ASCII code, `K` is
75); gamepad buttons are the game's `GamePad` button ids as listed in
`ui.OptionsBase.PAD_KEYS`.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

from modcore import Registration, storage
from modcore._lifecycle import current_mod
from dcmod import _texts

_log = logging.getLogger("dcmod.keys")

ESCAPE = 27
_CLEAR_KEYS = (8, 46)           # Backspace, Delete: unbind (the game's own rule)
_GAME_CANCEL_ACTION = 16        # the game's `CANCEL` action: cancels a gamepad capture
_REBIND_LOCK = 285212672        # `ui.OptionsBase.cd` key the game's own capture holds; its update() stands still while set

# The game's actions, by `BindingProfiles` index (names from `Options.setKeyMapping`).
GAME_ACTIONS: tuple[str, ...] = (
    "JUMP", "DODGE", "MAIN_WEAPON", "SIDE_WEAPON", "RIGHT_SKILL", "LEFT_SKILL", "ACTIVATE", "HEAL", "MENU", "MAP",
    "UP", "LEFT", "DOWN", "RIGHT", "VALIDATE", "MENU_SECONDARY", "CANCEL", "MAP_ZOOM_IN", "MAP_ZOOM_OUT",
    "MAP_FOCUS", "UI_SWAP", "UI_SWAP_ALT", "UI_PREV", "UI_NEXT", "MAP_LEFT", "MAP_RIGHT", "MAP_UP", "MAP_DOWN",
    "HOMUNCULUS", "CAM_UP", "CAM_LEFT", "CAM_DOWN", "CAM_RIGHT", "MAP_SWITCH", "UI_SWAP_BP", "LONG_ACTIVATE",
    "DIVE_ATTACK", "JUMP_DOWN")

_KEY_NAMES: dict[int, str] = {
    0: "Mouse left", 1: "Mouse right", 2: "Mouse middle",
    8: "Backspace", 9: "Tab", 13: "Enter", 16: "Shift", 17: "Ctrl", 18: "Alt", 19: "Pause", 20: "Caps Lock",
    27: "Esc", 32: "Space", 33: "Page Up", 34: "Page Down", 35: "End", 36: "Home", 37: "Left", 38: "Up",
    39: "Right", 40: "Down", 45: "Insert", 46: "Delete", 106: "Num *", 107: "Num +", 108: "Num Enter",
    109: "Num -", 110: "Num .", 111: "Num /", 144: "Num Lock", 145: "Scroll Lock",
    160: "Left Shift", 161: "Right Shift", 162: "Left Ctrl", 163: "Right Ctrl", 164: "Left Alt", 165: "Right Alt",
}
_KEY_NAMES.update({code: chr(code) for code in range(48, 58)})
_KEY_NAMES.update({code: chr(code) for code in range(65, 91)})
_KEY_NAMES.update({96 + n: f"Num {n}" for n in range(10)})
_KEY_NAMES.update({111 + n: f"F{n}" for n in range(1, 13)})


class Binding(NamedTuple):
    """What an action is bound to now; `None` is unbound."""
    key: int | None
    pad: int | None


class _Action:
    __slots__ = ("owner", "action", "label", "default_key", "default_pad")

    def __init__(self, owner: str, action: str, label: Any, default_key: int | None,
                 default_pad: int | None) -> None:
        self.owner, self.action, self.label = owner, action, label
        self.default_key, self.default_pad = default_key, default_pad


_actions: dict[tuple[str, str], _Action] = {}
_stores: dict[str, storage.Store] = {}
_UNSET: Any = object()


# -- registry and persistence ---------------------------------------------------------

def _owner(mod: str | None) -> str:
    if mod is not None:
        return mod
    running = current_mod()
    if running is None:
        raise RuntimeError("dcmod.keys needs a running mod (or an explicit mod=<id>)")
    return running.id


def _check_code(name: str, code: Any) -> int | None:
    if code is None:
        return None
    if type(code) is not int or code < 0:
        raise ValueError(f"{name} must be a non-negative integer code or None, not {code!r}")
    return code


def register(action: str, *, label: Any = None, default_key: int | None = None, default_pad: int | None = None,
             mod: str | None = None) -> Registration:
    """Declare `action` for the calling mod. `default_key` is an `hxd.Key` code,
    `default_pad` a game gamepad button id; both may be None (unbound until the
    player picks). Raises `ValueError` when the mod already has that action. The
    `Registration` forgets the action (not the player's saved choice)."""
    owner = _owner(mod)
    if not isinstance(action, str) or not action:
        raise ValueError("action must be a non-empty string")
    if (owner, action) in _actions:
        raise ValueError(f"mod {owner!r} already registered key action {action!r}")
    _actions[(owner, action)] = _Action(owner, action, label if label is not None else action,
                                        _check_code("default_key", default_key),
                                        _check_code("default_pad", default_pad))

    def remove() -> None:
        _actions.pop((owner, action), None)
        if not any(known[0] == owner for known in _actions):
            store = _stores.pop(owner, None)
            if store is not None:
                store.save()

    return Registration(remove)


def _ensure(owner: str | None, action: str, label: Any, default_key: int | None, default_pad: int | None) -> _Action:
    """The registered action, declaring it first when the page function is the first to mention it."""
    name = _owner(owner)
    if (name, action) not in _actions:
        register(action, label=label, default_key=default_key, default_pad=default_pad, mod=name)
    return _actions[(name, action)]


def _get(action: str, mod: str | None) -> _Action:
    try:
        return _actions[(_owner(mod), action)]
    except KeyError:
        raise KeyError(f"no key action {action!r}: declare it with menu.keybind or keys.register") from None


def _store(owner: str) -> storage.Store:
    store = _stores.get(owner)
    if store is None:
        store = _stores[owner] = storage.open_store("keybinds", mod_id=owner)
    return store


def _stored(owner: str, section: str, action: str, default: int | None) -> int | None:
    value = _store(owner).get(section, {}).get(action, _UNSET)
    if value is _UNSET:
        return default
    return value if type(value) is int and value >= 0 else (None if value is None else default)


def binding(action: str, *, mod: str | None = None) -> Binding:
    """The key and pad button `action` is bound to (the player's saved choice, else the default)."""
    entry = _get(action, mod)
    return Binding(_stored(entry.owner, "keys", action, entry.default_key),
                   _stored(entry.owner, "pads", action, entry.default_pad))


def set_binding(action: str, *, key: int | None = _UNSET, pad: int | None = _UNSET, mod: str | None = None) -> None:
    """Rebind `action` and save it. A code binds it, `None` unbinds it (not even the default
    applies afterwards); an argument left out is unchanged."""
    entry = _get(action, mod)
    store = _store(entry.owner)
    for section, value in (("keys", key), ("pads", pad)):
        if value is _UNSET:
            continue
        values = dict(store.get(section, {}))
        values[action] = _check_code(section, value)
        store[section] = values


def reset(action: str, *, mod: str | None = None) -> None:
    """Forget the player's choice for `action`: the defaults apply again."""
    entry = _get(action, mod)
    store = _store(entry.owner)
    for section in ("keys", "pads"):
        values = dict(store.get(section, {}))
        if values.pop(action, _UNSET) is not _UNSET:
            store[section] = values


# -- reading input --------------------------------------------------------------------

def _key_down(code: int) -> bool:
    from stubs.hxd import Key
    return bool(Key.isDown(code))


def _key_pressed(code: int) -> bool:
    from stubs.hxd import Key
    return bool(Key.isPressed(code))


def _controller() -> Any:
    from stubs import Boot
    return Boot.ME.controller


def _pad_down(code: int) -> bool:
    return bool(_controller().padIsDown(code))


def _pad_pressed(code: int) -> bool:
    return bool(_controller().padIsPressed(code))


def is_down(action: str, *, mod: str | None = None) -> bool:
    """Whether the action's key or pad button is held now. False while the player is rebinding."""
    return _read(action, mod, _key_down, _pad_down)


def is_pressed(action: str, *, mod: str | None = None) -> bool:
    """Whether the action's key or pad button went down this frame. False while the player is rebinding."""
    return _read(action, mod, _key_pressed, _pad_pressed)


def _read(action: str, mod: str | None, key_check: Callable[[int], bool], pad_check: Callable[[int], bool]) -> bool:
    if _active is not None:
        return False
    bound = binding(action, mod=mod)
    return (bound.key is not None and key_check(bound.key)) or (bound.pad is not None and pad_check(bound.pad))


# -- names and conflicts --------------------------------------------------------------

def key_name(code: int | None) -> str:
    if code is None:
        return str(_texts.T("KEY_UNBOUND"))
    return _KEY_NAMES.get(code) or str(_texts.T("KEY_CODE", code=code))


def pad_name(code: int | None) -> str:
    if code is None:
        return str(_texts.T("KEY_UNBOUND"))
    return str(_texts.T("KEY_PAD_BUTTON", code=code))


def _ints(array: Any) -> list[int]:
    if array is None:
        return []
    return [int(array.getDyn(i)) for i in range(array.length)]


def _game_bindings() -> tuple[dict[int, list[str]], dict[int, list[str]]]:
    """Which of the game's actions use each key and each pad button now (the
    controller's live `BindingProfiles`, so the player's own rebinds count)."""
    profiles = _controller().get_bindings()
    keyboard: dict[int, list[str]] = {}
    pad: dict[int, list[str]] = {}
    for slots, table in ((("primary", "secondary", "third"), keyboard), (("padA", "padB", "padC"), pad)):
        for slot in slots:
            for index, code in enumerate(_ints(getattr(profiles, slot))):
                if code >= 0 and index < len(GAME_ACTIONS):
                    names = table.setdefault(code, [])
                    pretty = GAME_ACTIONS[index].replace("_", " ").capitalize()
                    if pretty not in names:
                        names.append(pretty)
    return keyboard, pad


def conflicts(entry: _Action, kind: str) -> list[str]:
    """What else uses `entry`'s key (`kind="key"`) or button (`"pad"`): the game's actions
    by name, other mod actions as `mod/action`. Best effort: an unreadable game state gives
    only the mod actions."""
    code = binding(entry.action, mod=entry.owner)
    code = code.key if kind == "key" else code.pad
    if code is None:
        return []
    found: list[str] = []
    try:
        keyboard, pad = _game_bindings()
        found.extend((keyboard if kind == "key" else pad).get(code, []))
    except Exception:
        _log.debug("Could not read the game's bindings", exc_info=True)
    for other in tuple(_actions.values()):
        if other is not entry:
            bound = binding(other.action, mod=other.owner)
            if (bound.key if kind == "key" else bound.pad) == code:
                found.append(f"{other.owner}/{other.action}")
    return found


def describe(entry: _Action, kind: str) -> str:
    """The row's subtitle: `Keyboard: F5` or `Gamepad: not bound`, with `(also: Jump)` when something else uses it."""
    bound = binding(entry.action, mod=entry.owner)
    if kind == "key":
        text = str(_texts.T("KEY_SUB_KEYBOARD", binding=key_name(bound.key)))
    else:
        text = str(_texts.T("KEY_SUB_GAMEPAD", binding=pad_name(bound.pad)))
    clashes = conflicts(entry, kind)
    if clashes:
        text = str(_texts.T("KEY_ALSO", binding=text, names=", ".join(clashes)))
    return text


# -- capturing a new key --------------------------------------------------------------

class Capture:
    """One rebind in progress: `poll()` is called once per frame and returns `None`
    (keep waiting), `("set", code)`, `("clear", None)` or `("cancel", None)`.

    The first poll is ignored: the Enter press or gamepad button that opened the
    capture is still "pressed" in the frame that started it."""

    def __init__(self, kind: str, candidates: Sequence[int], *, pad_cancel: Sequence[int] = ()) -> None:
        self.kind = kind
        self.candidates = list(candidates)
        self.pad_cancel = list(pad_cancel)
        self._skip = 1

    def poll(self) -> tuple[str, int | None] | None:
        if self._skip:
            self._skip -= 1
            return None
        if _key_pressed(ESCAPE) or any(_pad_pressed(code) for code in self.pad_cancel):
            return ("cancel", None)
        if any(_key_pressed(code) for code in _CLEAR_KEYS):
            return ("clear", None)
        check = _key_pressed if self.kind == "key" else _pad_pressed
        for code in self.candidates:
            if check(code):
                return ("set", code)
        return None


def _key_candidates() -> list[int]:
    from stubs.ui import OptionsBase
    return _ints(OptionsBase.KEYS)


def _pad_candidates(options: Any) -> list[int]:
    return _ints(options.get_padKeys())


def _pad_cancel_buttons() -> list[int]:
    profiles = _controller().get_bindings()
    return [code for slot in ("padA", "padB", "padC") if (code := _ints(getattr(profiles, slot))[_GAME_CANCEL_ACTION]) >= 0]


def _lock(options: Any, locked: bool) -> None:
    """The game's own capture holds a `rebinding` flag on the options screen's cooldowns
    while it waits, which makes `OptionsBase.update` (navigation, Escape/back) stand still."""
    try:
        if locked:
            options.cd.fastCheck.set(_REBIND_LOCK, True)
        else:
            options.cd.fastCheck.remove(_REBIND_LOCK)
    except Exception:
        _log.exception("Could not %s the options screen", "lock" if locked else "unlock")


def _subscribe_frame(callback: Callable[[], None]) -> Registration:
    from heaps.events import frame
    return frame.subscribe(callback)


_active: Any = None   # the capture in progress, if any


def capturing() -> bool:
    return _active is not None


def start_capture(entry: _Action, kind: str, options: Any, finished: Callable[[str], None]) -> bool:
    """Wait for the player's next key (`kind="key"`) or gamepad button (`"pad"`) on the
    options screen `options` and rebind `entry`, then call `finished(outcome)` with
    `"set"`, `"clear"` or `"cancel"`. Escape cancels, Backspace and Delete unbind; leaving
    the options screen or unloading the mod cancels. Nothing changes until a key is
    chosen. Returns False when another capture is already running."""
    global _active
    if _active is not None:
        return False
    capture = Capture(kind, _key_candidates() if kind == "key" else _pad_candidates(options),
                      pad_cancel=_pad_cancel_buttons() if kind == "pad" else ())
    _active = capture
    _lock(options, True)
    frame_registration: list[Registration] = []
    state = {"outcome": None}

    def release() -> None:
        global _active
        if _active is not capture:
            return
        _active = None
        _lock(options, False)
        for registration in frame_registration:
            registration.close()

    def end(outcome: str) -> None:
        """Report the result now, but keep the options screen locked and `is_*` silent until the
        next frame: the engine runs this listener before `OptionsBase.update`, so the Escape
        (or the key just chosen) is still "pressed" when the screen would next look."""
        if state["outcome"] is not None:
            return
        state["outcome"] = outcome
        try:
            finished(outcome)
        except Exception:
            _log.exception("Key capture callback failed")

    def tick() -> None:
        if state["outcome"] is not None:
            release()
            return
        if getattr(options, "destroyed", False):
            end("cancel")
            release()
            return
        result = capture.poll()
        if result is None:
            return
        outcome, code = result
        if outcome != "cancel":
            try:
                set_binding(entry.action, mod=entry.owner,
                            **{("key" if kind == "key" else "pad"): code if outcome == "set" else None})
            except Exception:
                _log.exception("Could not save the binding of %r", entry.action)
                outcome = "cancel"
        end(outcome)

    def unload() -> None:           # the owning mod unloads mid-capture
        end("cancel")
        release()

    frame_registration.append(_subscribe_frame(tick))
    frame_registration.append(Registration(unload))
    return True
