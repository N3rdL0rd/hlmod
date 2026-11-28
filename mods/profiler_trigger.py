"""
Targeted profiler trigger: starts hlmod's sampling profiler when a specific
function is entered and stops it after a configurable number of calls.

Usage:
  1. Set TRIGGER_FUNC to the function you want to profile around.
  2. Adjust SAMPLES_PER_SEC and CALLS_TO_RECORD.
  3. Run the game and trigger the attack / action once.
  4. hlprofile.dump is written on the Nth call (a session still running at exit is written then).
     Only one profiler session can run at a time: if another mod (or the console) already
     started one, this mod prints why it did not start and leaves that session alone.
  5. Convert to Chrome JSON:
       haxe --run hlprof.ProfileGen -cp hlmod-hl/other/haxelib hlprofile.dump
     Then open the resulting .json in Chrome DevTools > Performance tab (drag & drop).
"""

MOD_INFO = {
    "id": "profiler_trigger",
    "name": "Targeted Profiler Trigger",
    "description": "Starts/stops the HL sampling profiler around a specific function call window.",
    "version": "0.0.1",
    "dependencies": ["modcore"],
    "enabled": False,
}

import threading

import hlmod
from modcore import hook

# --- Configuration ---
TRIGGER_FUNC    = "tool.weap.NunchuckPan.dynOnAttackAnim"
SAMPLES_PER_SEC = 5000                    # higher = finer resolution, more overhead
CALLS_TO_RECORD = 3                       # capture 3 consecutive attacks to average out variance
# ---------------------

_lock = threading.Lock()
_call_count = 0
_profiling  = False


def initialize():
    pass


def _begin():
    """Starts one profiling session; returns False if another session (this mod's or someone else's) runs."""
    global _call_count, _profiling
    with _lock:
        if _profiling:
            return True
        try:
            hlmod.profile_start(SAMPLES_PER_SEC)
        except RuntimeError as error:  # a session is already running elsewhere: leave it alone
            print(f"[profiler] not started: {error}")
            return False
        _profiling = True
        _call_count = 0
    print(f"[profiler] started ({SAMPLES_PER_SEC} samples/s)")
    return True


def _finish():
    """Counts a completed call and ends the session after CALLS_TO_RECORD of them."""
    global _call_count, _profiling
    with _lock:
        if not _profiling:
            return
        _call_count += 1
        if _call_count < CALLS_TO_RECORD:
            return
        _profiling = False
        try:
            samples = hlmod.profile_end()
        except (RuntimeError, OSError) as error:  # the session already ended, or the dump could not be written
            print(f"[profiler] stop failed: {error}")
            return
    print(f"[profiler] stopped after {CALLS_TO_RECORD} call(s), {samples} samples - hlprofile.dump written")


@hook(TRIGGER_FUNC)
def _profiler_trigger(h, *args):
    _begin()
    try:
        return h.call_next(*args)
    finally:
        # also when the original raised: the session must never be left running
        _finish()
