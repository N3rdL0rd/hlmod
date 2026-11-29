
import re
from typing import Any, Optional
from modcore import HookContext, hook
from stubs import ui
from stubs import h2d
from stubs.pr import Game, TitleScreen
from stubs.ui import NewsPanel
from . import builds, console, debug, events, game_command, globals, lang, menu, persist, saves, weapons
from .settings import settings
from .util import log

# Anchored: `MSave/user_0.dat` (a multiplayer mod's file) must not look like slot 0.
_SAVE_FILE = re.compile(r"^(?:save/)?user_(\d+)\.dat$")


@hook("ui.$Console.__constructor__", optional=True, safe=True)
def hook_console_ctor(self: HookContext[[ui.Console], None], this: ui.Console) -> None:
    globals.CONSOLE = this
    self.call_next(this)
    debug.activate(this, settings, log, game_command.register)
    log("Console initialized!")
    events.console_ready.emit(this)

@hook("User.newGame", optional=True, safe=True)
def hook_user_new_game(self: HookContext[[Any, int, Any, bool, bool, Any], None], this: Any, seed: int, lvl: Any, is_twitch: bool,
                       is_custom: bool, mode: Any) -> None:
    """`game <seed>` (dcmod.game_command): the run's seed is consumed here and nowhere else."""
    self.call_next(this, debug.override_seed(seed), lvl, is_twitch, is_custom, mode)

@hook("ui.Console.log", optional=True, safe=True)
def hook_console_log(self: HookContext[[ui.Console, str, Optional[int]], None], this: ui.Console, logText: str, color: Optional[int]) -> None:
    print(f"[dcmod] [Console] {logText}")
    h2d.Console.log(this, logText, color)

@hook("pr.TitleScreen.setMiscTexts", optional=True, safe=True)
def hook_titlescreen_setMiscTexts(self: HookContext[[TitleScreen], None], this: TitleScreen) -> None:
    self.call_next(this)
    if settings.custom_build_text:
        this.build.set_text(this.build.text + " " + globals.BUILD_TEXT)

_stamp_warned = False

def _warn_stamp_once(error: Exception) -> None:
    global _stamp_warned
    if not _stamp_warned:
        _stamp_warned = True
        log(f"predictable_stamp ignored: {error}")

@hook("tools.pak.$PakUtils.getPakStampHash", optional=True, safe=True)
def hook_pakutils_getPakStampHash(self: HookContext[[], str]) -> str:
    if not settings.predictable_stamp:
        return self.call_next()
    try:
        builds.require("predictable_stamp")
    except builds.BuildError as error:
        _warn_stamp_once(error)
        return self.call_next()
    return "0022228129b0973a12d14548434b3741debcd3a38734f1e0dd1f3b3f7acdd91c" # for commit 50ed44f, latest v35. in case you fuck something up version-wise ;)

@hook("tool.log.$LogUtils.log", optional=True, safe=True)
def hook_logutils_log(self: HookContext[[str, Any, Any], None], text: str, severity: Any, pos: Any) -> None:
    print(text)
    if globals.CONSOLE:
        globals.CONSOLE.log(text, 0xb8fcf7)
    self.call_next(text, severity, pos)

@hook("ui.NewsPanel.updateVisible", optional=True, safe=True)
def hook_ui_NewsPanel_updateVisible(self: HookContext[[NewsPanel], None], this: NewsPanel) -> None:
    if not settings.remove_news:
        return self.call_next(this)

@hook("ui.NewsPanel.focusIn", optional=True, safe=True)
def hook_ui_NewsPanel_focusIn(self: HookContext[[NewsPanel], None], this: NewsPanel) -> None:
    if not settings.remove_news:
        return self.call_next(this)
    
@hook("pr.TitleScreen.update", optional=True, safe=True)
def hook_pr_TitleScreen_update(self: HookContext[[TitleScreen], None], this: TitleScreen) -> None:
    self.call_next(this)

    if settings.remove_news:
        if this.isMainMenu and this.updateBtn.visible:
            this.updateBtn.set_visible(False)
            # The update button takes part in the menu layout. The game placed
            # the blue selection bar (TitleScreen.select, called from mainMenu)
            # while the button was still visible, so hiding it moves every menu
            # row but leaves the bar at its old y until the next input. Have
            # the game re-run its own placement now that the layout changed.
            if not this.newsSelected:
                this.select(this.curMenu, None)

@hook("pr.TitleScreen.postUpdate", optional=True, safe=True)
def hook_pr_TitleScreen_postUpdate(self: HookContext[[TitleScreen], None], this: TitleScreen) -> None:
    self.call_next(this)

    if settings.hide_controller_warning:
        pad_warning = this.padWarning
        if pad_warning is not None:
            pad_warning.visible = False

@hook("pr.Game.update", optional=True, safe=True)
def hook_game_update(context: HookContext[[Game], None], game: Game) -> None:
    context.call_next(game)
    events.game_update.emit(game)


@hook("pr.Game.postUpdate", optional=True, safe=True)
def hook_game_post_update(context: HookContext[[Game], None], game: Game) -> None:
    context.call_next(game)
    events.game_post_update.emit(game)


# -- process lifecycle --------------------------------------------------------

@hook("$Boot.main", optional=True, safe=True)
def hook_boot_main(context: HookContext[[], None]) -> None:
    events.before_init.emit()
    context.call_next()


@hook("$Boot.initRes", optional=True, safe=True)
def hook_boot_init_res(context: HookContext[[], None]) -> None:
    context.call_next()
    events.assets_ready.emit()


@hook("Boot.init", optional=True, safe=True)
def hook_boot_init(context: HookContext[[Any], None], this: Any) -> None:
    context.call_next(this)
    events.game_init.emit(this)


@hook("Boot.endInit", optional=True, safe=True)
def hook_boot_end_init(context: HookContext[[Any], None], this: Any) -> None:
    context.call_next(this)
    events.game_ready.emit(this)


_data_announced = False


@hook("$Assets.init", optional=True, safe=True)
def hook_assets_init(context: HookContext[[], Any]) -> Any:
    # `Assets.init` loads `data.cdb` (`Data.loadFrom`, whose nullable
    # parameter Python cannot receive) and is guarded to run its body once.
    global _data_announced
    result = context.call_next()
    if not _data_announced:
        _data_announced = True
        events.data_loaded.emit()
    return result


@hook("tool.mod.ModManager.reloadAssets", optional=True, safe=True)
def hook_reload_assets(context: HookContext[[Any], None], this: Any) -> None:
    context.call_next(this)
    events.data_loaded.emit()


# -- runs and hero ------------------------------------------------------------

@hook("pr.$Game.__constructor__", optional=True, safe=True)
def hook_game_ctor(context: HookContext[[Any, Any, Any], None], this: Any, user: Any, data: Any) -> None:
    context.call_next(this, user, data)
    events.run_started.emit(this)


@hook("pr.Game.onDispose", optional=True, safe=True)
def hook_game_dispose(context: HookContext[[Any], None], this: Any) -> None:
    events.run_ended.emit(this)
    context.call_next(this)


@hook("en.Hero.wakeup", optional=True, safe=True)
def hook_hero_wakeup(context: HookContext[[Any, Any, int, int], None], this: Any, level: Any, cx: int,
                     cy: int) -> None:
    context.call_next(this, level, cx, cy)
    events.hero_ready.emit(this)


@hook("en.Hero.postUpdate", optional=True, safe=True)
def hook_hero_post_update(context: HookContext[[Any], None], this: Any) -> None:
    context.call_next(this)
    events.hero_update.emit(this)


@hook("en.Hero.dispose", optional=True, safe=True)
def hook_hero_dispose(context: HookContext[[Any], None], this: Any) -> None:
    events.hero_dispose.emit(this)
    context.call_next(this)


# -- saves --------------------------------------------------------------------

@hook("tool.$Save.tryLoad", optional=True, safe=True)
def hook_save_try_load(context: HookContext[[], Any]) -> Any:
    events.save_loading.emit()
    user = context.call_next()
    if user is not None:
        events.save_loaded.emit(user)
    return user


@hook("tool.$Save.save", optional=True, safe=True)
def hook_save_save(context: HookContext[[Any, bool], None], user: Any, only_game_data: bool) -> None:
    events.before_save.emit(user)
    context.call_next(user, only_game_data)
    saves.flush()
    events.after_save.emit(user)


@hook("tool.$Save.copy", optional=True, safe=True)
def hook_save_copy(context: HookContext[[int, int], None], slot_from: int, slot_to: int) -> None:
    context.call_next(slot_from, slot_to)
    saves.copy_slot(slot_from, slot_to)
    events.save_copied.emit(slot_from, slot_to)


@hook("tool.$File.delete", optional=True, safe=True)
def hook_file_delete(context: HookContext[[Any], None], name: Any) -> None:
    # `Save.delete(slot)` takes a nullable slot, which Python cannot receive;
    # every slot deletion ends here with the file name `user_<slot>.dat`.
    context.call_next(name)
    match = _SAVE_FILE.match(str(name))
    if match:
        slot = int(match.group(1))
        saves.delete_slot(slot)
        events.save_deleted.emit(slot)


# -- hxbit serialisation --------------------------------------------------------
# `endSave`'s `savePosition` and `beginLoad`'s `position` are optional primitives, so they arrive
# as `HlRef` (or `None` when omitted); the same reference is passed on to the game.

def _ref_value(ref: Any) -> int:
    return 0 if ref is None else int(ref.value if hasattr(ref, "value") else ref)


@hook("hxbit.Serializer.beginSave", optional=True, safe=True)
def hook_serializer_begin_save(context: HookContext[[Any], None], this: Any) -> None:
    context.call_next(this)
    events.serialize_begin_save.emit(this)


@hook("hxbit.Serializer.endSave", optional=True, safe=True)
def hook_serializer_end_save(context: HookContext[[Any, Any], Any], this: Any, position: Any) -> Any:
    data = context.call_next(this, position)
    events.serialize_end_save.emit(this, data, _ref_value(position))
    return data


@hook("hxbit.Serializer.beginLoad", optional=True, safe=True)
def hook_serializer_begin_load(context: HookContext[[Any, Any, Any], None], this: Any, data: Any,
                               position: Any) -> None:
    events.serialize_begin_load.emit(this, data, _ref_value(position))
    context.call_next(this, data, position)


@hook("hxbit.Serializer.endLoad", optional=True, safe=True)
def hook_serializer_end_load(context: HookContext[[Any], None], this: Any) -> None:
    events.serialize_end_load.emit(this)
    context.call_next(this)


# -- localisation, weapons, menu ----------------------------------------------

@hook("$Lang.getTexts", optional=True, safe=True)
def hook_lang_get_texts(context: HookContext[[Any], Any], language: Any) -> Any:
    texts = context.call_next(language)
    if texts is not None:
        lang.apply(texts, str(language))
    return texts


@hook("tool.$Weapon.create", optional=True, safe=True)
def hook_weapon_create(context: HookContext[[Any, Any], Any], hero: Any, item: Any) -> Any:
    weapon = weapons.create(hero, item)
    return weapon if weapon is not None else context.call_next(hero, item)


@hook("tool.Weapon.dispose", optional=True, safe=True)
def hook_weapon_dispose(context: HookContext[[Any], None], this: Any) -> None:
    persist.snapshot(this)
    context.call_next(this)


@hook("ui.Options.showMain", optional=True, safe=True)
def hook_options_show_main(context: HookContext[[Any], None], this: Any) -> None:
    context.call_next(this)
    menu.build(this)


# -- quality of life --

def _skip_score_submission(context: HookContext[[], bool]) -> bool:
    return False if debug.score_submission_blocked(settings) else context.call_next()


def _hide_logo(context: HookContext[[Any], None], this: Any) -> None:
    context.call_next(this)
    if settings.skip_logos:
        this.logoMT.alpha = 0
        this.logoEvilEmpire.alpha = 0


def _skip_logo_screen(context: HookContext[[Any], None], this: Any) -> None:
    context.call_next(this)
    if settings.skip_logos:
        from stubs import Assets
        Assets.preInit()
        this.curProcess.nextProcess()


hook("tool.$ServerApi.canSaveScore", optional=True, safe=True)(_skip_score_submission)
hook("pr.LogoSplashscreen.onResize", optional=True, safe=True)(_hide_logo)
hook("Main.onSecondFrame", optional=True, safe=True)(_skip_logo_screen)
