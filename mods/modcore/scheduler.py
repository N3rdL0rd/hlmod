"""Delayed and repeating callbacks, owned by the mod that scheduled them.

    from modcore import scheduler

    scheduler.after(2.5, say_hello)                 # once, in 2.5 seconds
    handle = scheduler.every(10, autosave)          # every 10 seconds
    scheduler.after(30, give_bonus, frames=True)    # in 30 ticks
    scheduler.next_tick(fix_up_the_hero)            # on the next tick
    scheduler.until(lambda: game_ready(), start)    # once a condition holds

Every function returns a `Registration`: `.close()` cancels it, and
unloading or hot-reloading the owning mod cancels everything it scheduled,
so a reloaded mod never keeps a stale timer alive.

The scheduler has no clock of its own. Something has to call `tick(dt)` once
per frame; `heaps` does so from the engine's frame loop, and a game-specific
base library (or a test) can drive it however it likes. Time is the sum of
the `dt` values passed to `tick` (seconds), so a game that pauses or
fast-forwards simply passes a different `dt`. `tick()` with no argument
measures real elapsed time instead. A game that pauses can register
`pause_when(predicate)`: while any predicate is truthy the seconds clock stands
still (timers and `until` timeouts wait), while frame-counted entries,
`next_tick` and polled `until` conditions keep running. Callback exceptions are logged with the
owning mod's id and never stop other callbacks.
"""

from __future__ import annotations

import heapq
import itertools
import logging
import time
from collections.abc import Callable
from typing import Any

from ._lifecycle import Registration, _activate

_log = logging.getLogger("modcore.scheduler")


class _Entry:
    __slots__ = ("due", "interval", "callback", "args", "registration", "cancelled", "frames", "predicate",
                 "deadline")

    def __init__(self, due: float, interval: float | None, callback: Callable[..., Any], args: tuple,
                 frames: bool, predicate: Callable[[], Any] | None = None, deadline: float | None = None):
        self.due = due
        self.interval = interval
        self.callback = callback
        self.args = args
        self.frames = frames
        self.predicate = predicate
        self.deadline = deadline
        self.cancelled = False
        self.registration: Registration


class Scheduler:
    """An isolated timer wheel. The module-level functions use one shared
    instance; create your own for a clock that should advance separately
    (for example, one that only runs while the game is unpaused)."""

    def __init__(self) -> None:
        self.time = 0.0
        self.frame = 0
        self._last_real: float | None = None
        self._sequence = itertools.count()
        self._timed: list[tuple[float, int, _Entry]] = []
        self._framed: list[tuple[float, int, _Entry]] = []
        self._polled: list[_Entry] = []
        self._pause_predicates: list[Callable[[], Any]] = []

    def __len__(self) -> int:
        return sum(1 for heap in (self._timed, self._framed) for item in heap if not item[2].cancelled) + sum(
            1 for entry in self._polled if not entry.cancelled)

    def _push(self, entry: _Entry) -> None:
        heap = self._framed if entry.frames else self._timed
        heapq.heappush(heap, (entry.due, next(self._sequence), entry))

    def _register(self, entry: _Entry) -> Registration:
        def cancel() -> None:
            entry.cancelled = True

        entry.registration = Registration(cancel)
        return entry.registration

    def after(self, delay: float, callback: Callable[..., Any], *args: Any, frames: bool = False) -> Registration:
        """Call `callback(*args)` once, `delay` seconds (or ticks with
        `frames=True`) from now. A delay of 0 runs on the next tick."""
        entry = self._make(delay, None, callback, args, frames)
        self._push(entry)
        return self._register(entry)

    def every(self, interval: float, callback: Callable[..., Any], *args: Any, frames: bool = False,
              immediately: bool = False) -> Registration:
        """Call `callback(*args)` repeatedly. A slow tick never causes a
        burst of catch-up calls: the next call is `interval` after the last."""
        if interval <= 0:
            raise ValueError("A repeating interval must be positive")
        entry = self._make(0 if immediately else interval, interval, callback, args, frames)
        self._push(entry)
        return self._register(entry)

    def pause_when(self, predicate: Callable[[], Any]) -> Registration:
        """Stop the seconds clock on every tick where `predicate()` is truthy.
        A predicate that raises is logged and counts as not paused. Closing the
        returned `Registration` (or unloading the owning mod) removes it."""
        if not callable(predicate):
            raise TypeError("Pause predicate must be callable")
        self._pause_predicates.append(predicate)
        registration = Registration(lambda: self._pause_predicates.remove(predicate))
        return registration

    @property
    def paused(self) -> bool:
        """Whether any pause predicate currently holds."""
        for predicate in tuple(self._pause_predicates):
            try:
                if predicate():
                    return True
            except Exception:
                _log.exception("Scheduler pause predicate failed")
        return False

    def next_tick(self, callback: Callable[..., Any], *args: Any) -> Registration:
        return self.after(0, callback, *args, frames=True)

    def until(self, predicate: Callable[[], Any], callback: Callable[..., Any], *args: Any,
              timeout: float | None = None) -> Registration:
        """Poll `predicate()` every tick; call `callback(*args)` once it is
        truthy. With `timeout` (seconds), give up silently after that long."""
        entry = _Entry(0.0, None, callback, args, False, predicate,
                       None if timeout is None else self.time + timeout)
        self._polled.append(entry)
        return self._register(entry)

    def _make(self, delay: float, interval: float | None, callback: Callable[..., Any], args: tuple,
              frames: bool) -> _Entry:
        if not callable(callback):
            raise TypeError("Scheduled callback must be callable")
        if delay < 0:
            raise ValueError("Delay cannot be negative")
        base = self.frame if frames else self.time
        # A frame delay of 0 means "next tick", which is one tick from now.
        due = base + (max(delay, 1) if frames else delay)
        return _Entry(due, interval, callback, args, frames)

    def tick(self, dt: float | None = None) -> None:
        """Advance one tick. `dt` is the seconds elapsed, or None to measure
        real time since the previous tick."""
        if dt is None:
            now = time.monotonic()
            dt = 0.0 if self._last_real is None else now - self._last_real
            self._last_real = now
        if not (self._pause_predicates and self.paused):
            self.time += dt
        self.frame += 1

        due: list[_Entry] = []
        for heap, clock in ((self._timed, self.time), (self._framed, self.frame)):
            while heap and heap[0][0] <= clock:
                due.append(heapq.heappop(heap)[2])
        # Snapshot first, so entries scheduled by a callback (even with a
        # delay of 0) wait for the next tick instead of looping forever.
        for entry in due:
            if entry.cancelled:
                continue
            self._run(entry)
            if entry.interval is not None and not entry.cancelled:
                entry.due = (self.frame if entry.frames else self.time) + entry.interval
                self._push(entry)
            else:
                entry.cancelled = True
                self._finish(entry)

        if self._polled:
            polled, self._polled = self._polled, []
            for entry in polled:
                if entry.cancelled:
                    continue
                if entry.deadline is not None and self.time > entry.deadline:
                    entry.cancelled = True
                    self._finish(entry)
                    continue
                if self._truthy(entry):
                    self._run(entry)
                    entry.cancelled = True
                    self._finish(entry)
                else:
                    self._polled.append(entry)

    def _finish(self, entry: _Entry) -> None:
        if not entry.registration.closed:
            entry.registration.close()

    def _truthy(self, entry: _Entry) -> bool:
        assert entry.predicate is not None
        with _activate(entry.registration.owner):
            try:
                return bool(entry.predicate())
            except Exception:
                _log.exception("Scheduler predicate failed (mod %s)", _owner(entry))
                return False

    def _run(self, entry: _Entry) -> None:
        with _activate(entry.registration.owner):
            try:
                entry.callback(*entry.args)
            except Exception:
                _log.exception("Scheduled callback failed (mod %s)", _owner(entry))


def _owner(entry: _Entry) -> str:
    owner = entry.registration.owner
    return owner.id if owner is not None else "<unowned>"


shared = Scheduler()
"""The scheduler behind the module-level functions."""

after = shared.after
every = shared.every
next_tick = shared.next_tick
until = shared.until
pause_when = shared.pause_when
tick = shared.tick
