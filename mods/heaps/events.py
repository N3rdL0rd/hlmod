"""Engine-level notifications for any Heaps game."""

from modcore import Event

frame: Event[[]] = Event("heaps.frame")
"""Emitted once per engine frame, after `hxd.Timer.update`. `modcore.scheduler`
is ticked from the same hook, immediately before this event."""

resources_ready: Event[[]] = Event("heaps.resources_ready")
"""Emitted once, when the resource-filesystem overlay goes in: at the first
call into `hxd.res.Loader` (the first resource the game loads), before that
call proceeds. `heaps.transform` and `heaps.cdb` patches registered by then
apply to the game's very first read."""
