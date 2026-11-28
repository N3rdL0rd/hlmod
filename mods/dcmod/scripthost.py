"""The registry behind the `Hlmod` object that hscript mods see (see `docs/dcmod-scripts.md`).

Pure Python on purpose (no native module, no game types): `dcmod.scripts` feeds it
the real `dcmod.events`, the scheduler and the stores, tests feed it fakes. One
`ScriptHost` knows every script owner (a Workshop mod id or a local directory),
their event subscriptions, timers and failure counts:

* `begin(owner)` forgets everything the owner registered before (a new execution
  of the same script REPLACES its old subscriptions, it never adds to them), runs
  until `end(owner)`; replays of sticky events for subscriptions made while the
  script was loading are delivered at `end`, after the script's top level finished.
* `api_for(owner)` is the tree of functions and values the script gets as `Hlmod`.
* A listener that raises is logged with its owner id and counted; after
  `max_failures` consecutive failures it is dropped with a warning.
* `shutdown()` closes every subscription, timer and recorder and refuses further use.
"""
from __future__ import annotations

import itertools
import logging
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from typing import Any

_log = logging.getLogger("dcmod.scripts")

API_VERSION = "1.0"

# One-shot lifecycle events: the last arguments are remembered and handed to a
# subscriber that arrives later (scripts only start after the game is up).
STICKY = ("before_init", "assets_ready", "game_init", "game_ready", "data_loaded", "console_ready",
          "save_loaded")
# Sticky only while the thing it announces is alive: forgotten when the closing event fires.
SCOPED = {"run_started": "run_ended"}

_SCALARS = (bool, int, float, str)


class _Listener:
    __slots__ = ("handle", "owner", "event", "fn", "once", "failures", "dead")

    def __init__(self, handle: int, owner: "_Owner", event: str, fn: Callable[..., Any], once: bool) -> None:
        self.handle, self.owner, self.event, self.fn, self.once = handle, owner, event, fn, once
        self.failures = 0
        self.dead = False


class _Timer:
    __slots__ = ("handle", "owner", "fn", "registration", "failures", "dead", "repeat")

    def __init__(self, handle: int, owner: "_Owner", fn: Callable[..., Any], repeat: bool) -> None:
        self.handle, self.owner, self.fn, self.repeat = handle, owner, fn, repeat
        self.registration: Any = None
        self.failures = 0
        self.dead = False


class _Owner:
    def __init__(self, owner_id: str) -> None:
        self.id = owner_id
        self.listeners: dict[int, _Listener] = {}
        self.timers: dict[int, _Timer] = {}
        self.loading = False
        self.replays: list[_Listener] = []
        self.announced = False


class ScriptHost:
    def __init__(self, events: Mapping[str, Any], *, scheduler: Any,
                 enabled: Callable[[], bool] = lambda: True,
                 max_failures: int = 5,
                 game: Callable[[], Any] = lambda: None,
                 hero: Callable[[], Any] = lambda: None,
                 data_row: Callable[[str, str], Any] = lambda sheet, row_id: None,
                 config_store: Callable[[str], MutableMapping[str, Any]] | None = None,
                 save_store: Callable[[str], MutableMapping[str, Any]] | None = None,
                 array: Callable[[list[str]], Any] = list) -> None:
        self.events = dict(events)
        self.scheduler = scheduler
        self.enabled = enabled
        self.max_failures = max_failures
        self._game, self._hero, self._data_row = game, hero, data_row
        self._config_store, self._save_store = config_store, save_store
        self._array = array
        self._owners: dict[str, _Owner] = {}
        self._by_event: dict[str, list[_Listener]] = {}
        self._subs: dict[str, Any] = {}
        self._recorders: list[Any] = []
        self._handles = itertools.count(1)
        self._last: dict[str, tuple[Any, ...]] = {}
        self._closed = False
        for name in STICKY + tuple(SCOPED):
            if name in self.events:
                self._recorders.append(self.events[name].subscribe(
                    lambda *args, _n=name: self._last.__setitem__(_n, args), priority=1000))
        for opening, closing in SCOPED.items():
            if closing in self.events:
                self._recorders.append(self.events[closing].subscribe(
                    lambda *args, _n=opening: self._last.pop(_n, None), priority=1000))

    # -- owners ---------------------------------------------------------

    def owners(self) -> list[str]:
        return list(self._owners)

    def listener_count(self, owner_id: str | None = None) -> int:
        owners = self._owners.values() if owner_id is None else [self._owners[owner_id]] if owner_id in self._owners else []
        return sum(len(o.listeners) for o in owners)

    def timer_count(self, owner_id: str) -> int:
        owner = self._owners.get(owner_id)
        return len(owner.timers) if owner else 0

    def begin(self, owner_id: str) -> None:
        """Start (or restart) `owner_id`'s script: its previous subscriptions and timers go."""
        self._check_open()
        owner = self._owners.get(owner_id)
        if owner is None:
            owner = self._owners[owner_id] = _Owner(owner_id)
        else:
            self._clear(owner)
        owner.loading = True

    def end(self, owner_id: str) -> None:
        """The script's top level finished: deliver the sticky replays it queued."""
        owner = self._owners.get(owner_id)
        if owner is None:
            return
        owner.loading = False
        queued, owner.replays = owner.replays, []
        for listener in queued:
            if not listener.dead:
                self._replay(listener)

    def drop(self, owner_id: str) -> None:
        """Forget `owner_id` entirely (its mod was deactivated)."""
        owner = self._owners.pop(owner_id, None)
        if owner is not None:
            self._clear(owner)

    def shutdown(self) -> None:
        """Close everything. The host cannot be used afterwards."""
        if self._closed:
            return
        self._closed = True
        for owner in tuple(self._owners.values()):
            self._clear(owner)
        self._owners.clear()
        for registration in tuple(self._subs.values()) + tuple(self._recorders):
            registration.close()
        self._subs.clear()
        self._recorders.clear()
        self._by_event.clear()
        self._last.clear()

    @property
    def closed(self) -> bool:
        return self._closed

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("the script host has been shut down")

    def _clear(self, owner: _Owner) -> None:
        for listener in tuple(owner.listeners.values()):
            self._remove_listener(listener)
        for timer in tuple(owner.timers.values()):
            self._remove_timer(timer)
        owner.replays.clear()

    # -- events ---------------------------------------------------------

    def fired(self, name: str) -> bool:
        return name in self._last

    def last_args(self, name: str) -> tuple[Any, ...] | None:
        return self._last.get(name)

    def subscribe(self, owner_id: str, name: str, fn: Callable[..., Any], once: bool = False) -> int:
        self._check_open()
        owner = self._owners.get(owner_id)
        if owner is None:
            raise RuntimeError(f"script owner {owner_id!r} is not running")
        if not isinstance(name, str) or name not in self.events:
            raise ValueError(f"unknown event {name!r}; see Hlmod.events")
        if not callable(fn):
            raise TypeError("Hlmod.on: the listener must be a function")
        listener = _Listener(next(self._handles), owner, name, fn, bool(once))
        owner.listeners[listener.handle] = listener
        self._by_event.setdefault(name, []).append(listener)
        if name not in self._subs:
            self._subs[name] = self.events[name].subscribe(lambda *args, _n=name: self._dispatch(_n, *args))
        if not owner.announced:
            owner.announced = True
            _log.warning("Workshop script owner %r subscribed to game events (first: %s). It can run code on "
                         "every event for the whole session.", owner.id, name)
        if name in self._last:
            if owner.loading:
                owner.replays.append(listener)
            else:
                self._replay(listener)
        return listener.handle

    def _replay(self, listener: _Listener) -> None:
        args = self._last.get(listener.event)
        if args is None:
            return
        if listener.once:
            self._remove_listener(listener)
        self._deliver(listener, args)

    def unsubscribe(self, owner_id: str, handle: Any) -> bool:
        owner = self._owners.get(owner_id)
        listener = owner.listeners.get(handle) if owner and isinstance(handle, int) else None
        if listener is None:
            return False
        self._remove_listener(listener)
        return True

    def _remove_listener(self, listener: _Listener) -> None:
        if listener.dead:
            return
        listener.dead = True
        listener.owner.listeners.pop(listener.handle, None)
        bucket = self._by_event.get(listener.event)
        if bucket is not None:
            if listener in bucket:
                bucket.remove(listener)
            if not bucket:
                del self._by_event[listener.event]
                registration = self._subs.pop(listener.event, None)
                if registration is not None:
                    registration.close()

    def _dispatch(self, name: str, *args: Any) -> None:
        if self._closed:
            return
        if not self.enabled():
            self.shutdown()
            return
        for listener in tuple(self._by_event.get(name, ())):
            if listener.dead:
                continue
            if listener.once:
                self._remove_listener(listener)
            self._deliver(listener, args)

    def _deliver(self, listener: _Listener, args: tuple[Any, ...]) -> None:
        try:
            listener.fn(*args)
        except Exception:
            listener.failures += 1
            _log.exception("hlmod script %r: listener for %r failed (%d/%d)", listener.owner.id,
                           listener.event, listener.failures, self.max_failures)
            if listener.failures >= self.max_failures and not listener.dead:
                _log.warning("hlmod script %r: dropping its %r listener after %d consecutive failures",
                             listener.owner.id, listener.event, listener.failures)
                self._remove_listener(listener)
        else:
            listener.failures = 0

    # -- timers ---------------------------------------------------------

    def _add_timer(self, owner_id: str, seconds: Any, fn: Callable[..., Any], repeat: bool) -> int:
        self._check_open()
        owner = self._owners.get(owner_id)
        if owner is None:
            raise RuntimeError(f"script owner {owner_id!r} is not running")
        if not callable(fn):
            raise TypeError("the callback must be a function")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise TypeError("the delay must be a number of seconds")
        if seconds < 0 or (repeat and seconds <= 0):
            raise ValueError("the delay must be positive")
        timer = _Timer(next(self._handles), owner, fn, repeat)
        owner.timers[timer.handle] = timer
        run = lambda: self._run_timer(timer)
        timer.registration = (self.scheduler.every(seconds, run) if repeat else self.scheduler.after(seconds, run))
        return timer.handle

    def _run_timer(self, timer: _Timer) -> None:
        if timer.dead or self._closed:
            return
        if not self.enabled():
            self.shutdown()
            return
        if not timer.repeat:
            self._remove_timer(timer)
        try:
            timer.fn()
        except Exception:
            timer.failures += 1
            _log.exception("hlmod script %r: timer callback failed (%d/%d)", timer.owner.id, timer.failures,
                           self.max_failures)
            if timer.failures >= self.max_failures and not timer.dead:
                _log.warning("hlmod script %r: cancelling a repeating timer after %d consecutive failures",
                             timer.owner.id, timer.failures)
                self._remove_timer(timer)
        else:
            timer.failures = 0

    def _remove_timer(self, timer: _Timer) -> None:
        if timer.dead:
            return
        timer.dead = True
        timer.owner.timers.pop(timer.handle, None)
        if timer.registration is not None:
            timer.registration.close()

    def cancel(self, owner_id: str, handle: Any) -> bool:
        owner = self._owners.get(owner_id)
        timer = owner.timers.get(handle) if owner and isinstance(handle, int) else None
        if timer is None:
            return False
        self._remove_timer(timer)
        return True

    # -- the object scripts see ----------------------------------------

    def api_for(self, owner_id: str, array: Callable[[list[str]], Any] | None = None) -> dict[str, Any]:
        """The tree handed to `owner_id`'s script as `Hlmod`: callables, scalars, a name array and
        nested dicts (`dcmod.scripts` turns the dicts into native objects). `array` builds the
        `events` array for this script (default: the host's)."""
        def on(name: Any, fn: Any) -> int:
            return self.subscribe(owner_id, name, fn)

        def once(name: Any, fn: Any) -> int:
            return self.subscribe(owner_id, name, fn, once=True)

        def off(handle: Any) -> bool:
            return self.unsubscribe(owner_id, handle)

        def fired(name: Any) -> bool:
            return self.fired(name)

        def has(name: Any) -> bool:
            return isinstance(name, str) and name in self.events

        def log(message: Any = None) -> None:
            _log.info("[%s] %s", owner_id, str(message)[:2000])

        def after(seconds: Any, fn: Any) -> int:
            return self._add_timer(owner_id, seconds, fn, False)

        def every(seconds: Any, fn: Any) -> int:
            return self._add_timer(owner_id, seconds, fn, True)

        def cancel(handle: Any) -> bool:
            return self.cancel(owner_id, handle)

        def game() -> Any:
            return self._game()

        def hero() -> Any:
            return self._hero()

        def data(sheet: Any, row_id: Any) -> Any:
            if not isinstance(sheet, str) or not isinstance(row_id, str):
                raise TypeError("Hlmod.data(sheet, id) takes two strings")
            return self._data_row(sheet, row_id)

        api: dict[str, Any] = {
            "on": on, "once": once, "off": off, "fired": fired, "has": has,
            "events": (array or self._array)(sorted(self.events)), "version": API_VERSION,
            "log": log, "after": after, "every": every, "cancel": cancel,
            "game": game, "hero": hero, "data": data,
        }
        if self._config_store is not None:
            api["config"] = _store_api(lambda: self._config_store(owner_id))
        if self._save_store is not None:
            api["save"] = _store_api(lambda: self._save_store(owner_id))
        return api


def math_api() -> dict[str, Any]:
    """The `Math` scripts get: Haxe's `Math` over Python's (the game's own `Math` class has no
    members to reflect on, and exposing a class would hand over more than numbers)."""
    import math
    import random

    def number(value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("Math functions take numbers")
        return value

    def rounded(function: Callable[[float], float]) -> Callable[[Any], int]:
        return lambda value: int(function(number(value)))

    def unary(function: Callable[[float], float]) -> Callable[[Any], float]:
        return lambda value: function(number(value))

    return {
        "PI": math.pi, "floor": rounded(math.floor), "ceil": rounded(math.ceil),
        "round": rounded(lambda value: math.floor(value + 0.5)),
        "abs": lambda value: abs(number(value)),
        "min": lambda a, b: min(number(a), number(b)), "max": lambda a, b: max(number(a), number(b)),
        "sqrt": unary(math.sqrt), "sin": unary(math.sin), "cos": unary(math.cos), "tan": unary(math.tan),
        "atan2": lambda y, x: math.atan2(number(y), number(x)),
        "pow": lambda a, b: math.pow(number(a), number(b)),
        "random": lambda: random.random(),
    }


def _store_api(open_store: Callable[[], MutableMapping[str, Any]]) -> dict[str, Callable[..., Any]]:
    """`get/set/remove/has` over a store of scalars (the store is opened on each call:
    a slot store follows the current save slot)."""
    def key_of(key: Any) -> str:
        if not isinstance(key, str) or not key:
            raise TypeError("the key must be a non-empty string")
        return key

    def get(key: Any, default: Any = None) -> Any:
        return open_store().get(key_of(key), default)

    def set_(key: Any, value: Any) -> None:
        if value is not None and not isinstance(value, _SCALARS):
            raise TypeError("only null, Bool, Int, Float and String values can be stored")
        open_store()[key_of(key)] = value

    def remove(key: Any) -> bool:
        store = open_store()
        key = key_of(key)
        if key in store:
            del store[key]
            return True
        return False

    def has(key: Any) -> bool:
        return key_of(key) in open_store()

    return {"get": get, "set": set_, "remove": remove, "has": has}


def event_names(module: Any, event_type: type) -> dict[str, Any]:
    """Every public `Event` attribute of `module`."""
    return {name: value for name, value in vars(module).items()
            if not name.startswith("_") and isinstance(value, event_type)}


def split_list(text: str, separator: str) -> list[str]:
    """`"a, b ,c"` -> `["a", "b", "c"]` (empty entries dropped)."""
    return [part.strip() for part in text.split(separator) if part.strip()]


def mod_dir_of(scripts_path: str) -> str:
    """The Workshop mod directory behind the path the game gives `ScriptManager.loadScripts`
    (`<dir>/Scripts/`)."""
    path = scripts_path.replace("\\", "/").rstrip("/")
    return path[:-len("/Scripts")] if path.endswith("/Scripts") else path
