"""dcmod's persistent settings, stored in the `[dcmod]` table of `hlmod.toml`.

Every setting is read back out of the live config document on each access, so
flipping one from the REPL (or from another mod) takes effect immediately and
is written to disk by `modcore.config`'s autosave at shutdown. Defaults are
declared once, here, and filled into the file on first run.

`hlmod.toml` is meant to be hand-edited, which means a value can arrive with
the wrong type. A mistyped setting falls back to its default and logs once,
rather than handing a `str` to a native call that wants an `Int` and failing
somewhere much less obvious.
"""

from __future__ import annotations

import logging
from typing import Any, Generic, TypeVar

from modcore import config

_log = logging.getLogger("dcmod.settings")

T = TypeVar("T", bool, int, float, str)


class _Setting(Generic[T]):
    """One typed key in dcmod's config table, resolved live on every read."""

    __slots__ = ("_key", "_default", "_doc", "_complained", "minimum", "maximum", "step", "choices", "color", "style")

    def __init__(self, default: T, doc: str, *, minimum: float | None = None, maximum: float | None = None,
                 step: float | None = None, choices: Any = None, color: bool = False,
                 style: str | None = None) -> None:
        """`minimum`/`maximum` (and `step`) give a number a slider on the settings
        page; `choices` (values, `(value, label)` pairs or a dict) a selector, an
        arrow selector unless `style="radio"` asks for a single-choice list (all
        options visible, best for a few); `color=True` marks an int as a
        `0xRRGGBB` colour. Without any of them a non-boolean has no widget (the
        game cannot type text or numbers)."""
        if style not in (None, "arrows", "radio"):
            raise ValueError(f"style must be 'arrows' or 'radio', not {style!r}")
        self._default = default
        self._doc = doc
        self._complained = False
        self.minimum, self.maximum, self.step = minimum, maximum, step
        self.choices, self.color, self.style = choices, color, style

    def __set_name__(self, owner: type, name: str) -> None:
        self._key = name

    @property
    def default(self) -> T:
        return self._default

    @property
    def doc(self) -> str:
        """What this setting does, for `hlmod.toml` documentation and tooling."""
        return self._doc

    def __get__(self, instance: Settings | None, owner: type | None = None) -> T:
        if instance is None:
            return self._default
        value = instance.section.get(self._key, self._default)
        # `type(...) is not` rather than isinstance: bool is a subclass of int,
        # so `remove_news = 1` would otherwise pass as a boolean.
        if type(self._default) is float and type(value) is int:
            return float(value)
        if type(value) is not type(self._default):
            if not self._complained:
                self._complained = True
                _log.warning("Config key [dcmod].%s should be %s, got %r; using %r",
                             self._key, type(self._default).__name__, value, self._default)
            return self._default
        return value

    def __set__(self, instance: Settings, value: T) -> None:
        instance.section[self._key] = value


class Settings:
    """Typed, live view onto dcmod's `hlmod.toml` table."""

    __slots__ = ("section",)

    predictable_stamp = _Setting(False, "Return a fixed value from "
                                 "`tools.PakUtils.getPakStampHash`. Off by default: the fixed value "
                                 "belongs to one game build, and on any other the game rejects its own "
                                 "`res.pak` and cannot start. Turn it on only for that build.")
    ingame_logs = _Setting(False, "Show dcmod and other mods' `log()` output in the in-game debug console "
                           "(it pops up at the bottom of the screen for a few seconds). Off by default for a clean screen; "
                           "the messages are still written to the terminal and the log files.")
    log_color = _Setting(0xFFFFFF, "Default color for mods' debug messages.", color=True)
    custom_build_text = _Setting(True, "Append `globals.BUILD_TEXT` to the build string on "
                                 "the main menu.")
    remove_news = _Setting(True, "Remove the update logo and the advertisement in the top "
                           "right corner of the main menu.")
    hide_controller_warning = _Setting(True, "Hide the \"we recommend playing with a "
                                       "controller\" warning on the main menu.")

    skip_logos = _Setting(True, "Skip the studio logo splash screens at startup.")
    block_score_submission = _Setting(True, "Never submit scores to the online leaderboards "
                                      "(modded runs would pollute them).")
    game_debug_commands = _Setting(False, "Register the game's own debug commands in the console "
                                   "(`goto`, `gold`, `cells`, `tiers`, ...). They alter runs and saves; "
                                   "score submission is blocked while this is on. Read at startup.")
    mirror_logs_to_console = _Setting(False, "Mirror the `hlmod.*` loggers (`modcore.get_logger()`) "
                                      "into the in-game debug console.")

    run_workshop_scripts = _Setting(False, "Let Steam Workshop mods run hlmod scripts (`hlmod/*.hx` in the mod "
                                    "folder). WARNING: those are third-party scripts. Enabling this lets every "
                                    "enabled Workshop mod that ships one run code on every game event, with full "
                                    "access to the live game objects it receives, for the whole session and not "
                                    "only while a level is generated. hlmod does not sandbox them. Only enable it "
                                    "if you trust every Workshop mod you have subscribed to. Read at startup.")
    workshop_script_mods = _Setting("", "Optional allow-list for `run_workshop_scripts`: Workshop mod ids "
                                    "(the folder names under the Workshop content directory), comma separated. "
                                    "Empty means every enabled Workshop mod. Edit `hlmod.toml`.")
    workshop_script_dirs = _Setting("", "Local mod directories (each containing an `hlmod/` folder) to run "
                                    "scripts from without the Workshop, separated by `:` (`;` on Windows). "
                                    "Used only with `run_workshop_scripts`; the environment variable "
                                    "`HLMOD_WORKSHOP_DIRS` adds to it. Edit `hlmod.toml`.")

    def __init__(self) -> None:
        # An explicit name, not the implicit `current_mod()` one, so importing
        # this module from the REPL or a test resolves the same table.
        self.section = config.section("dcmod", defaults={
            name: setting.default for name, setting in vars(type(self)).items()
            if isinstance(setting, _Setting)
        })


settings = Settings()
