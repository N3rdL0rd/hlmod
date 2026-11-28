"""The options menu's "Mods" page and the pause menu's extra buttons.

    from dcmod import menu

    @menu.page("My Mod")
    def my_page(page):
        page.toggle("Cheats", lambda: cfg["cheats"], lambda on: cfg.__setitem__("cheats", on),
                    description="Makes everything easy.")
        page.button("Reset stats", reset_stats)
        page.separator("Advanced")
        page.label("Changes apply on the next run.")

    menu.settings_page("My Mod", my_settings)     # every bool setting of an object, as toggles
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
rebuilt whenever they open). There are no sliders: the game's
slider widget takes more arguments than hlmod can pass in one call.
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
        from stubs import Assets
        line = Assets.makeText(lang.render(text), None, True, self._flow)
        line.set_maxWidth(self._options.mainFlow.maxWidth * 0.8)
        # Rows are inset by the game's own widget layout; plain text has no such
        # inset and would sit against the screen edge, so match the row inset.
        self._flow.getProperties(line).paddingLeft = int(self._options.get_pixelScale() * 64)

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


def _is_setting(value: Any) -> bool:
    return type(getattr(value, "default", None)) is bool and isinstance(getattr(value, "doc", None), (str, lang.LazyText))


def settings_page(title: lang.Text, settings: Any, *, exclude: tuple[str, ...] = (),
                  description: lang.Text | None = None, key_prefix: str | None = None) -> Registration:
    """A page with one toggle per boolean setting of `settings`, an object built
    like `dcmod.settings.Settings` (class attributes with a `default` and a
    `doc`). Labels come from the attribute names ("remove_news" shows as
    "Remove news"), descriptions from `.doc`, state reads/writes go straight to
    the attribute. Settings that are not booleans, and names in `exclude`, are
    left out (the game offers no text or number input widget).

    With `key_prefix="MYMOD_SETTING_"` every label is `lang.key("MYMOD_SETTING_REMOVE_NEWS",
    default="Remove news")` and every description `lang.key("MYMOD_SETTING_REMOVE_NEWS_DOC",
    default=<.doc>)` (the attribute name upper-cased), so translators can supply
    both; without it the texts are the plain English ones. A `.doc` that is
    itself a `lang.key(...)` is used as it is."""
    names = [name for name, value in vars(type(settings)).items()
             if name not in exclude and _is_setting(value)]

    def build(page: PageBuilder) -> None:
        for name in names:
            label: lang.Text = name.replace("_", " ").capitalize()
            doc: lang.Text = vars(type(settings))[name].doc
            if key_prefix is not None:
                label = lang.key(key_prefix + name.upper(), label)
                if isinstance(doc, str):
                    doc = lang.key(key_prefix + name.upper() + "_DOC", doc)
            page.toggle(label,
                        lambda name=name: getattr(settings, name),
                        lambda on, name=name: setattr(settings, name, on),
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
