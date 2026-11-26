"""Exercises `mods/heaps` end-to-end: registers a loose-file overlay
directory and, once the fixture's own `main()` has run (so `hxd.Res.loader`
is actually set), verifies that a path present in the overlay is served from
disk while a path absent from it still falls through to the base game's
`GameFileSystem`. Also covers resource transforms, `heaps.cdb` patching,
and the frame hook that drives `heaps.events.frame` and `modcore.scheduler`."""

import json
from pathlib import Path

import hlmod
import heaps
from heaps import cdb
from modcore import scheduler

MOD_INFO = {"id": "heaps_overlay_test", "dependencies": ["heaps"]}

frames = []
scheduled = []


def initialize() -> None:
    heaps.add_overlay_dir(Path(__file__).parent / "overlay_res")

    heaps.events.frame.subscribe(lambda: frames.append(1))
    scheduler.after(2, lambda: scheduled.append("two"), frames=True)
    scheduler.every(1, lambda: scheduled.append("tick"), frames=True)

    heaps.transform("credits.txt", lambda path, data: data + b" (transformed)")
    heaps.transform("credits.txt", lambda path, data: data.upper(), priority=-1)

    cdb.add("item", {"id": "Gamma", "name": "Gamma"})
    cdb.modify("item", "Alpha", name="Alpha Prime")
    cdb.remove("item", "Beta")

    @cdb.patch()
    def broken(db):
        db["item"].add({"id": "Half", "name": "Half"})
        raise RuntimeError("deliberate patch failure")

    from modcore import postfix_hook
    postfix_hook(hlmod.findex_for_name("$HeapsFixture.main"))(_check)


def _check(result, *args) -> None:
    load = hlmod.findex_for_name("$HeapsFixture.loadPath")
    overridden = hlmod.call(load, ("title.txt",))
    passthrough = hlmod.call(load, ("credits.txt",))

    assert overridden == "Overridden Title From Mod", overridden
    # Chained in priority order: the +0 append runs first, then +(-1) upper-cases.
    assert passthrough == "BASE GAME CREDITS (TRANSFORMED)", passthrough

    print("HEAPS_OVERLAY_OVERRIDE_OK", flush=True)
    print("HEAPS_OVERLAY_PASSTHROUGH_OK", flush=True)
    print("HEAPS_TRANSFORM_OK", flush=True)
