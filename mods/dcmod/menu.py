"""The options menu's "Mods" page and the pause menu's extra buttons.

    from dcmod import menu

    @menu.page("My Mod")
    def my_page(page):
        page.toggle("Cheats", lambda: cfg["cheats"], lambda on: cfg.__setitem__("cheats", on),
                    description="Makes everything easy.")
        page.button("Reset stats", reset_stats)
        page.separator("Advanced")
        page.label("Changes apply on the next run.")
        page.slider("Volume", lambda: cfg["volume"], lambda v: cfg.__setitem__("volume", v), 0, 100, step=5)
        page.choice("Mode", ["easy", "hard"], lambda: cfg["mode"], lambda v: cfg.__setitem__("mode", v))
        page.color("Tint", lambda: cfg["tint"], lambda rgb: cfg.__setitem__("tint", rgb))
        page.radio("Difficulty", ["easy", "hard"], lambda: cfg["mode"], lambda v: cfg.__setitem__("mode", v))
        page.keybind("Open panel", "open_panel", default_key=112)   # then keys.is_pressed("open_panel")

    menu.settings_page("My Mod", my_settings)     # a native row per setting (see settings_page)
    menu.pause_button("My Mod: hello", say_hello) # a button in the pause menu

`Options > Mods` lists every page; choosing one opens it, and Back returns to
the list (and from there to the main options page). The page function runs each
time the page is opened, so `get()` always supplies the current state. Pages,
rows and pause buttons are owned by the registering mod and vanish when it
unloads. Callbacks that raise are logged; they never reach the game's UI code.
Text goes through the
`dcmod.lang` machinery: every label, description and page title takes a plain
`str` (shown as given) or `lang.key("MY_KEY", default="English text")`, which
is looked up in the current language each time the page is built (pages are
rebuilt whenever they open). Sliders, choices and colours are the game's own
widgets (`addSliderWidget`, `addListWidget`, `addHSVColorWidget`); `radio` rows are
`addRadioWidget` rows; `keybind` rows rebind a mod's own action (`dcmod.keys`) with a
simple widget that captures the next key. There is no free-text or number-typing
widget in the game's options, so none is offered.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from modcore import Registration
from modcore._lifecycle import Mod, _activate, current_mod
from dcmod import _texts, lang

_log = logging.getLogger("dcmod.menu")


def _mod_title(mod: Mod | None) -> Any:
    if mod is None:
        return _texts.T("MENU_MODS_TITLE")
    info = getattr(mod.module, "MOD_INFO", None)
    name = info.get("name") if isinstance(info, dict) else None
    return name if isinstance(name, (str, lang.LazyText)) and name else mod.id


def _guarded(owner: Mod | None, what: str, function: Callable[..., Any], default: Any = None) -> Callable[..., Any]:
    """Wrap a mod callback: run as its owner, log instead of raising."""
    def run(*args: Any) -> Any:
        with _activate(owner):
            try:
                return function(*args)
            except Exception:
                _log.exception("Menu callback %s failed", what)
                return default
    return run


def _simple_row(options: Any, label: lang.Text, description: lang.Text | None, callback: Callable[[], None],
                flow: Any) -> Any:
    """`addSimpleWidget` with the game's own text offset, and the subtitle
    pushed in a little further so it reads as belonging to the title."""
    label, description = lang.render(label), lang.render(description)
    widget = options.addSimpleWidget(label, description, callback, 5, flow)  # 5: the game's own text offset
    if description:
        try:
            kids = widget.children  # the widget's vertical flow (title, then subtitle) is its last child
            rows = kids.getDyn(kids.length - 1)
            rows.getProperties(rows.children.getDyn(1)).paddingLeft = int(options.get_pixelScale() * 6)
            widget.reflow()
        except Exception:
            _log.debug("Could not indent the subtitle of %r", label, exc_info=True)
    return widget


# -- pages --------------------------------------------------------------------

def _number(value: float, integer: bool) -> float | int:
    """A slider value cleaned of float noise (`0.30000000000000004`) for the mod."""
    value = round(value, 10)
    return int(round(value)) if integer else value


def _choice_entries(options: Any) -> list[tuple[Any, lang.Text]]:
    """`(value, label)` pairs from a dict, a list of pairs, or a list of plain values."""
    if isinstance(options, dict):
        return list(options.items())
    return [tuple(entry) if isinstance(entry, tuple) and len(entry) == 2 else (entry, str(entry))
            for entry in options]


def _text_array(options: Any, texts: list[str]) -> Any:
    """A Haxe `Array<String>` (`hl.types.ArrayObj`) holding `texts`.

    The stubs have no constructor for `ArrayObj`, so an empty one is made by
    copying the options screen's own widget array and truncating the copy."""
    array = options.widgets.copy()
    array.resize(0)
    for text in texts:
        array.pushDyn(text)
    return array


class PageBuilder:
    """Passed to a page function; each call adds a row, in order."""

    def __init__(self, options: Any, owner: Mod | None) -> None:
        self._options = options
        self._owner = owner
        self._flow = options.scrollerFlow

    def toggle(self, label: lang.Text, get: Callable[[], bool], set: Callable[[bool], None], *,
               description: lang.Text | None = None) -> None:
        """An on/off row. `get()` is read now; `set(new_state)` is called when the player flips it."""
        label, description = lang.render(label), lang.render(description)
        state = {"on": bool(_guarded(self._owner, label, get, False)())}
        write = _guarded(self._owner, label, set)

        def flip() -> bool:
            state["on"] = not state["on"]
            write(state["on"])
            return state["on"]

        options = self._options
        options.addToggleWidget(label, description, flip, state["on"], self._flow)

    def button(self, label: lang.Text, on_click: Callable[[], None], *, description: lang.Text | None = None) -> None:
        """A row that calls `on_click()` when chosen."""
        label = lang.render(label)
        _simple_row(self._options, label, description, _guarded(self._owner, label, on_click), self._flow)

    def label(self, text: lang.Text) -> None:
        """A line of plain, unselectable text."""
        self._text_line(text)

    def _text_line(self, text: lang.Text) -> None:
        from stubs import Assets
        line = Assets.makeText(lang.render(text), None, True, self._flow)
        line.set_maxWidth(self._options.mainFlow.maxWidth * 0.8)
        # Rows are inset by the game's own widget layout; plain text has no such
        # inset and would sit against the screen edge, so match the row inset.
        self._flow.getProperties(line).paddingLeft = int(self._options.get_pixelScale() * 64)

    def slider(self, label: lang.Text, get: Callable[[], float], set: Callable[[float], None],
               minimum: float, maximum: float, *, step: float | None = None, integer: bool | None = None,
               percent: bool = False, show_value: bool = True, description: lang.Text | None = None) -> None:
        """The game's own slider (`addSliderWidget`) over `minimum`..`maximum`.

        `get()` is read now; `set(value)` runs whenever the player moves the
        slider (mouse drag, or left/right on keyboard and gamepad), with a
        value inside the range snapped to `step` (default: 1 for integer
        ranges, a twentieth of the range otherwise). `integer` (default: true
        when `minimum`, `maximum` and `step` are all ints) hands `set` an `int`.
        The game snaps in multiples of `step` counted from 0, so pick a `step`
        that divides `minimum`. The label shows the value after it: as a
        percentage when `percent` (meant for 0..1 ranges: 0.5 reads "50%"),
        else the number itself unless `show_value=False`. The widget has no
        subtitle of its own; `description` is added as a line of text under it."""
        if not maximum > minimum:
            raise ValueError(f"slider {label!r}: maximum must be above minimum")
        if integer is None:
            integer = all(type(n) is int for n in (minimum, maximum, step if step is not None else 1))
        if step is None:
            step = 1 if integer else (maximum - minimum) / 20
        if not step > 0:
            raise ValueError(f"slider {label!r}: step must be positive")
        label = lang.render(label)
        current = _guarded(self._owner, label, get, minimum)()
        try:
            current = min(max(float(current), minimum), maximum)
        except (TypeError, ValueError):
            current = minimum
        write = _guarded(self._owner, label, set)

        def moved(value: float) -> None:
            write(_number(min(max(value, minimum), maximum), integer))

        # step, show-percent, show-value, min, max, button sprite prefix, extra left padding
        # are the widget's by-reference optionals; plain values are boxed for them.
        self._options.addSliderWidget(label, moved, float(current), float(step), self._flow, bool(percent),
                                      bool(show_value) and not percent, float(minimum), float(maximum),
                                      "sliderButton", 0)
        if description:
            self._text_line(description)

    def choice(self, label: lang.Text, options: Any, get: Callable[[], Any], set: Callable[[Any], None], *,
               description: lang.Text | None = None) -> None:
        """The game's arrow selector (`addListWidget`, as used for control icons or fonts).

        `options` is a list of values, a list of `(value, label)` pairs, or a
        dict `{value: label}` (labels may be `lang.key`s; plain values are
        shown with `str`). `get()` returns the current value (the first
        entry shows if it is not among the options); `set(value)` is called
        with the option's value when the player picks another."""
        entries = _choice_entries(options)
        if not entries:
            raise ValueError(f"choice {label!r}: no options")
        label, description = lang.render(label), lang.render(description)
        values = [value for value, _ in entries]
        current = _guarded(self._owner, label, get)()
        index = values.index(current) if current in values else 0
        write = _guarded(self._owner, label, set)

        def picked(chosen: int) -> None:
            if 0 <= chosen < len(values):
                write(values[chosen])

        texts = _text_array(self._options, [lang.render(text) for _, text in entries])
        # text offset 5: what the game uses for these rows (as for its simple widgets)
        self._options.addListWidget(label, description, picked, index, len(values), texts, 5, self._flow)

    def radio(self, label: lang.Text, options: Any, get: Callable[[], Any], set: Callable[[Any], None], *,
              description: lang.Text | None = None) -> None:
        """A single-choice list: one row per option, all visible, the current one marked
        (the game's `addRadioWidget`, as its Video page uses for full screen / windowed).

        `options` is a list of values, `(value, label)` pairs or a dict `{value: label}`,
        as for `choice`; `label` is the heading above the rows (empty: no heading) and
        `description` a line of text below it. `get()` returns the current value; no row
        is marked when it is not among the options. `set(value)` is called with the
        option's value (never an index) when the player picks a row other than the
        current one. After a pick the game rebuilds the page, so `get()` is read again.
        Use `radio` for a few options (about six or fewer) that the player should see side
        by side or whose labels are long; use `choice` (arrows) for many options or when
        the page is crowded: it takes one row however many options there are."""
        entries = _choice_entries(options)
        if not entries:
            raise ValueError(f"radio {label!r}: no options")
        label, description = lang.render(label), lang.render(description)
        values = [value for value, _ in entries]
        current = _guarded(self._owner, label, get)()
        write = _guarded(self._owner, label, set)
        if label:
            self._options.addSeparator(label, self._flow)
        if description:
            self._text_line(description)
        for value, text in entries:
            def pick(value: Any = value) -> None:
                if value != current:
                    write(value)

            self._options.addRadioWidget(lang.render(text), None, pick, current in values and value == current,
                                         self._flow)

    def color(self, label: lang.Text, get: Callable[[], int], set: Callable[[int], None], *,
              description: lang.Text | None = None,
              enabled: tuple[Callable[[], bool], Callable[[bool], None]] | None = None) -> None:
        """The game's colour row (`addHSVColorWidget`): hue, saturation and value sliders.

        `get()` is the current colour as `0xRRGGBB`; `set(rgb)` runs as the
        sliders move. The game's row starts with an on/off checkbox that shows
        or hides the sliders (it is how the game's own accessibility colours
        work). Pass `enabled=(get_enabled, set_enabled)` to make it a real
        setting; without it the checkbox is always on and the sliders always
        shown."""
        label, description = lang.render(label), lang.render(description)
        current = _guarded(self._owner, label, get, 0xFFFFFF)()
        write = _guarded(self._owner, label, set)
        if enabled is None:
            shown = {"on": True}
        else:
            shown = {"on": bool(_guarded(self._owner, label, enabled[0], True)())}
        write_enabled = _guarded(self._owner, label, enabled[1]) if enabled is not None else None

        def toggled() -> bool:
            if write_enabled is not None:
                shown["on"] = not shown["on"]
                write_enabled(shown["on"])
            return shown["on"]

        def changed(rgb: int) -> None:
            write(rgb & 0xFFFFFF)

        self._options.addHSVColorWidget(label, description, toggled, shown["on"], changed,
                                        int(current) & 0xFFFFFF, self._flow)

    def keybind(self, label: lang.Text, action: str, *, default_key: int | None = None,
                default_pad: int | None = None, keyboard: bool = True, gamepad: bool | None = None,
                description: lang.Text | None = None) -> None:
        """Rebinding row(s) for the mod's own `action` (see `dcmod.keys`).

        Adds a keyboard row and, when `gamepad` is true (default: when `default_pad` is
        given), a gamepad row; `keyboard=False` leaves the keyboard row out. Each row is a
        simple widget whose subtitle shows the current binding (and `(also: Jump)` when
        the game or another mod uses it too). Choosing it waits for the next key or
        button: Escape cancels, Backspace/Delete unbind. The action is declared here
        when `menu.keybind` / `keys.register` has not done so. `default_key` is an
        `hxd.Key` code, `default_pad` a game gamepad button id. The mod reads the
        binding with `keys.is_pressed(action)` / `keys.is_down(action)`."""
        from dcmod import keys
        if gamepad is None:
            gamepad = default_pad is not None
        if not (keyboard or gamepad):
            raise ValueError(f"keybind {action!r}: neither a keyboard nor a gamepad row requested")
        entry = keys._ensure(self._owner.id if self._owner is not None else None, action, label, default_key,
                             default_pad)
        label = lang.render(label)
        for kind, wanted in (("key", keyboard), ("pad", gamepad)):
            if wanted:
                self._keybind_row(keys, entry, kind, label)
        if description:
            self._text_line(description)

    def _keybind_row(self, keys: Any, entry: Any, kind: str, label: str) -> None:
        options = self._options
        holder: dict[str, Any] = {}

        def show(text: str) -> None:
            try:
                holder["text"].set_text(text)
                holder["widget"].reflow()
            except Exception:
                _log.debug("Could not update the subtitle of %r", label, exc_info=True)

        def finished(outcome: str) -> None:
            show(keys.describe(entry, kind))

        def choose() -> None:
            if keys.capturing():
                return
            if keys.start_capture(entry, kind, options, finished):
                show(str(_texts.T("KEY_PRESS_KEY" if kind == "key" else "KEY_PRESS_BUTTON")))

        widget = _simple_row(options, label, keys.describe(entry, kind), _guarded(self._owner, label, choose),
                             self._flow)
        try:
            kids = widget.children   # same layout `_simple_row` indents: the last child holds title, then subtitle
            rows = kids.getDyn(kids.length - 1)
            holder["text"] = rows.children.getDyn(1)
            holder["widget"] = widget
        except Exception:
            _log.debug("Could not find the subtitle of %r", label, exc_info=True)

    def separator(self, title: lang.Text = "") -> None:
        """A heading (or just a gap when `title` is empty)."""
        self._options.addSeparator(lang.render(title), self._flow)


class Page:
    def __init__(self, title: lang.Text, build: Callable[[PageBuilder], None], owner: Mod | None,
                 description: lang.Text | None) -> None:
        self.title = title
        self.description = description
        self.owner = owner
        self.build = build
        self.section: Any = None  # the `OptionsSection` value that opens this page (made on first use)


_pages: list[Page] = []
_hub_section: Any = None


def _new_section() -> Any:
    from hlmod import type_index_for_name
    from hlobj import HlEnum
    return HlEnum.create(type_index_for_name("ui.OptionsSection"), "S_Mods", None)


def page(title: lang.Text, *, description: lang.Text | None = None) -> Callable[[Callable[[PageBuilder], None]], Callable[[PageBuilder], None]]:
    """Register `function(page)` as a page of `Options > Mods`. Use as a decorator."""
    def decorator(function: Callable[[PageBuilder], None]) -> Callable[[PageBuilder], None]:
        add_page(title, function, description=description)
        return function
    return decorator


def add_page(title: lang.Text, build: Callable[[PageBuilder], None], *, description: lang.Text | None = None) -> Registration:
    """Non-decorator form of `page`; the `Registration` removes the page."""
    entry = Page(title, build, current_mod(), description)
    _pages.append(entry)

    def remove() -> None:
        if entry in _pages:
            _pages.remove(entry)

    return Registration(remove)


def _setting_row(value: Any) -> str | None:
    """Which row a setting object gets, or None when it has no widget.

    A setting is anything with a `default` and a `doc` (str or `lang.key`):
    `choices` -> a selector; bool -> a toggle; an int with `color=True` -> the
    colour row; an int/float with `minimum` and `maximum` -> a slider."""
    default = getattr(value, "default", None)
    if not isinstance(getattr(value, "doc", None), (str, lang.LazyText)) or default is None:
        return None
    if getattr(value, "choices", None):
        return "radio" if getattr(value, "style", None) == "radio" else "choice"
    if type(default) is bool:
        return "toggle"
    if type(default) is int and getattr(value, "color", False):
        return "color"
    if type(default) in (int, float) and getattr(value, "minimum", None) is not None \
            and getattr(value, "maximum", None) is not None:
        return "slider"
    return None


def settings_page(title: lang.Text, settings: Any, *, exclude: tuple[str, ...] = (),
                  description: lang.Text | None = None, key_prefix: str | None = None) -> Registration:
    """A page with one native row per setting of `settings`, an object built
    like `dcmod.settings.Settings` (class attributes with a `default` and a
    `doc`, plus optional metadata). The row follows the setting:

    * `choices=` (values, `(value, label)` pairs or a dict): an arrow selector, or with
      `style="radio"` a single-choice list (`radio`);
    * a `bool`: a toggle;
    * an `int` with `color=True`: the colour row (value `0xRRGGBB`);
    * an `int`/`float` with `minimum=` and `maximum=` (and optionally `step=`): a slider.

    Anything else (free text, unbounded numbers: the game has no widget to type
    them) and names in `exclude` are left out. Labels come from the attribute
    names ("remove_news" shows as "Remove news"), descriptions from `.doc`, state
    reads/writes go straight to the attribute.

    With `key_prefix="MYMOD_SETTING_"` every label is `lang.key("MYMOD_SETTING_REMOVE_NEWS",
    default="Remove news")` and every description `lang.key("MYMOD_SETTING_REMOVE_NEWS_DOC",
    default=<.doc>)` (the attribute name upper-cased), so translators can supply
    both; without it the texts are the plain English ones. A `.doc` that is
    itself a `lang.key(...)` is used as it is."""
    rows = {name: kind for name, value in vars(type(settings)).items()
            if name not in exclude and (kind := _setting_row(value))}

    def build(page: PageBuilder) -> None:
        for name, kind in rows.items():
            setting = vars(type(settings))[name]
            label: lang.Text = name.replace("_", " ").capitalize()
            doc: lang.Text = setting.doc
            if key_prefix is not None:
                label = lang.key(key_prefix + name.upper(), label)
                if isinstance(doc, str):
                    doc = lang.key(key_prefix + name.upper() + "_DOC", doc)
            read = lambda name=name: getattr(settings, name)
            write = lambda value, name=name: setattr(settings, name, value)
            if kind == "toggle":
                page.toggle(label, read, write, description=doc)
            elif kind == "choice":
                page.choice(label, setting.choices, read, write, description=doc)
            elif kind == "radio":
                page.radio(label, setting.choices, read, write, description=doc)
            elif kind == "color":
                page.color(label, read, write, description=doc)
            else:
                page.slider(label, read, write, setting.minimum, setting.maximum,
                            step=getattr(setting, "step", None), integer=type(setting.default) is int,
                            description=doc)

    return add_page(title, build, description=description)


# `button` / `toggle`: rows added one at a time, shown on the calling mod's own page.
_loose: dict[str, list[tuple[str, tuple[Any, ...]]]] = {}


def _loose_row(kind: str, args: tuple[Any, ...]) -> Registration:
    owner = current_mod()
    key = owner.id if owner is not None else ""
    rows = _loose.setdefault(key, [])
    row = (kind, args)
    rows.append(row)
    if len(rows) == 1:
        def build(page: PageBuilder) -> None:
            for row_kind, (a, kw) in tuple(_loose.get(key, ())):
                getattr(page, row_kind)(*a, **kw)

        _loose_page[key] = Page(_mod_title(owner), build, owner, None)
        _pages.append(_loose_page[key])

    def remove() -> None:
        if row in rows:
            rows.remove(row)
        if not rows:
            _loose.pop(key, None)
            entry = _loose_page.pop(key, None)
            if entry in _pages:
                _pages.remove(entry)

    return Registration(remove)


_loose_page: dict[str, Page] = {}


def button(label: lang.Text, on_click: Callable[[], None], *, description: lang.Text | None = None) -> Registration:
    """A row on the calling mod's page that calls `on_click()` when chosen."""
    return _loose_row("button", ((label, on_click), {"description": description}))


def toggle(label: lang.Text, get: Callable[[], bool], set: Callable[[bool], None], *,
           description: lang.Text | None = None) -> Registration:
    """An on/off row on the calling mod's page."""
    return _loose_row("toggle", ((label, get, set), {"description": description}))


def slider(label: lang.Text, get: Callable[[], float], set: Callable[[float], None], minimum: float,
           maximum: float, *, step: float | None = None, integer: bool | None = None, percent: bool = False,
           show_value: bool = True, description: lang.Text | None = None) -> Registration:
    """A slider row on the calling mod's page; see `PageBuilder.slider`."""
    return _loose_row("slider", ((label, get, set, minimum, maximum),
                                 {"step": step, "integer": integer, "percent": percent,
                                  "show_value": show_value, "description": description}))


def choice(label: lang.Text, options: Any, get: Callable[[], Any], set: Callable[[Any], None], *,
           description: lang.Text | None = None) -> Registration:
    """An arrow-selector row on the calling mod's page; see `PageBuilder.choice`."""
    return _loose_row("choice", ((label, options, get, set), {"description": description}))


def color(label: lang.Text, get: Callable[[], int], set: Callable[[int], None], *,
          description: lang.Text | None = None,
          enabled: tuple[Callable[[], bool], Callable[[bool], None]] | None = None) -> Registration:
    """A colour row on the calling mod's page; see `PageBuilder.color`."""
    return _loose_row("color", ((label, get, set), {"description": description, "enabled": enabled}))


def radio(label: lang.Text, options: Any, get: Callable[[], Any], set: Callable[[Any], None], *,
          description: lang.Text | None = None) -> Registration:
    """A single-choice list on the calling mod's page; see `PageBuilder.radio`."""
    return _loose_row("radio", ((label, options, get, set), {"description": description}))


def keybind(label: lang.Text, action: str, *, default_key: int | None = None, default_pad: int | None = None,
            keyboard: bool = True, gamepad: bool | None = None,
            description: lang.Text | None = None) -> Registration:
    """Declare the mod's own `action` (see `dcmod.keys`) and add its rebinding row(s) to the
    calling mod's page; see `PageBuilder.keybind`. The `Registration` removes the rows and the action."""
    from dcmod import keys
    declared = keys.register(action, label=label, default_key=default_key, default_pad=default_pad)
    try:
        row = _loose_row("keybind", ((label, action), {"default_key": default_key, "default_pad": default_pad,
                                                       "keyboard": keyboard, "gamepad": gamepad,
                                                       "description": description}))
    except BaseException:
        declared.close()
        raise

    def remove() -> None:
        row.close()
        declared.close()

    return Registration(remove)


def _page_for(section: Any) -> Page | None:
    pointer = section._hlmod_ptr.ptr
    for entry in _pages:
        if entry.section is not None and entry.section._hlmod_ptr.ptr == pointer:
            return entry
    return None


def _is_hub(section: Any) -> bool:
    return _hub_section is not None and section._hlmod_ptr.ptr == _hub_section._hlmod_ptr.ptr


def is_mods_section(section: Any) -> bool:
    """Whether `section` (an `OptionsSection` value) is one of ours."""
    return section is not None and section.constructor_name == "S_Mods" and (
        _is_hub(section) or _page_for(section) is not None)


def _finish_scroller(options: Any, background: Any) -> None:
    options.updateScroller()
    visible = options.scrollerFlow.get_outerHeight() > options.cbmpScroller.height
    background.set_visible(visible)
    options.boxScroller.set_visible(visible)
    options.sliderScroller.set_visible(visible)


def build_section(options: Any) -> bool:
    """Build the current section if it is ours. Returns whether it was."""
    section = options.curSection
    if section is None or section.constructor_name != "S_Mods":
        return False
    entry = _page_for(section)
    if entry is None and not _is_hub(section):
        return False
    background = options.createScroller(1.0)
    if entry is None:
        options.title.set_text(str(_texts.T("MENU_MODS_TITLE")).upper())
        for listed in tuple(_pages):
            def open_page(listed=listed) -> None:
                if listed.section is None:
                    listed.section = _new_section()
                options.setSection(listed.section)

            _simple_row(options, listed.title, listed.description, open_page, options.scrollerFlow)
    else:
        options.title.set_text(str(lang.render(entry.title)).upper())
        builder = PageBuilder(options, entry.owner)
        try:
            with _activate(entry.owner):
                entry.build(builder)
        except Exception:
            _log.exception("Menu page %r failed to build", str(entry.title))
            builder.label(_texts.T("MENU_PAGE_FAILED"))
    _finish_scroller(options, background)
    return True


def open_hub(options: Any) -> None:
    global _hub_section
    if _hub_section is None:
        _hub_section = _new_section()
    options.setSection(_hub_section)


def build(options: Any) -> None:
    """Add the `Mods` entry to a freshly built main options page (called by
    the `ui.Options.showMain` hook in `hooks.py`)."""
    if _pages:
        count = len(_pages)
        _simple_row(options, _texts.T("MENU_MODS_TITLE"),
                    _texts.T("MENU_MODS_ONE" if count == 1 else "MENU_MODS_MANY", count=count),
                    lambda: open_hub(options), None)


def on_quit(options: Any) -> bool:
    """Back from one of our pages: a mod page returns to the list. Returns
    whether the press was handled (the list itself falls through to the game,
    which returns to the main page)."""
    section = options.curSection
    if section is None or section.constructor_name != "S_Mods" or _is_hub(section):
        return False
    if _page_for(section) is None:
        return False
    open_hub(options)
    return True


# -- pause menu ---------------------------------------------------------------

_pause_buttons: list[tuple[lang.Text, Callable[[], None], Mod | None]] = []


def pause_button(label: lang.Text, on_click: Callable[[], None]) -> Registration:
    """Add a button to the pause menu (before "Retry"), for the normal hero and
    Richter alike. `on_click()` runs when it is chosen; the pause menu stays
    open (close it yourself if the action needs the game running)."""
    entry = (label, on_click, current_mod())
    _pause_buttons.append(entry)

    def remove() -> None:
        if entry in _pause_buttons:
            _pause_buttons.remove(entry)

    return Registration(remove)


def _add_pause_button(pause: Any, label: str, callback: Callable[[], None]) -> None:
    """Add one button to a built pause menu.

    The menu keeps its buttons as `{t, inter, cb}` records in `pause.options`
    (`t` the text, `inter` the mouse hit area, `cb` what Enter/click runs), laid
    out by `botMenu`, and navigates with `curOptionId`; keyboard and gamepad
    movement already work on whatever the array holds. The record is a native
    virtual, built here by converting a dynamic object to the array's own
    element type (taken from an existing record), and slotted in before the
    last two buttons (Retry, Quit)."""
    from hlmod import inspect_native, make_callback, type_index_for_name
    from hlobj import HlArray, HlDynObject, HlEnum
    from stubs import Assets
    from stubs.h2d import Interactive

    options, bot = pause.options, pause.botMenu
    record_type = options.getDyn(0)._hlmod_ptr.type_index
    signature = inspect_native(record_type)["fields"][0]["type"]["type_index"]

    text = Assets.makeText(label, None, True, None)
    text.set_textAlign(HlEnum.create(type_index_for_name("h2d.Align"), "Center"))
    area = Interactive(text.get_textWidth(), text.get_textHeight(), text, None)
    index = max(options.length - 2, 0)
    anchor = options.getDyn(index).t

    record = HlDynObject()
    record["t"], record["inter"] = text, area
    record["cb"] = make_callback(callback, signature)
    record = HlArray.create(record_type, [record])[0]

    def position() -> int:
        pointer = text._hlmod_ptr.ptr
        for i in range(options.length):
            if options.getDyn(i).t._hlmod_ptr.ptr == pointer:
                return i
        return -1

    def on_click(_event: Any) -> None:
        if not pause.locked:
            callback()

    def on_over(_event: Any) -> None:
        i = position()
        if not pause.locked and i >= 0 and pause.curOptionId != i:
            pause.curOptionId = i
            pause.onResize()  # the game's own layout pass also moves the selection bar

    area.onClick = on_click
    area.onOver = on_over
    bot.addChildAt(text, bot.getChildIndex(anchor))
    options.insertDyn(index, record)
    pause.onResize()


def build_pause(pause: Any) -> None:
    """Add every registered button to a freshly built pause menu."""
    for label, on_click, owner in tuple(_pause_buttons):
        label = str(lang.render(label))
        try:
            _add_pause_button(pause, label, _guarded(owner, label, on_click))
        except Exception:
            _log.exception("Could not add pause button %r", label)
