"""Hooks that build the Mods options page and the pause-menu buttons (see `dcmod.menu`).

The `ui.Options.showMain` hook that adds the "Mods" entry lives in `hooks.py`.
"""

from typing import Any

from modcore import HookContext, hook

from . import menu
from ._texts import T
from .settings import settings


@hook("ui.Options.buildCurSection", optional=True, safe=True)
def hook_options_build_cur_section(context: HookContext[[Any], None], this: Any) -> None:
    if not menu.build_section(this):
        context.call_next(this)


@hook("ui.Options.isOnAModSection", optional=True, safe=True)
def hook_options_is_on_a_mod_section(context: HookContext[[Any], bool], this: Any) -> bool:
    # The game treats `S_Mods` as its Steam-workshop picker (closing it applies
    # the chosen mods); our pages reuse that enum value but are ordinary pages.
    if menu.is_mods_section(this.curSection):
        return False
    return context.call_next(this)


@hook("ui.OptionsBase.onQuit", optional=True, safe=True)
def hook_options_base_on_quit(context: HookContext[[Any], None], this: Any) -> None:
    if not menu.on_quit(this):
        context.call_next(this)


@hook("ui.pause.$DefaultPause.__constructor__", optional=True, safe=True)
def hook_default_pause_ctor(context: HookContext[[Any], None], this: Any) -> None:
    context.call_next(this)
    menu.build_pause(this)


@hook("ui.pause.$RichterPause.__constructor__", optional=True, safe=True)
def hook_richter_pause_ctor(context: HookContext[[Any], None], this: Any) -> None:
    context.call_next(this)
    menu.build_pause(this)


menu.settings_page(T("DCMOD_PAGE_TITLE"), settings, exclude=("predictable_stamp",),
                   description=T("DCMOD_PAGE_DESCRIPTION"), key_prefix="DCMOD_SETTING_")
