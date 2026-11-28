"""Exercises `mods/heaps` end-to-end: registers a loose-file overlay
directory and, once the fixture's own `main()` has run (so `hxd.Res.loader`
is actually set), verifies that a path present in the overlay is served from
disk while a path absent from it still falls through to the base game's
`GameFileSystem`. Also covers resource transforms, `heaps.cdb` patching,
and the frame hook that drives `heaps.events.frame` and `modcore.scheduler`."""

import json
import logging
from pathlib import Path

import hlmod
import heaps
from heaps import cdb
from modcore import scheduler

MOD_INFO = {"id": "heaps_overlay_test", "dependencies": ["heaps"]}

frames = []
scheduled = []
warnings = []


class _Capture(logging.Handler):
    def emit(self, record):
        warnings.append(record.getMessage())


def initialize() -> None:
    logging.getLogger("heaps").addHandler(_Capture(level=logging.WARNING))
    heaps.add_overlay_dir(Path(__file__).parent / "overlay_res")
    # Small limits so the large-resource policy is testable with tiny files:
    # `big.txt` (300 bytes) and `bigloose.txt` (400) are over the transform
    # limit, `bigloose.txt` is also over the cache bound (streamed from disk).
    heaps.configure(max_transform_size=250, cache_size=350)
    heaps.replace("replaced.txt", Path(__file__).parent / "replace_src" / "replacement.txt")

    heaps.events.frame.subscribe(lambda: frames.append(1))
    scheduler.after(2, lambda: scheduled.append("two"), frames=True)
    scheduler.every(1, lambda: scheduled.append("tick"), frames=True)

    heaps.transform("credits.txt", lambda path, data: data + b" (transformed)")
    heaps.transform("credits.txt", lambda path, data: data.upper(), priority=-1)
    heaps.transform("dir/base.txt", lambda path, data: data + b"!")
    heaps.transform("big.txt", lambda path, data: data + b"X")
    heaps.transform("bigloose.txt", lambda path, data: data + b"X")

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

    # Every access path serves the same final bytes; `getSign` is computed
    # from them (a loose file or rewritten entry cannot ask anyone else).
    sign = hlmod.findex_for_name("$HeapsFixture.signOf")
    assert hlmod.call(sign, ("credits.txt",)) == _sign(b"BASE GAME CREDITS (TRANSFORMED)")
    assert hlmod.call(sign, ("title.txt",)) == _sign(b"Overridden Title From Mod")
    assert hlmod.call(sign, ("untouched.txt",)) == 42  # the game's own entry, answering itself
    # Anything the overlay does not implement is still forwarded to the wrapped entry.
    assert "credits.txt" in hlmod.call(_fx("watchPath"), ("credits.txt",))
    print("HEAPS_FORWARD_OK", flush=True)

    _check_streams()
    _check_listing()
    _check_large()
    try:
        hlmod.findex_for_name("$HeapsFixture.randomRead")
    except (NameError, KeyError):
        pass  # this build's FileEntry has no readBytes/size (-D heaps_readbytes)
    else:
        _check_random_access()

    data = json.loads(hlmod.call(load, ("data.cdb",)))
    items = {line["id"]: line["name"] for line in data["sheets"][0]["lines"]}
    assert items == {"Alpha": "Alpha Prime", "Gamma": "Gamma"}, items  # failed patch rolled back
    print("HEAPS_CDB_OK", flush=True)

    # The fixture ticked three frames before `main` returned.
    assert len(frames) == 3, frames
    assert sorted(scheduled) == ["tick", "tick", "tick", "two"], scheduled
    print("HEAPS_FRAME_OK", flush=True)


def _fx(name):
    return hlmod.findex_for_name("$HeapsFixture." + name)


def _sign(head):
    return int.from_bytes(head[:4].ljust(4, b"\0"), "little", signed=True)


def _stream_expected(data, skip, length):
    return f"{data[skip]}:{data[skip + 1:skip + 1 + length].hex()}:{data[0]}"


def _check_streams() -> None:
    credits = b"BASE GAME CREDITS (TRANSFORMED)"
    stream = bytes(range(256))
    stream_read, input_read = _fx("streamRead"), _fx("inputRead")
    # The `Image.getSize` path (open/skip/readByte/read/close on the entry),
    # over a transformed original, a loose override and an untouched entry.
    assert hlmod.call(stream_read, ("credits.txt", 5, 4)) == _stream_expected(credits, 5, 4)
    assert hlmod.call(stream_read, ("stream.bin", 10, 4)) == _stream_expected(stream, 10, 4)
    assert hlmod.call(stream_read, ("untouched.txt", 2, 3)) == _stream_expected(b"Untouched Base", 2, 3)
    assert hlmod.call(stream_read, ("dir/base.txt", 1, 3)) == _stream_expected(b"Base In Dir!", 1, 3)
    # ...and through `hxd.fs.FileInput`, the haxe.io.Input over that protocol.
    assert hlmod.call(input_read, ("stream.bin", 3, 5)) == stream[3:8].hex()
    assert hlmod.call(input_read, ("credits.txt", 0, 4)) == credits[:4].hex()
    assert hlmod.call(_fx("textOf"), ("dir/shadow.txt",)) == "Mod Shadow"
    # `heaps.replace`: a file elsewhere on disk served for one resource.
    assert hlmod.call(_fx("loadPath"), ("replaced.txt",)) == "Replacement Via Heaps"
    assert hlmod.call(stream_read, ("replaced.txt", 3, 4)) == _stream_expected(b"Replacement Via Heaps", 3, 4)
    assert hlmod.call(_fx("loadCallback"), ("title.txt",)) is True
    assert hlmod.call(_fx("loadCallback"), ("credits.txt",)) is True
    print("HEAPS_STREAM_OK", flush=True)


def _check_listing() -> None:
    listing, exists, is_dir = _fx("listDir"), _fx("existsPath"), _fx("isDirectory")
    # A base directory plus a loose-only file, with the overriding file once.
    assert hlmod.call(listing, ("dir",)) == "dir/base.txt,dir/loose.txt,dir/shadow.txt"
    # A directory that exists only as loose files.
    assert hlmod.call(listing, ("only",)) == "only/loose_only.txt"
    assert hlmod.call(_fx("listRoot"), ()) == ",".join(sorted([
        "big.txt", "bigloose.txt", "credits.txt", "data.cdb", "dir/", "only/", "stream.bin", "title.txt",
        "untouched.txt", "replaced.txt"]))
    for path in ("dir/loose.txt", "only", "only/loose_only.txt", "untouched.txt", "dir", "stream.bin"):
        assert hlmod.call(exists, (path,)) is True, path
    assert hlmod.call(exists, ("missing.txt",)) is False
    assert hlmod.call(is_dir, ("only",)) is True
    assert hlmod.call(is_dir, ("dir",)) is True
    assert hlmod.call(is_dir, ("title.txt",)) is False
    info = _fx("nameInfo")
    assert hlmod.call(info, ("only/loose_only.txt",)) == "loose_only.txt|txt|only|only/loose_only.txt|true"
    assert hlmod.call(info, ("credits.txt",)) == "credits.txt|txt||credits.txt|true"
    # Untouched resources are still the game's own entry, not an overlay wrapper.
    same = _fx("isSame")
    assert hlmod.call(same, ("untouched.txt",)) is True
    assert hlmod.call(same, ("title.txt",)) is False
    assert hlmod.call(same, ("credits.txt",)) is False
    try:
        hlmod.call(_fx("signOf"), ("missing.txt",))
    except Exception:
        pass
    else:
        raise AssertionError("a missing resource must still raise from `get`")
    print("HEAPS_LISTING_OK", flush=True)


def _check_large() -> None:
    load, stream_read = _fx("loadPath"), _fx("streamRead")
    # Over the transform limit: transform skipped, warned once, original served.
    assert hlmod.call(load, ("big.txt",)) == "B" * 300
    assert hlmod.call(stream_read, ("big.txt", 1, 3)) == _stream_expected(b"B" * 300, 1, 3)
    # A loose override is served whatever its size (transform skipped)...
    assert hlmod.call(load, ("bigloose.txt",)) == "L" * 400
    # ...here from disk ranges, since it is also bigger than the cache.
    assert hlmod.call(stream_read, ("bigloose.txt", 5, 4)) == _stream_expected(b"L" * 400, 5, 4)
    skipped = [text for text in warnings if "Not applying resource transforms" in text]
    assert any("big.txt" in text and "300 bytes" in text for text in skipped), warnings
    assert any("bigloose.txt" in text and "400 bytes" in text for text in skipped), warnings
    assert len(skipped) == 2, skipped  # once per resource, not once per read
    print("HEAPS_LARGE_OK", flush=True)


def _check_random_access() -> None:
    credits = b"BASE GAME CREDITS (TRANSFORMED)"
    stream = bytes(range(256))
    random_read, size = _fx("randomRead"), _fx("sizeOf")

    def expected(data, pos, length):
        out = bytearray(length + 2)
        chunk = data[pos:pos + length]
        out[1:1 + len(chunk)] = chunk
        return f"{len(chunk)}:{bytes(out).hex()}"

    assert hlmod.call(random_read, ("credits.txt", 5, 4)) == expected(credits, 5, 4)
    assert hlmod.call(random_read, ("stream.bin", 250, 10)) == expected(stream, 250, 10)  # clipped at the end
    assert hlmod.call(random_read, ("bigloose.txt", 396, 10)) == expected(b"L" * 400, 396, 10)  # from disk
    assert hlmod.call(size, ("credits.txt",)) == len(credits)
    assert hlmod.call(size, ("stream.bin",)) == 256
    assert hlmod.call(size, ("bigloose.txt",)) == 400
    assert hlmod.call(_fx("dirOf"), ("dir",)) == "dir/base.txt,dir/loose.txt,dir/shadow.txt"
    print("HEAPS_READBYTES_OK", flush=True)
