MOD_INFO = {
    "id": "{mod_id}",
    "name": "{mod_title}",
    "version": "0.1.0",
    "description": "An options page with persistent settings.",
    "dependencies": ["dcmod>=0.2"],
}

from typing import Any

from dcmod import lang, menu
from modcore import config

DEFAULTS: dict[str, Any] = {"enabled": True, "volume": 50, "mode": "normal"}
MODES = {"normal": "Normal", "hard": "Hard"}


class Settings:
    """Typed access to this mod's `hlmod.toml` table (saved at exit)."""

    def __init__(self) -> None:
        # Missing keys are filled from DEFAULTS; keys the player edited stay.
        self.section = config.section("{mod_id}", defaults=DEFAULTS)

    @property
    def enabled(self) -> bool:
        return bool(self.section["enabled"])

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self.section["enabled"] = value

    @property
    def volume(self) -> int:
        return int(self.section["volume"])

    @volume.setter
    def volume(self, value: int) -> None:
        self.section["volume"] = value

    @property
    def mode(self) -> str:
        return str(self.section["mode"])

    @mode.setter
    def mode(self, value: str) -> None:
        self.section["mode"] = value


settings = Settings()


@menu.page(lang.key("{MOD_ID}_TITLE", default="{mod_title}"), description="Settings for {mod_title}")
def settings_page(page: Any) -> None:
    page.toggle("Enabled", lambda: settings.enabled, lambda on: setattr(settings, "enabled", on),
                description="Turns the mod's effects on or off.")
    page.separator("Tuning")
    page.slider("Volume", lambda: settings.volume, lambda value: setattr(settings, "volume", value),
                0, 100, step=5)
    page.choice("Mode", MODES, lambda: settings.mode, lambda value: setattr(settings, "mode", value))
    page.label("Changes apply immediately and are saved when the game exits.")
